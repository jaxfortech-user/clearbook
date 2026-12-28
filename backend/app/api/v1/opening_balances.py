"""Integrated cutover setup with explicit, audited CA approval."""
import copy
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from app.core.database import get_db
from app.core.deps import get_current_user
from app.api.v1.company_setup import scoped_client
from app.models.tally_setup_job import TallySetupJob
from app.services.opening_plan import OpeningPlan, prepare, execute
from app.services.audit_service import log as audit_log

router=APIRouter()

@router.post("/{client_id}/opening-plan")
async def prepare_opening(client_id: str, body: OpeningPlan, db=Depends(get_db), user=Depends(get_current_user)):
    client=await scoped_client(client_id,db,user)
    if user.role not in ("ca_staff","ca_admin","super_admin"):
        raise HTTPException(403,"CA team access required")
    return await prepare(db,client,body,user.email)

@router.post("/{client_id}/opening-plan/{job_id}/approve")
async def approve_opening(client_id: str, job_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client=await scoped_client(client_id,db,user,lock=True)
    if user.role not in ("ca_admin","super_admin"):
        raise HTTPException(403,"A CA admin must approve company cutover")
    job=(await db.execute(select(TallySetupJob).where(TallySetupJob.id==job_id,
        TallySetupJob.client_id==client.id,TallySetupJob.tenant_id==client.tenant_id).with_for_update())).scalar_one_or_none()
    if not job or job.payload.get("kind")!="company_opening":
        raise HTTPException(404,"Opening plan not found")
    if not job.payload.get("approved_by"):
        from app.services.posting_controls import opening_evidence
        if not job.payload.get("source_document_ids"):
            raise HTTPException(409, "Attach the opening evidence and review the plan again.")
        evidence = await opening_evidence(db, client, job.payload["source_document_ids"])
        self_approved = job.payload["prepared_by"] == user.email
        job.payload={**copy.deepcopy(job.payload),"approved_by":user.email,
            "approval_mode": "single_ca" if self_approved else "independent",
            "self_approved": self_approved, "opening_evidence": evidence}
        await audit_log(db,"client",client.id,"opening_plan_approved",client_id=client.id,
            tenant_id=client.tenant_id,actor=user.email,details={"job_id":job.id,
                "prepared_by":job.payload["prepared_by"],"approved_by":user.email,
                "approval_mode":job.payload["approval_mode"],"self_approved":self_approved})
        await db.commit()
    return await execute(db,client,job,user.email)

@router.post("/{client_id}/opening-balances")
async def legacy_opening(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    await scoped_client(client_id,db,user)
    raise HTTPException(409,"Use the integrated Opening cutover plan in company setup. Separate opening journals could duplicate inventory or omit outstanding bills.")
