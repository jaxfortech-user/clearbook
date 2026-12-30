"""AI Accuracy & Validation. No mutation of books or accounting decisions."""
import re
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.orm import defer
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.models.client import Client
from app.models.document import Document
from app.models.validation import ValidationRun as Run
from app.services.validation import PAID, STAGES, check, approval, event, key_for, originals
from scripts.benchmark_schema import Expected, encode, digest


async def member(response: Response, user=Depends(get_current_user)):
    response.headers["Cache-Control"]="private, no-store"
    check(user.tenant_id and user.role in ("ca_admin","ca_staff"), "Use a firm account.", 403)
    return user


router=APIRouter()
actor=Depends(member)
session=Depends(get_db)


class Body(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)


class Group(Body):
    id: str
    catalog: Literal["cold","established"]
    documents: list[str] = Field(min_length=1,max_length=200)


class Create(Body):
    name: str = Field(min_length=1,max_length=120)
    mode: Literal["current","first_pass","accounting","provider","tally","full"]
    groups: list[Group] = Field(min_length=1,max_length=20)


class Revision(Body):
    version: int


class Save(Revision):
    answers: dict[str,Expected] = Field(min_length=1,max_length=200)


class Action(Revision):
    action: Literal["submit","return","approve","start","cancel","repeat","assign","resolve"]
    note: str = Field(default="",max_length=500)
    paid: bool=False
    attested: bool=False
    document: str=""
    assignee: str=""


def summary(r):
    return dict(id=r.id,name=r.name,state=r.state,mode=r.mode,version=r.version,total=r.total,
                progress=r.progress,created=r.created.isoformat()+"Z",author=r.author,reviewer=r.reviewer,
                release=r.release,pin=r.pin)


async def get_run(db,user,rid,version=None):
    q=select(Run).where(Run.id==rid,Run.tenant_id==user.tenant_id)
    if version is not None:
        q=q.with_for_update()
    r=await db.scalar(q)
    check(r,"Validation unavailable.",404)
    check(version is None or r.version==version,"Another action changed this run. Refresh before continuing.")
    return r


@router.get("")
async def home(offset:int=Query(0,ge=0),user=actor,db=session):
    tid=user.tenant_id
    runs=(await db.scalars(select(Run).options(*[defer(x) for x in
        (Run.sources,Run.answers,Run.report,Run.events,Run.tasks)]).where(Run.tenant_id==tid)
        .order_by(Run.created.desc(),Run.id).offset(offset).limit(26))).all()
    companies=(await db.execute(select(Client.id,Client.name,func.count(Document.id)).outerjoin(
        Document,(Document.client_id==Client.id)&(Document.tenant_id==tid)&
        (Document.status!="archived")&Document.content_hash.isnot(None))
        .where(Client.tenant_id==tid,Client.is_active.is_(True)).group_by(Client.id,Client.name).order_by(Client.name,Client.id))).all()
    users=(await db.execute(select(User.id,User.full_name,User.email,User.role).where(
        User.tenant_id==tid,User.is_active.is_(True),User.role.in_(("ca_staff","ca_admin"))))).all()
    return dict(me=user.id,admin=user.role=="ca_admin",companies=[
        dict(id=i,name=n,count=c) for i,n,c in companies],people=[
        dict(id=i,name=n or e,admin=role=="ca_admin") for i,n,e,role in users],
        history=[summary(r) for r in runs[:25]],more=len(runs)>25)


@router.get("/company/{cid}")
async def sources(cid:str,offset:int=Query(0,ge=0),search:str=Query("",max_length=100),user=actor,db=session):
    q=select(Document.id,Document.file_name,Document.content_hash,Document.file_type).where(
        Document.tenant_id==user.tenant_id,Document.client_id==cid,Document.status!="archived",
        Document.content_hash.isnot(None),Document.file_name.icontains(search,autoescape=True))
    rows=(await db.execute(q.order_by(Document.created_at.desc(),Document.id).offset(offset).limit(101))).all()
    return dict(documents=[dict(id=i,name=n,hash=h,layout=t or "unknown") for i,n,h,t in rows[:100]],more=len(rows)>100)


