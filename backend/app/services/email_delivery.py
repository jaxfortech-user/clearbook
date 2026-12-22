"""Transactional mail. Never reroute an ambiguous delivery to another provider."""
import asyncio
from html import escape

import boto3
import httpx
from botocore.config import Config

from app.core.config import settings


def email_ready() -> bool:
    if settings.EMAIL_PROVIDER == "resend":
        return bool(settings.EMAIL_FROM.strip() and settings.RESEND_API_KEY.get_secret_value().strip())
    return bool((settings.EMAIL_FROM or settings.ALERT_EMAIL_FROM).strip())


async def send_email(recipient: str, subject: str, body: str, *, idempotency_key: str | None = None):
    if not email_ready():
        raise RuntimeError("Email provider configuration incomplete")
    sender = settings.EMAIL_FROM or settings.ALERT_EMAIL_FROM
    if settings.EMAIL_PROVIDER == "ses":
        def send():
            client = boto3.client("ses", region_name=settings.AWS_REGION,
                                  config=Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 1}))
            client.send_email(Source=sender, Destination={"ToAddresses": [recipient]},
                              Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": body}}})

        await asyncio.to_thread(send)
        return

    headers = {"Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value().strip()}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    html = (
        '<div style="max-width:560px;margin:auto;font:16px Arial;color:#162749">'
        '<h2 style="background:#162749;color:white;padding:24px">Jaxfor Finance</h2>'
        f'<p>{escape(body).replace(chr(10), "<br>")}</p></div>'
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3)) as client:
            response = await client.post("https://api.resend.com/emails", headers=headers,
                json={"from": sender, "to": [recipient], "subject": subject, "text": body, "html": html})
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else "unavailable"
        raise RuntimeError(f"Resend submission failed ({status})") from None
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
        raise RuntimeError("Resend submission was not confirmed")
