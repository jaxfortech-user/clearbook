import time
import boto3
from botocore.config import Config
from app.core.config import settings

textract_client = boto3.client(
    "textract",
    aws_access_key_id=settings.AWS_ACCESS_KEY_ID or None,
    aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY or None,
    region_name=settings.AWS_REGION,
    config=Config(connect_timeout=5,read_timeout=30,retries={'max_attempts':2}),
)


def locations(lines):
    return [dict(page=b.get("Page", 1), text=b.get("Text", "")[:500],
                 confidence=b.get("Confidence", 0), box=[
                 round(b.get("Geometry", {}).get("BoundingBox", {}).get(k, 0), 4)
                 for k in ("Left", "Top", "Width", "Height")]) for b in lines[:12000]]


def extract_text_from_s3(s3_key: str, webp_path: str | None = None) -> dict:
    if webp_path:
        from PIL import Image
        from io import BytesIO
        converted=BytesIO()
        with Image.open(webp_path) as source:
            source.convert('RGB').save(converted,format='PNG')
        content=converted.getvalue()
        if len(content)>5*1024*1024:
            raise ValueError('Upload this scan as a searchable PDF or a smaller PNG for source OCR')
        result=textract_client.detect_document_text(Document={'Bytes':content})
        lines=[block for block in result.get('Blocks',[]) if block.get('BlockType')=='LINE']
        return {'raw_text':'\n'.join(line.get('Text','') for line in lines),'forms':{},'locations':locations(lines),
            'avg_confidence':sum(line.get('Confidence',0) for line in lines)/len(lines) if lines else 0,
            'coverage':{'complete':True,'total_pages':1}}
    # Start async job (supports multi-page PDFs)
    response = textract_client.start_document_analysis(
        DocumentLocation={
            "S3Object": {
                "Bucket": settings.S3_BUCKET_NAME,
                "Name": s3_key,
            }
        },
        # Layout/tables support multilingual text including Arabic. Forms has
        # narrower language coverage and is unnecessary for source-text proof.
        FeatureTypes=["TABLES", "LAYOUT"],
    )
    job_id = response["JobId"]

    # Poll until complete
    deadline=time.monotonic()+180
    while True:
        if time.monotonic()>deadline: raise TimeoutError('Source OCR did not finish within three minutes')
        result = textract_client.get_document_analysis(JobId=job_id)
        status = result["JobStatus"]
        if status == "SUCCEEDED":
            break
        elif status in ("FAILED","PARTIAL_SUCCESS"):
            raise Exception(f"Textract job failed for {s3_key}")
        time.sleep(3)
    if result.get('Warnings'): raise ValueError('Source OCR reported incomplete document coverage')

    # Paginate through all results
    blocks = []
    blocks.extend(result.get("Blocks", []))
    next_token = result.get("NextToken")
    seen=set()
    while next_token:
        if next_token in seen or time.monotonic()>deadline: raise TimeoutError('Source OCR pagination could not complete')
        seen.add(next_token)
        page = textract_client.get_document_analysis(JobId=job_id, NextToken=next_token)
        blocks.extend(page.get("Blocks", []))
        next_token = page.get("NextToken")

    # Parse blocks
    raw_text = []
    forms = {}
    confidence_scores = []
    block_map = {b["Id"]: b for b in blocks}

    for block in blocks:
        if block["BlockType"] == "LINE":
            confidence_scores.append(block.get('Confidence',0))
            raw_text.append(block.get("Text", ""))

        if block["BlockType"] == "KEY_VALUE_SET" and "KEY" in block.get("EntityTypes", []):
            key_text = ""
            value_text = ""
            for rel in block.get("Relationships", []):
                if rel["Type"] == "CHILD":
                    for child_id in rel["Ids"]:
                        b = block_map.get(child_id)
                        if b and b["BlockType"] == "WORD":
                            key_text += b.get("Text", "") + " "
                if rel["Type"] == "VALUE":
                    for val_id in rel["Ids"]:
                        val_block = block_map.get(val_id)
                        if val_block:
                            for r in val_block.get("Relationships", []):
                                if r["Type"] == "CHILD":
                                    for c in r["Ids"]:
                                        bb = block_map.get(c)
                                        if bb and bb["BlockType"] == "WORD":
                                            value_text += bb.get("Text", "") + " "
            if key_text.strip():
                forms[key_text.strip()] = value_text.strip()

    avg_confidence = sum(confidence_scores) / len(confidence_scores) if confidence_scores else 0

    return {
        "raw_text": "\n".join(raw_text),
        "forms": forms,
        "locations": locations([b for b in blocks if b["BlockType"]=="LINE"]),
        "avg_confidence": round(avg_confidence, 2),
        'coverage':{'complete':True,'total_pages':result.get('DocumentMetadata',{}).get('Pages')},
    }