@router.post("")
async def create(body:Create,user=actor,db=session):
    total=sum(len(g.documents) for g in body.groups)
    check(total<=200 and len({g.id for g in body.groups})==len(body.groups),
          "Choose up to 200 files and include each workspace once.",422)
    groups=[]
    for g in body.groups:
        client=await db.scalar(select(Client).where(Client.id==g.id,Client.tenant_id==user.tenant_id))
        check(client,"Workspace unavailable.",404)
        docs=(await db.execute(select(Document.id,Document.file_name,Document.content_hash,Document.file_type)
            .where(Document.tenant_id==user.tenant_id,Document.client_id==g.id,Document.id.in_(g.documents),
                   Document.status!="archived").order_by(Document.file_name,Document.id))).all()
        check(len(docs)==len(g.documents) and len({d.content_hash for d in docs})==len(docs)
              and all(re.fullmatch("[0-9a-f]{64}",d.content_hash or "") for d in docs),
              "Select unique active originals with recorded file hashes.",422)
        check(body.mode not in PAID or all(d.file_type in {"pdf","jpg","jpeg","png","webp"} for d in docs),
              "Fresh AI runs support PDF, JPEG, PNG and WebP originals.",422)
        binding=None
        if "tally" in STAGES[body.mode]:
            guid=(client.tally_setup or {}).get("company_guid")
            check(guid and client.tally_company,"Connect and verify each Tally workspace before selecting live comparison.")
            binding=digest([client.tally_company,guid])
        groups.append(dict(id=g.id,name=client.name,catalog=g.catalog,binding=binding,documents=[
            dict(id=i,name=n,hash=h,layout=t or "unknown") for i,n,h,t in docs]))
    r=Run(name=body.name,tenant_id=user.tenant_id,mode=body.mode,author=user.id,total=total,sources=groups)
    db.add(r)
    await db.flush()
    event(r,user.id,"created")
    await db.commit()
    return summary(r)


@router.get("/{rid}")
async def detail(rid:str,user=actor,db=session):
    r=await get_run(db,user,rid)
    return dict(**summary(r),groups=r.sources,answers=r.answers,events=r.events,tasks=r.tasks,
                report=r.report if r.state=="complete" else None)


@router.get("/{rid}/preview/{did}")
async def preview(rid:str,did:str,user=actor,db=session):
    from app.api.v1.documents import _s3_presigned_url
    r=await get_run(db,user,rid)
    for g in r.sources:
        for doc in g["documents"]:
            if doc["id"]==did:
                source=await db.scalar(select(Document).where(Document.id==did,Document.client_id==g["id"],
                    Document.tenant_id==user.tenant_id,Document.status!="archived",Document.content_hash==doc["hash"]))
                check(source and source.s3_key,"Original unavailable.",404)
                return dict(url=_s3_presigned_url(source.s3_key,300))
    raise HTTPException(404,"Original unavailable.")


@router.put("/{rid}")
async def save(rid:str,body:Save,user=actor,db=session):
    r=await get_run(db,user,rid,body.version)
    check(r.author==user.id and r.state=="draft","Only the preparer can edit a draft.",403)
    ids={d["id"] for g in r.sources for d in g["documents"]}
    check(set(body.answers)<=ids,"An answer is outside the run.",422)
    from app.services.resolution import invalid_party
    for group in r.sources:
        for doc in group["documents"]:
            answer=body.answers.get(doc["id"])
            if answer:
                for field in ("vendor_name","buyer_name","party_name"):
                    name=answer.fields.get(field)
                    check(name is None or isinstance(name,str) and not invalid_party(name),
                          f"Check {field} on {doc['hash'][:12]}. Enter a party name, not a heading or address.",422)
    r.answers={**r.answers,**{k:v.model_dump() for k,v in body.answers.items()}}
    check(len(encode(r.answers))<=4_000_000,"Split the assessment into smaller runs.",413)
    try:
        for g in r.sources:
            key_for(r,g,"current",partial=True)
    except ValueError:
        raise HTTPException(422,"Check the document type, required columns, dates, numbers and links within each company.") from None
    event(r,user.id,"answers saved",", ".join(sorted(body.answers)))
    await db.commit()
    return summary(r)


