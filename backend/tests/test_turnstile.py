import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.exceptions import RedisError

from app.api.v1.turnstile import router
from app.core.deps import get_current_user
from app.services import turnstile


class TurnstileCheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(router)
        self.user = SimpleNamespace(id="test", role="super_admin")
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        )
        self.enterContext(patch.object(turnstile.settings, "SIGNUP_HOSTNAME", "www.jaxforfin.com"))
        self.enterContext(patch.object(turnstile.settings, "SIGNUP_TURNSTILE_SECRET", "test-only"))
        redis = self.enterContext(patch.object(turnstile.Redis, "from_url"))
        self.counter = redis.return_value.__aenter__.return_value.eval = AsyncMock(return_value=1)
        cloud = self.enterContext(patch.object(turnstile.httpx, "AsyncClient"))
        self.post = cloud.return_value.__aenter__.return_value.post = AsyncMock()

    async def check(self, token="token"):
        return await self.client.post("/admin/turnstile", json={"captcha": token})

    async def test_access_and_limits(self):
        self.user.role = "ca_admin"
        self.assertEqual((await self.check()).status_code, 403)
        self.user.role = "super_admin"
        self.assertEqual((await self.check("")).status_code, 422)
        self.counter.assert_not_awaited()
        self.counter.return_value = 21
        self.assertEqual((await self.check()).status_code, 429)
        self.counter.side_effect = RedisError()
        self.assertEqual((await self.check()).status_code, 503)
        self.post.assert_not_awaited()

    async def test_challenge_validation(self):
        valid = dict(success=True, hostname="www.jaxforfin.com", action="signup")
        for data, status in [
            (valid, 200), (dict(valid, hostname="jaxforfin.com"), 400),
            (dict(valid, action="login"), 400), (dict(valid, success=False), 400),
            (dict(valid, success="false"), 503), (None, 503),
        ]:
            with self.subTest(data=data):
                self.post.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
                response = await self.check()
                self.assertEqual(response.status_code, status)
                if status == 200:
                    self.assertEqual(response.json(), {"verified": True, "hostname": valid["hostname"]})
