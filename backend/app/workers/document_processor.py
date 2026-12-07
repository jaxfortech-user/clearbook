"""SQS compatibility: persist leased extraction work, then acknowledge delivery.

Direct uploads and repeated SQS deliveries use the same extraction pipeline.
"""
import asyncio
import json
import logging
import boto3
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from sqlalchemy.pool import NullPool
from app.core.config import settings
from app.models.document import Document
from app.models.user import User
from app.services.accounting_jobs import enqueue

logger=logging.getLogger(__name__)

async def persist_message(document_id,s3_key):
    task_engine=create_async_engine(settings.DATABASE_URL,poolclass=NullPool)
    try:
        async with async_sessionmaker(task_engine,expire_on_commit=False)() as db:
            doc=(await db.execute(select(Document).where(Document.id==document_id).with_for_update())).scalar_one_or_none()
            if not doc or doc.status=='archived': return
            if doc.s3_key!=s3_key: raise ValueError('Source storage key does not match the saved document')
            if doc.status not in ('uploaded','processing','failed'): return
            user=(await db.execute(select(User).where(User.tenant_id==doc.tenant_id,
                User.email==doc.uploaded_by,User.is_active.is_(True)))).scalar_one_or_none()
            if not user: raise ValueError('The uploading account must be active before extraction')
            await enqueue(db,tenant_id=doc.tenant_id,client_id=doc.client_id,actor_id=user.id,
                action='extract',target_id=doc.id,request_key=f'extract:{doc.id}:initial')
            await db.commit()
    finally:
        await task_engine.dispose()

def process_document(document_id:str,s3_key:str):
    asyncio.run(persist_message(document_id,s3_key))

def run_worker():
    sqs=boto3.client('sqs',aws_access_key_id=settings.AWS_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY or None,region_name=settings.AWS_REGION)
    while True:
        response=sqs.receive_message(QueueUrl=settings.SQS_QUEUE_URL,MaxNumberOfMessages=1,WaitTimeSeconds=10)
        for message in response.get('Messages',[]):
            try:
                body=json.loads(message['Body'])
                process_document(body['document_id'],body['s3_key'])
                sqs.delete_message(QueueUrl=settings.SQS_QUEUE_URL,ReceiptHandle=message['ReceiptHandle'])
            except Exception:
                logger.exception('Could not persist an extraction message; delivery retained for retry/DLQ')

if __name__=='__main__': run_worker()
