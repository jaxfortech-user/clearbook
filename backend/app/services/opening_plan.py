"""One reviewed, recoverable company cutover: ledgers, bills and stock.

For an empty target company only. Historical live books are never overwritten.
Inventory contributes its own opening asset; the stock control total is not also
posted as a financial ledger opening. The complete source TB still must balance.
"""
import copy
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from pydantic import BaseModel, Field, ConfigDict, model_validator
from typing import Literal
from sqlalchemy import select
from app.models.document import Document
from app.models.tally_setup_job import TallySetupJob
from app.services.company_setup import refresh_company, job_dict
from app.services.linked_tally import TallyGateway, company_post_lock, put, txt, num, xml_root, active
from app.services.inventory_opening import opening_xml, opening_signature, expected_signature, signature_equal
from app.services.audit_service import log as audit_log
from app.core.tally_routing import route_tally_xml


class OpeningLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ledger: str = Field(min_length=1, max_length=255)
    group: str = Field(min_length=1, max_length=255)
    type: Literal["debit", "credit"]
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)


class OpeningBill(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ledger: str = Field(min_length=1, max_length=255)
    reference: str = Field(min_length=1, max_length=255)
    date: date
    type: Literal["debit", "credit"]
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)


class OpeningStock(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_name: str | None = Field(default=None,max_length=255)
    source_godown: str | None = Field(default=None,max_length=255)
    name: str = Field(min_length=1, max_length=255)
    unit: str = Field(min_length=1, max_length=32)
    godown: str = Field(min_length=1, max_length=255)
    batch: str = Field(default="", max_length=255)
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    value: Decimal = Field(gt=0, max_digits=15, decimal_places=2)


class OpeningPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_guid: str = Field(min_length=1, max_length=255)
    financial_year_start: date | None = None
    cutover_date: date
    mode: Literal["books_inception", "migration"]
    align_empty_company_books_begin: bool = False
    source_document_ids: list[str] = Field(min_length=1, max_length=30)
    lines: list[OpeningLine] = Field(min_length=2, max_length=500)
    bills: list[OpeningBill] = Field(default_factory=list, max_length=1000)
    inventory: list[OpeningStock] = Field(default_factory=list, max_length=1000)
    vat_control_ledgers: list[str] = Field(default_factory=list, max_length=2)
    review_note: str = Field(min_length=10, max_length=2000)

    @model_validator(mode="after")
    def reconciled(self):
        if self.financial_year_start and self.financial_year_start > self.cutover_date:
            raise ValueError("Financial year must start on or before the cutover date")
        from app.services.trading_details import require_xml_text
        require_xml_text([value for row in self.lines for value in (row.ledger,row.group)] +
            [value for row in self.inventory for value in (row.name,row.unit,row.godown,row.batch)] +
            [value for row in self.bills for value in (row.ledger,row.reference)])
        if self.vat_control_ledgers and (len(set(self.vat_control_ledgers)) != 2 or any(
            name not in {r.ledger for r in self.lines if r.group == "Duties & Taxes"} for name in self.vat_control_ledgers)):
            raise ValueError("Select the two opening VAT control ledgers to present as one net VAT balance")
        keys = [r.ledger.casefold() for r in self.lines]
        if len(keys) != len(set(keys)):
            raise ValueError("Consolidate each opening ledger into one line")
        total = sum((r.amount * (1 if r.type == "debit" else -1) for r in self.lines), Decimal(0))
        if total:
            raise ValueError("The source opening trial balance must balance exactly")
        stock_lines = [r for r in self.lines if r.group == "Stock-in-Hand"]
        stock_total = sum((r.value for r in self.inventory), Decimal(0))
        if stock_total != sum((r.amount for r in stock_lines if r.type == "debit"), Decimal(0)) or any(r.type != "debit" for r in stock_lines):
            raise ValueError("Opening inventory cost must equal the source Stock-in-Hand debit")
        bill_keys = [(r.ledger.casefold(), r.reference.casefold()) for r in self.bills]
        if len(bill_keys) != len(set(bill_keys)):
            raise ValueError("An opening bill reference may appear only once per party")
        known = {r.ledger.casefold(): r for r in self.lines}
        for bill in self.bills:
            line = known.get(bill.ledger.casefold())
            if not line or line.group not in ("Sundry Debtors", "Sundry Creditors") or bill.date >= self.cutover_date:
                raise ValueError("Opening bills must refer to an opening party ledger and predate cutover")
            bill.ledger = line.ledger
        for line in self.lines:
            if line.group in ("Sundry Debtors", "Sundry Creditors"):
                bills = [b for b in self.bills if b.ledger.casefold() == line.ledger.casefold()]
                signed = sum((b.amount * (1 if b.type == "debit" else -1) for b in bills), Decimal(0))
                if signed != line.amount * (1 if line.type == "debit" else -1):
                    raise ValueError(f"Opening bills do not reconcile to {line.ledger}")
        allocations = [(r.name.casefold(), r.godown.casefold(), r.batch.casefold()) for r in self.inventory]
        if len(allocations) != len(set(allocations)):
            raise ValueError("Consolidate duplicate opening stock allocations")
        return self


def resolve_inventory(rows, catalog, mappings):
    from app.services.linked_tally import inventory_key, _unit_equivalent
    items={inventory_key(m["name"]):m for m in catalog["stock_items"]}
    godowns={inventory_key(name):name for name in catalog["godowns"]}
    resolved={}
    issues=[]
    for original in rows:
        row=copy.deepcopy(original)
        alias=mappings.get("stock_items",{}).get(inventory_key(row["name"]))
        target=alias.get("name") if isinstance(alias,dict) else alias
        master=items.get(inventory_key(target or row["name"]))
        location=mappings.get("godowns",{}).get(inventory_key(row["godown"])) or row["godown"]
        godown=godowns.get(inventory_key(location))
        if not master:issues.append(f"Create or confirm the Tally item for {row['name']}")
        if not godown:issues.append(f"Choose a valid Tally godown for {row['godown']}")
        if master and not _unit_equivalent(row["unit"],master["unit"]):issues.append(f"Unit conversion is unresolved for {row['name']}")
        if master and master["batchwise"] and not row["batch"]:issues.append(f"Review the opening batch for {row['name']}")
        if not master or not godown:continue
        row.update(name=master["name"],unit=master["unit"],godown=godown,batch=row["batch"] if master["batchwise"] else "")
        key=(row["name"],row["unit"],row["godown"],row["batch"])
        if key in resolved:
            for field in ("quantity","value"):resolved[key][field]=str(Decimal(resolved[key][field])+Decimal(row[field]))
        else:resolved[key]=row
    if issues:raise ValueError("; ".join(dict.fromkeys(issues)))
    return [resolved[key] for key in sorted(resolved)]


def master_envelope(company, node):
    root = ET.Element("ENVELOPE")
    put(ET.SubElement(root,"HEADER"),"TALLYREQUEST","Import Data")
    data = ET.SubElement(ET.SubElement(root,"BODY"),"IMPORTDATA")
    desc = ET.SubElement(data,"REQUESTDESC")
    put(desc,"REPORTNAME","All Masters")
    put(ET.SubElement(desc,"STATICVARIABLES"),"SVCURRENTCOMPANY",company)
    ET.SubElement(ET.SubElement(data,"REQUESTDATA"),"TALLYMESSAGE").append(node)
    return ET.tostring(root,encoding="unicode")


def signed_native(row):
    return Decimal(row["amount"]) * (-1 if row["type"] == "debit" else 1)


def bill_signature(node):
    return Counter((txt(b,"NAME"), txt(b,"BILLDATE"), num(txt(b,"OPENINGBALANCE") or txt(b,"AMOUNT") or "0"))
        for b in node.findall(".//BILLALLOCATIONS.LIST"))


async def prepare(db, client, plan, actor):
    async with company_post_lock(client, client.tally_company):
        catalog = await refresh_company(db,client)
        if catalog["company_guid"] != plan.company_guid:
            raise HTTPException(409,"The reviewed company identity differs from Tally")
        if client.opening_balances_posted_at:
            raise HTTPException(409,"This company already has an opening operation; reconcile it instead of importing again")
        gateway = TallyGateway(client,client.tally_company,date(1900,1,1),date(2100,12,31))
        if any(active(v) for v in await gateway._vouchers(date(1900,1,1),date(2100,12,31),"GUID,Date,IsCancelled,IsOptional")):
            raise HTTPException(409,"Cutover requires an empty target company. Existing historical books will not be overwritten")
        ledgers = await gateway.collection("OpeningLedgers","Ledger",["Name","OpeningBalance"])
        if any(num(txt(n,"OPENINGBALANCE") or "0") for n in ledgers):
            raise HTTPException(409,"Existing ledger openings require reconciliation, not a second import")
        stocks = await gateway.collection("OpeningStocks","StockItem",["Name","OpeningValue"])
        if any(num(txt(n,"OPENINGVALUE") or "0") for n in stocks):
            raise HTTPException(409,"Existing inventory openings must be reconciled first")
        if (catalog["books_begin"] != plan.cutover_date.strftime("%Y%m%d") or (plan.financial_year_start
                and catalog.get("financial_year_start") != plan.financial_year_start.strftime("%Y%m%d"))) and not plan.align_empty_company_books_begin:
            raise HTTPException(409,"Review the cutover date and explicitly approve aligning the empty target company's books-beginning date")
        payload = plan.model_dump(mode="json")
        payload["source_inventory"]=copy.deepcopy(payload["inventory"])
        try:
            payload["inventory"]=resolve_inventory(payload["inventory"],catalog,
                (client.tally_inventory_mappings or {}).get(plan.company_guid,{}))
        except ValueError as exc:
            raise HTTPException(409,f"Resolve the opening inventory before CA approval: {exc}")
        for source in payload["source_document_ids"]:
            found = (await db.execute(select(Document.id).where(Document.id == source,
                Document.client_id == client.id, Document.tenant_id == client.tenant_id))).scalar_one_or_none()
            if not found: raise HTTPException(422,"Attach opening evidence from this company")
        key = hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()
        old = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
            TallySetupJob.company_guid == plan.company_guid,TallySetupJob.request_key == key))).scalar_one_or_none()
        if old: return job_dict(old)
        payload.update(kind="company_opening",prepared_by=actor)
        job = TallySetupJob(tenant_id=client.tenant_id,client_id=client.id,company_guid=plan.company_guid,
            request_key=key,state="prepared",payload=payload,progress={})
        db.add(job)
        await db.flush()
        await audit_log(db,"client",client.id,"opening_plan_prepared",client_id=client.id,
            tenant_id=client.tenant_id,actor=actor,details={"job_id":job.id,"payload":payload})
        await db.commit()
        return job_dict(job)