@router.post("/{rid}/actions")
async def change(rid:str,b:Action,user=actor,db=session):
    r=await get_run(db,user,rid,b.version)
    action=b.action
    admin=user.role=="ca_admin"
    owner=r.author==user.id
    if action=="submit":
        check(owner and r.state=="draft","Only the preparer can submit a draft.",403)
        check(len(r.answers)==r.total,"Complete all expected answers.")
        check(b.attested,"Confirm the answers against the original sources.")
        for g in r.sources:
            await originals(db,user.tenant_id,g)
            key_for(r,g,"current")
        r.state="submitted"
    elif action in ("return","approve"):
        check(admin and not owner and r.state=="submitted","A different firm admin must review submitted answers.",403)
        if action=="return":
            check(b.note,"Explain what needs correcting.",422)
            r.state="draft"
        else:
            check(b.attested,"Confirm independent review.")
            r.reviewer=user.id
            for g in r.sources:
                await originals(db,user.tenant_id,g)
                key_for(r,g,"current")
            r.pin=approval(r)
            r.state="approved"
    elif action=="start":
        check(admin and r.state=="approved" and r.pin==approval(r),"An approved, unchanged run and admin access are required.",403)
        check(r.mode not in PAID or b.paid,"Confirm provider processing and charges.",422)
        for g in r.sources:
            client,_=await originals(db,user.tenant_id,g)
            if "tally" in STAGES[r.mode]:
                check(client.tally_company and (client.tally_setup or {}).get("company_guid"),
                      "Connect and verify each Tally workspace first.")
                check(any(r.answers[d["id"]]["vouchers"] for d in g["documents"]),
                      "Include at least one expected posting for each live Tally check.")
        r.release=settings.RELEASE_SHA
        r.state="queued"
        if r.mode in PAID:
            event(r,user.id,"paid extraction authorized",str(r.total)+" originals")
    elif action=="cancel":
        check((owner or admin) and r.state in ("draft","submitted","approved","queued","running"),
              "This run cannot be cancelled.")
        r.state="cancelled"
        r.lease=None
    elif action=="repeat":
        check(r.state in ("complete","failed","cancelled"),"Finish the previous run first.")
        # Copy answers only. Re-approval and renewed paid consent are mandatory.
        r=Run(tenant_id=user.tenant_id,author=user.id,name=(r.name[:108]+" · retest"),mode=r.mode,
              sources=r.sources,answers=r.answers,total=r.total,events=[],version=1)
        db.add(r)
        await db.flush()
        event(r,user.id,"copied from",rid)
    else:
        check(r.state=="complete" and b.document in r.answers and b.note,"Choose a result and add a note.",422)
        groups={group["id"]:group["documents"] for group in r.sources}
        check(any(groups[result["company"]][diff["source_index"]-1]["id"]==b.document
                  for result in r.report["results"] for diff in result["discrepancies"]),
              "Choose a document with an outstanding discrepancy.",422)
        task=r.tasks.get(b.document,{})
        if action=="assign":
            check(await db.scalar(select(User.id).where(User.id==b.assignee,User.tenant_id==user.tenant_id,
                  User.role=="ca_admin",User.is_active.is_(True))),"Select an active senior reviewer.",422)
            task=dict(assignee=b.assignee,resolved=False,note=b.note)
        else:
            check(admin and task.get("assignee")==user.id,"Only the assigned reviewer can resolve this issue.",403)
            check(not task.get("resolved"),"This issue is already resolved.")
            task=dict(task,resolved=True,note=b.note)
        r.tasks={**r.tasks,b.document:task}
    event(r,user.id,action," ".join(x for x in (b.document,b.assignee,b.note) if x))
    await db.commit()
    return summary(r)
