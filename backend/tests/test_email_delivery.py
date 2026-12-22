import unittest
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from app.services import email_delivery as mail


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.multiple(mail.settings, EMAIL_PROVIDER="resend",
            EMAIL_FROM="Jaxfor Finance <noreply@example.org>", ALERT_EMAIL_FROM="legacy@example.org",
            RESEND_API_KEY=SecretStr("test-only")))
        self.ses = self.enterContext(patch.object(mail.boto3, "client"))
        client = self.enterContext(patch.object(mail.httpx, "AsyncClient"))
        self.post = client.return_value.__aenter__.return_value.post
        self.request = httpx.Request("POST", "https://api.resend.com/emails")

    async def test_resend(self):
        self.post.return_value = httpx.Response(200, json={"id":"test"}, request=self.request)
        await mail.send_email("user@example.org", "Trial", "A < B", idempotency_key="trial/1")
        args, options = self.post.await_args
        self.assertEqual(args, (str(self.request.url),))
        self.assertEqual(options["headers"]["Authorization"], "Bearer test-only")
        self.assertEqual(options["headers"]["Idempotency-Key"], "trial/1")
        self.assertEqual(options["json"]["to"], ["user@example.org"])
        self.assertIn("A &lt; B", options["json"]["html"])
        self.assertEqual(options["json"]["text"], "A < B")
        self.ses.assert_not_called()

    async def test_no_cross_provider_retry(self):
        for status in (200, 401, 429, 500):
            self.post.return_value = httpx.Response(status, json={}, request=self.request)
            with self.assertRaises(RuntimeError):
                await mail.send_email("user@example.org", "Code", "test")
        self.post.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(RuntimeError):
            await mail.send_email("user@example.org", "Code", "test")
        self.ses.assert_not_called()

    async def test_missing_key_and_legacy_ses(self):
        mail.settings.RESEND_API_KEY = SecretStr("")
        self.assertFalse(mail.email_ready())
        with self.assertRaises(RuntimeError):
            await mail.send_email("user@example.org", "Code", "test")
        mail.settings.EMAIL_PROVIDER = "ses"
        mail.settings.EMAIL_FROM = ""
        await mail.send_email("user@example.org", "Code", "test")
        self.assertEqual(self.ses.return_value.send_email.call_args.kwargs["Source"], "legacy@example.org")
        self.post.assert_not_awaited()