async def execute(db, client, job, actor):
    from app.services.posting_controls import intent
    with intent("opening", job.id, actor, copy.deepcopy(job.payload)):
        return await _execute_approved(db, client, job, actor)


async def _execute_approved(db, client, job, actor):
    if job.state == "verified":
        return job_dict(job)
    if not job.payload.get("approved_by"):
        raise HTTPException(409,"A CA admin must approve this opening plan")
    async with company_post_lock(client,client.tally_company):
        if isinstance(job, TallySetupJob):
            await db.refresh(job)
            if job.state == "verified":
                return job_dict(job)
        plan = job.payload
        progress = copy.deepcopy(job.progress or {})
        async def save():
            job.progress = copy.deepcopy(progress)
            await db.commit()
        try:
            catalog = await refresh_company(db,client)
            if catalog["company_guid"] != job.company_guid:
                raise ValueError("Opening plan company identity changed")
            # Master openings are read at cutover. A centuries-wide object period
            # combined with stock batch exports can make Tally unresponsive.
            cutover = date.fromisoformat(plan["cutover_date"])
            gateway = TallyGateway(client,client.tally_company,cutover,cutover)
            if any(active(v) for v in await gateway._vouchers(date(1900,1,1),date(2100,12,31),"GUID,Date,IsCancelled,IsOptional")):
                raise ValueError("Transactions appeared during cutover; reconcile before resuming")
            target = plan["cutover_date"].replace("-","")
            fiscal = (plan.get("financial_year_start") or "").replace("-","")
            if catalog["books_begin"] != target or (fiscal and fiscal != catalog.get("financial_year_start")):
                if not plan["align_empty_company_books_begin"]:
                    raise ValueError("Books-beginning date differs from approved cutover")
                if progress.get("company_date") in ("sending", "verified"):
                    raise ValueError("Reconcile the previous company date change before continuing")
                node=ET.Element("COMPANY",NAME=client.tally_company,ACTION="Alter")
                put(node,"BOOKSFROM",target)
                if fiscal: put(node,"STARTINGFROM",fiscal)
                progress["company_date"]="sending"; await save()
                xml_root(await route_tally_xml(client,master_envelope(client.tally_company,node)))
                company=await gateway.object("Company",client.tally_company,["Name","StartingFrom","BooksFrom"])
                if txt(company,"BOOKSFROM") != target or (fiscal and txt(company,"STARTINGFROM") != fiscal):
                    raise ValueError("Tally did not verify the approved cutover date")
            progress["company_date"]="verified"; await save()
            from app.api.v1.tally import _create_ledger_xml
            for line in plan["lines"]:
                if line["group"] == "Stock-in-Hand": continue
                key="ledger:"+line["ledger"]
                progress["current_step"]="Checking opening ledger: "+line["ledger"]; await save()
                fields=["Name","Parent","OpeningBalance","BillAllocations.*"]
                nodes=await gateway.collection("CutoverLedgers","Ledger",["Name"])
                if not any((n.get("NAME") or txt(n,"NAME")) == line["ledger"] for n in nodes):
                    if line["group"] != "Primary":
                        await gateway.object("Group",line["group"],["Name"])
                    xml_root(await route_tally_xml(client,_create_ledger_xml(client.tally_company,line["ledger"],line["group"])))
                node=await gateway.object("Ledger",line["ledger"],fields)
                bills=[b for b in plan["bills"] if b["ledger"] == line["ledger"]]
                expected=Counter((b["reference"],b["date"].replace("-",""),signed_native(b)) for b in bills)
                matches=num(txt(node,"OPENINGBALANCE") or "0") == signed_native(line) and bill_signature(node) == expected
                if txt(node,"PARENT") != line["group"]:
                    raise ValueError(f"Review the existing group for {line['ledger']}")
                if not matches:
                    if progress.get(key) in ("sending", "verified") or num(txt(node,"OPENINGBALANCE") or "0") or bill_signature(node):
                        raise ValueError(f"Conflicting opening balance for {line['ledger']}; no overwrite was attempted")
                    alter=ET.Element("LEDGER",NAME=line["ledger"],ACTION="Alter")
                    put(alter,"OPENINGBALANCE",signed_native(line))
                    if bills: put(alter,"ISBILLWISEON","Yes")
                    for b in bills:
                        bill=ET.SubElement(alter,"BILLALLOCATIONS.LIST")
                        for tag,value in (("NAME",b["reference"]),("BILLDATE",b["date"].replace("-","")),("OPENINGBALANCE",signed_native(b))): put(bill,tag,value)
                    progress[key]="sending"; await save()
                    xml_root(await route_tally_xml(client,master_envelope(client.tally_company,alter)))
                    node=await gateway.object("Ledger",line["ledger"],fields)
                    if num(txt(node,"OPENINGBALANCE") or "0") != signed_native(line) or bill_signature(node) != expected:
                        raise ValueError(f"Tally did not verify balance and bills for {line['ledger']}")
                progress[key]="verified"; await save()
            grouped=defaultdict(list)
            for row in plan["inventory"]: grouped[row["name"]].append(row)
            progress["current_step"]="Refreshing inventory setup"; await save()
            catalog=await refresh_company(db,client)
            async def read_opening_stocks():
                # StockItem object exports freeze some TallyPrime installations.
                # The native collection export was verified against the affected
                # company. Fetch batch storage fields explicitly; Name is not a
                # batch-name method and must not be requested in that context.
                nodes=await gateway.collection("CutoverStockDetails","StockItem",
                    ["Name","GUID","OpeningBalance","OpeningValue",
                     "BatchAllocations.GodownName","BatchAllocations.BatchName",
                     "BatchAllocations.OpeningBalance","BatchAllocations.OpeningValue"])
                result={}
                for node in nodes:
                    name=node.get("NAME") or txt(node,"NAME")
                    if name in result:
                        raise ValueError(f"Duplicate opening stock export for {name}")
                    result[name]=node
                return result
            stocks={}
            if grouped:
                progress["current_step"]="Reading opening stock allocations"; await save()
                stocks=await read_opening_stocks()
            for name,rows in grouped.items():
                master=next((m for m in catalog["stock_items"] if m["name"] == name),None)
                if not master or any(r["unit"] != master["unit"] or r["godown"] not in catalog["godowns"] for r in rows):
                    raise ValueError(f"Complete item/unit/godown setup for {name}")
                if master["batchwise"] and any(not r["batch"] for r in rows):
                    raise ValueError(f"Review opening batch names for {name}")
                key="stock:"+name
                progress["current_step"]="Checking opening stock: "+name; await save()
                node=stocks.get(name)
                if node is None:
                    raise ValueError(f"Tally did not return opening stock details for {name}")
                if not signature_equal(opening_signature(node),expected_signature(rows)):
                    if progress.get(key) in ("sending", "verified") or num(txt(node,"OPENINGVALUE") or "0"):
                        raise ValueError(f"Conflicting opening stock for {name}")
                    progress[key]="sending"
                    progress["current_step"]="Applying opening stock: "+name; await save()
                    xml_root(await route_tally_xml(client,opening_xml(client.tally_company,name,master["unit"],rows)))
                    progress["current_step"]="Verifying opening stock: "+name; await save()
                    stocks=await read_opening_stocks()
                    node=stocks.get(name)
                    if node is None or not signature_equal(opening_signature(node),expected_signature(rows)):
                        raise ValueError(f"Tally has not verified opening stock for {name}")
                progress[key]="verified"; await save()
            progress["current_step"]="Reconciling final opening totals"; await save()
            all_ledgers=await gateway.collection("CutoverFinalLedgers","Ledger",["Name","OpeningBalance"])
            all_stock=await gateway.collection("CutoverFinalStock","StockItem",["Name","OpeningValue"])
            ledger_total=sum((num(txt(n,"OPENINGBALANCE") or "0") for n in all_ledgers),Decimal(0))
            stock_total=sum((abs(num(txt(n,"OPENINGVALUE") or "0")) for n in all_stock),Decimal(0))
            if ledger_total != stock_total or stock_total != sum((Decimal(r["value"]) for r in plan["inventory"]),Decimal(0)):
                raise ValueError("The complete Tally opening trial balance and inventory do not reconcile; review before posting transactions")
            progress.pop("error",None)
            progress.pop("current_step",None)
            job.state="verified"
            mappings=copy.deepcopy(client.tally_inventory_mappings or {})
            company_maps=mappings.setdefault(job.company_guid,{})
            from app.services.linked_tally import inventory_key
            for row in plan["inventory"]:
                if row.get("source_godown"):
                    company_maps.setdefault("godowns",{})[inventory_key(row["source_godown"])]=row["godown"]
                if row.get("source_name"):
                    company_maps.setdefault("stock_items",{})[inventory_key(row["source_name"]) ]={"name":row["name"],"unit":row["unit"]}
            client.tally_inventory_mappings=mappings
            client.tally_setup={**(client.tally_setup or {}),"cutover_date":plan["cutover_date"],
                "vat_control_ledgers":plan.get("vat_control_ledgers",[]),"accounting_policy":"purchases_opening_closing_stock"}
            client.opening_balances_posted_at=datetime.utcnow()
            client.opening_balances_verified_at=datetime.utcnow()
            client.opening_balances_remote_id=job.id
            client.opening_balances_verification={"verified":True,"job_id":job.id,"company_guid":job.company_guid,"cutover_date":plan["cutover_date"]}
            await audit_log(db,"client",client.id,"company_opening_verified",client_id=client.id,
                tenant_id=client.tenant_id,actor=actor,details={"job_id":job.id})
        except Exception as exc:
            job.state="needs_attention"
            progress["error"]=(progress.get("current_step","Opening verification")+": "+str(exc))[:1000]
        await save()
        return job_dict(job)
