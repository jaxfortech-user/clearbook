from app.services import turnstile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock, Mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.api.v1.subscriptions import change, Change, upgrade, firms
from app.models.user import User
from app.models.client import Client
from app.models.tenant import Tenant
from app.models.audit_log import AuditLog
from app.models.subscription import Subscription, Challenge, Notice, Usage, Bill
from app.services import signup
from app.services.subscriptions import meter, summary, guard_request, check_capacity, count_pages
from app.services.trial_notices import milestones


class SignupMobileTests(unittest.TestCase):
    def test_required_mobile_format(self):
        from pydantic import ValidationError
        fields = dict(email="test@example.org", firm="Test Firm", name="Test Owner",
                      country="India", accepted=True, terms_version="2")
        with self.assertRaises(ValidationError):
            signup.Finish(**fields)
        for number in [f"+91{prefix}123456789" for prefix in "6789"] + [
                f"+9715{prefix}1234567" for prefix in "024568"]:
            self.assertEqual(signup.Finish(**fields, mobile=number).mobile, number)
        for number in [None, "", "+915123456789", "+91912345678", "+971511234567",
                       "+9710501234567", "+9715012345678", "+15551234567", "9876543210"]:
            with self.subTest(number=number), self.assertRaises(ValidationError):
                signup.Finish(**fields, mobile=number)


class TurnstileTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostic_is_admin_only_and_signup_stays_closed(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from app.api.v1.turnstile import router
        from app.core.deps import get_current_user

        app = FastAPI()
        app.include_router(router)
        user = SimpleNamespace(id="tester", role="ca_admin")
        app.dependency_overrides[get_current_user] = lambda: user
        url = "/admin/turnstile"
        with patch.object(signup.settings, "SIGNUP_ENABLED", False), \
                patch.object(signup.settings, "SIGNUP_HOSTNAME", "www.jaxforfin.com"), \
                patch.object(turnstile, "verify_captcha", new=AsyncMock()) as verify, \
                patch.object(turnstile, "throttle", new=AsyncMock()) as throttle, \
                patch.object(signup, "send_email", new=AsyncMock()) as send:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.post(url, json={"captcha":"token"})).status_code, 403)
                verify.assert_not_awaited()
                user.role = "super_admin"
                result = await client.post(url, json={"captcha":"token"})
                self.assertEqual(result.json(), {"verified":True, "hostname":"www.jaxforfin.com"})
                throttle.assert_awaited_once()
                verify.assert_awaited_once()
                send.assert_not_awaited()
                with self.assertRaises(HTTPException):
                    signup.enabled()

    async def test_matching_signup_challenge_allows_one_email(self):
        self.enterContext(patch.object(signup,"email_ready",return_value=True))
        db = Mock(execute=AsyncMock(), flush=AsyncMock(), commit=AsyncMock())
        db.execute.return_value = Mock()
        db.execute.return_value.scalar_one_or_none.return_value = None
        payload = signup.Start(email="test@example.org", captcha="token")
        with patch.object(signup, "enabled"), patch.object(signup, "throttle", new=AsyncMock()), \
                patch.object(signup.settings, "SIGNUP_HOSTNAME", "www.jaxforfin.com"), \
                patch.object(signup.settings, "SIGNUP_TURNSTILE_SECRET", "test-only"), \
                patch.object(turnstile.httpx, "AsyncClient") as client, \
                patch.object(signup, "send_email", new=AsyncMock()) as send:
            post = AsyncMock(return_value=SimpleNamespace(raise_for_status=lambda: None,
                json=lambda: dict(success=True, hostname="www.jaxforfin.com", action="signup")))
            client.return_value.__aenter__.return_value.post = post
            self.assertEqual(await signup.start(db, payload, "127.0.0.1"), {"sent": True})
            post.assert_awaited_once_with("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                                          data={"secret": "test-only", "response": "token"})
            send.assert_awaited_once()
            db.commit.assert_awaited_once()

    async def test_reject_before_email_or_database(self):
        valid = dict(success=True, hostname="www.jaxforfin.com", action="signup")
        payload = signup.Start(email="test@example.org", captcha="token")
        with patch.object(signup, "enabled"), patch.object(signup, "throttle", new=AsyncMock()), \
                patch.object(signup.settings, "SIGNUP_HOSTNAME", "www.jaxforfin.com"), \
                patch.object(signup.settings, "SIGNUP_TURNSTILE_SECRET", "test-only"), \
                patch.object(turnstile.httpx, "AsyncClient") as client, \
                patch.object(signup, "send_email", new=AsyncMock()) as send:
            post = AsyncMock()
            client.return_value.__aenter__.return_value.post = post
            for result, status in [
                (dict(valid, action="login"), 400), (dict(valid, hostname="example.org"), 400),
                (dict(valid, success=False), 400), (dict(valid, success="false"), 503),
                (dict(valid, hostname="jaxforfin.com"), 400),
                (dict(success=True, hostname="www.jaxforfin.com"), 400), (None, 503),
            ]:
                with self.subTest(result=result):
                    post.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: result)
                    with self.assertRaises(HTTPException) as error:
                        await signup.start(None, payload, "127.0.0.1")
                    self.assertEqual(error.exception.status_code, status)
            send.assert_not_awaited()


class DB:
    def __init__(self, session):
        self.sync_session = session
        self.add = session.add

    async def execute(self, statement):
        return self.sync_session.execute(statement)

    async def delete(self, row):
        self.sync_session.delete(row)

    async def commit(self):
        self.sync_session.commit()

    async def rollback(self):
        self.sync_session.rollback()

    async def flush(self):
        self.sync_session.flush()


class TrialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine=create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (Tenant, Subscription, Challenge, Notice, Usage, Bill, User, Client, AuditLog):
            model.__table__.create(engine)
        self.s=self.enterContext(Session(engine,expire_on_commit=False))
        self.db=DB(self.s)
        self.now=datetime.utcnow()
        self.email="owner@example.org"
        self.payload=signup.Finish(firm="Sample LLP",email=self.email,code="123456",
            name="A Smith",country="UAE",mobile="+971500000000",password="long test passphrase",accepted=True,terms_version="2")
        self.s.add(Challenge(email=self.email,digest=signup.digest(self.email+":123456"),issued=self.now))
        self.s.commit()
        self.enterContext(patch.object(signup,"enabled"))
        self.enterContext(patch.object(signup,"email_ready",return_value=True))
        self.enterContext(patch.object(signup,"hash_password",return_value="hash"))

    async def enroll(self):
        self.user=await signup.finish(self.db,self.payload)
        self.tid=self.user.tenant_id
        self.sub=self.s.get(Subscription,self.tid)

    async def test_verification_replay_and_legacy(self):
        await self.enroll()
        self.assertEqual(self.sub.owner_id,self.user.id)
        self.assertEqual(self.user.role,"ca_admin")
        self.assertEqual(self.sub.end-self.sub.start,timedelta(days=7))
        self.assertEqual((self.sub.documents,self.sub.pages,self.sub.clients,self.sub.seats),(25,0,1,2))
        with self.assertRaises(HTTPException):
            await signup.finish(self.db,self.payload)
        self.s.add(Tenant(id="legacy",slug="old",name="Existing",plan="trial"))
        await self.db.commit()
        await meter(self.db,"legacy","doc")
        self.assertFalse(self.s.query(Usage).count())

    async def test_existing_test_account_stays_outside_self_service_trials(self):
        from app.api.v1.subscriptions import current

        self.s.add(Tenant(id="internal", slug="test", name="Internal testing", plan="trial"))
        tester = User(tenant_id="internal", email=self.email, hashed_password="test", role="ca_admin")
        self.s.add(tester)
        self.s.commit()
        # Even a valid signup code must not enroll an existing account.
        with self.assertRaises(HTTPException) as error:
            await signup.finish(self.db, self.payload.model_copy(update={"email": self.email.upper()}))
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(await current(self.db, tester))
        await guard_request(SimpleNamespace(method="POST", url=SimpleNamespace(path="/api/v1/documents")),
                            tester, self.db)
        for index in range(21):
            await meter(self.db, tester.tenant_id, str(index), data=b"test", ext="png")
        self.assertEqual(self.s.query(Subscription).count(), 0)
        self.assertEqual(self.s.query(Usage).count(), 0)
        self.assertEqual(self.s.query(Tenant).count(), 1)

    async def test_google_requires_verified_matching_email_and_bound_subject(self):
        from app.api.v1.subscriptions import GoogleLogin, google_login
        from pydantic import SecretStr

        self.enterContext(patch.object(signup.settings, "SIGNUP_GOOGLE_CLIENT_ID", "test-client"))
        verify = self.enterContext(patch("google.oauth2.id_token.verify_oauth2_token"))
        self.enterContext(patch.object(signup, "throttle", new=AsyncMock()))
        self.enterContext(patch.object(signup, "verify_captcha", new=AsyncMock()))
        send = self.enterContext(patch.object(signup, "send_email", new=AsyncMock()))
        claims = dict(email=self.email, email_verified=True, sub="google-user", hd="example.org")
        start = signup.Start(email=self.email, captcha="test", google_token="test-token")
        for bad in (dict(claims, email_verified="false"), dict(claims, email=None),
                    dict(claims, email="other@example.org"), dict(claims, sub="")):
            verify.return_value = bad
            with self.assertRaises(HTTPException) as error:
                await signup.start(self.db, start, "localhost")
            self.assertEqual(error.exception.status_code, 400)
            self.assertEqual(self.s.query(Tenant).count(), 0)
        verify.return_value = claims
        result = await signup.start(self.db, start, "localhost")
        send.assert_not_awaited()
        payload = self.payload.model_copy(update={"code": None, "password": None,
            "google_proof": SecretStr(result["google_proof"])})
        owner = await signup.finish(self.db, payload)
        with self.assertRaises(HTTPException):
            await signup.finish(self.db, payload)
        self.assertEqual(verify.call_args.args[2], "test-client")
        self.assertEqual(self.s.get(Subscription, owner.tenant_id).google_subject, "google-user")
        request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
        self.enterContext(patch.object(signup, "throttle", new=AsyncMock()))
        session = self.enterContext(patch("app.api.v1.subscriptions.issue_session", new=AsyncMock()))
        login = GoogleLogin(token="test-token")
        verify.return_value = dict(claims, sub="different-user")
        with self.assertRaises(HTTPException) as error:
            await google_login(login, request, self.db)
        self.assertEqual(error.exception.status_code, 403)
        session.assert_not_awaited()
        verify.return_value = claims
        await google_login(login, request, self.db)
        session.assert_awaited_once_with(self.db, owner)

    async def test_google_proof_expiry_and_third_party_challenge(self):
        from pydantic import SecretStr
        self.enterContext(patch.object(signup, "throttle", new=AsyncMock()))
        self.enterContext(patch.object(signup, "verify_captcha", new=AsyncMock()))
        send = self.enterContext(patch.object(signup, "send_email", new=AsyncMock()))
        claims = dict(email="test@gmail.com", email_verified=True, sub="google")
        self.enterContext(patch.object(signup, "google_identity", new=AsyncMock(return_value=claims)))
        start = signup.Start(email=claims["email"], captcha="test", google_token="test")
        result = await signup.start(self.db, start, "localhost")
        send.assert_not_awaited()
        row = self.s.get(Challenge, start.email)
        row.issued -= timedelta(minutes=11)
        with self.assertRaises(HTTPException):
            await signup.finish(self.db, self.payload.model_copy(update={"email": start.email,
                "password": None, "code": None, "google_proof": SecretStr(result["google_proof"])}))
        claims["email"] = self.email
        with patch.object(signup.secrets, "randbelow", return_value=123456):
            result = await signup.start(self.db, start.model_copy(update={"email":self.email}), "localhost")
        self.assertEqual(result, {"sent": True})
        send.assert_awaited_once()
        with self.assertRaises(HTTPException):
            await signup.finish(self.db, self.payload.model_copy(update={"password": None, "code": None,
                "google_proof": SecretStr("123456")}))
        await self.enroll()
        self.assertEqual(self.sub.google_subject, "google")

    async def test_agreement_required_for_current_version(self):
        for fields, status in [({"terms_version":"old"},409), ({"accepted":False},422)]:
            with self.assertRaises(HTTPException) as error:
                await signup.finish(self.db, self.payload.model_copy(update=fields))
            self.assertEqual(error.exception.status_code, status)
        self.assertEqual(self.s.query(Tenant).count(), 0)
        await self.enroll()
        self.assertEqual(self.sub.terms_version, "2")
        self.assertIsNotNone(self.sub.accepted_at)

    async def test_wrong_codes_lock(self):
        for i in range(5):
            with self.assertRaises(HTTPException):
                await signup.finish(self.db,self.payload.model_copy(update={"code":"555555"}))
        with self.assertRaises(HTTPException):
            await self.enroll()
        self.assertEqual(self.s.query(Tenant).count(),0)

    async def test_reservation_failure_retry_and_no_archive_refund(self):
        await self.enroll()
        self.sub.documents=1
        await meter(self.db,self.tid,"a",data=b"x",ext="jpg")
        self.assertEqual((await summary(self.db,self.sub))["pending"],1)
        with self.assertRaises(HTTPException):
            await meter(self.db,self.tid,"b",data=b"x",ext="jpg")
        for _ in range(2):
            await meter(self.db,self.tid,"a",event="attempt")
            await meter(self.db,self.tid,"a",event="failed")
            self.assertEqual((await summary(self.db,self.sub))["pending"],0)
        await meter(self.db,self.tid,"a",event="attempt")
        await meter(self.db,self.tid,"a",event="used",tokens=[125,20])
        self.assertEqual(self.sub.input_tokens,125)
        await meter(self.db,self.tid,"a",event="failed")
        self.assertEqual((await summary(self.db,self.sub))["used"],1)
        with self.assertRaises(HTTPException):
            await meter(self.db,self.tid,"a",event="attempt")

    async def test_pdf_and_seats(self):
        import fitz
        with fitz.open() as pdf:
            pdf.new_page()
            pdf.new_page()
            content=pdf.tobytes()
        self.assertEqual(count_pages(content,".pdf"),2)
        await self.enroll()
        self.sub.pages=1
        with self.assertRaises(HTTPException):
            await meter(self.db,self.tid,"doc",data=content,ext=".pdf")
        await check_capacity(self.db,self.tid,User)
        self.s.add(User(tenant_id=self.tid,email="other@example.org",hashed_password="test"))
        self.s.add(Client(tenant_id=self.tid,name="First"))
        for model in (Client,User):
            with self.assertRaises(HTTPException):
                await check_capacity(self.db,self.tid,model)

    async def test_expiry_and_scoping(self):
        await self.enroll()
        self.s.add(Client(tenant_id="another",name="Hidden"))
        self.s.add(Client(tenant_id=self.tid,name="Visible"))
        self.sub.end=self.now
        self.s.commit()
        def req(method,path):
            return SimpleNamespace(method=method,url=SimpleNamespace(path="/api/v1/"+path))
        await guard_request(req("GET","documents/a/file-url"),self.user,self.db)
        self.assertEqual(self.s.execute(select(Client.name)).scalars().all(),["Visible"])
        for method,path in (("POST","documents/upload"),("GET","reports/stock"),("POST","vouchers/a/approve")):
            with self.assertRaises(HTTPException) as caught:
                await guard_request(req(method,path),self.user,self.db)
            self.assertEqual(caught.exception.status_code,402)
        with self.assertRaises(HTTPException):
            await meter(self.db,self.tid,"new",data=b"file",ext=".csv")
        await upgrade(self.db,self.user)
        self.assertTrue(self.sub.upgrade_requested)

    async def test_admin_and_notices(self):
        await self.enroll()
        self.assertEqual(milestones(self.sub,20,self.now),["80%"])
        self.assertIn("final day",milestones(self.sub,20,self.sub.end-timedelta(hours=12)))
        self.assertEqual(milestones(self.sub,0,self.sub.end),["expired"])
        admin=SimpleNamespace(email="admin@example.org")
        for action in ("suspend","resume","extend"):
            await change(self.tid,Change(action=action,days=2,reason="Verified request"),self.db,admin)
        self.assertEqual(self.sub.end-self.sub.start,timedelta(days=9))
        await change(self.tid,Change(action="activate",plan="starter",reason="Payment confirmed",
            seats=3),self.db,admin)
        metrics=(await firms(0,self.db,admin))["metrics"]
        self.assertEqual((metrics["annual_cents"],metrics["paid"]),(200000,1))
        self.assertEqual(self.s.query(AuditLog).filter_by(action="subscription_changed").count(),4)

    async def test_usd_annual_and_monthly_overages(self):
        from app.services.billing import statements, anniversary
        self.assertEqual(anniversary(datetime(2024,2,29)),datetime(2025,2,28))
        await self.enroll()
        admin=SimpleNamespace(email="admin@example.org")
        for plan, docs, clients, rate, price in (("starter",5000,5,15,200000),("pro",15000,12,9,450000)):
            await change(self.tid,Change(action="activate",plan=plan,reason="Approved contract"),self.db,admin)
            self.assertEqual((self.sub.documents,self.sub.clients,self.sub.annual_cents),(docs,clients,price))
            self.assertEqual(self.sub.end,anniversary(self.sub.start))
            self.assertEqual(milestones(self.sub,docs,self.now),["80%","90%","100%"])
            with self.assertRaises(HTTPException):
                await change(self.tid,Change(action="activate",plan=plan,reason="Duplicate submit"),self.db,admin)
            self.sub.documents=1
            for key in ("pending","included","extra","another"):
                await meter(self.db,self.tid,plan+key,data=b"x",ext="jpg")
            for key in ("included","extra","extra","another"):
                await meter(self.db,self.tid,plan+key,event="used")
            await meter(self.db,self.tid,plan+"pending",event="failed")
            bills=[b for b in await statements(self.db,self.tid) if b["plan"]==plan]
            self.assertEqual([(b["quantity"],b["total_cents"]) for b in bills],[(1,price),(2,2*rate)])
            self.assertEqual(await statements(self.db,"other"),[])
            self.sub.end=self.now
        await change(self.tid,Change(action="activate",plan="enterprise",enterprise_usd=9800,
                                    reason="Signed custom agreement"),self.db,admin)
        self.assertEqual((self.sub.clients,self.sub.documents,self.sub.annual_cents),(0,0,980000))
        await check_capacity(self.db,self.tid,Client)
        await meter(self.db,self.tid,"unlimited",data=b"x",ext="jpg")
        await meter(self.db,self.tid,"unlimited",event="used")
        self.assertEqual(len(await statements(self.db,self.tid)),5)
        self.assertEqual(milestones(self.sub,1000000,self.now),[])

    async def test_month_boundary_and_paid_client_cap(self):
        from app.services.billing import statements
        await self.enroll()
        admin=SimpleNamespace(email="admin@example.org")
        await change(self.tid,Change(action="activate",plan="starter",reason="Signed order"),self.db,admin)
        for i in range(5):
            await check_capacity(self.db,self.tid,Client)
            self.s.add(Client(tenant_id=self.tid,name=f"Client {i}"))
        with self.assertRaises(HTTPException):
            await check_capacity(self.db,self.tid,Client)
        self.sub.documents=1
        self.sub.start=datetime(2025,12,1)
        for i,day in enumerate([datetime(2025,12,20),datetime(2025,12,31,23,59),datetime(2026,1,1)]):
            await meter(self.db,self.tid,str(i),data=b"x",ext="jpg")
            with patch("app.services.subscriptions.datetime") as clock:
                clock.utcnow.return_value=day
                await meter(self.db,self.tid,str(i),event="used")
        with patch("app.services.billing.datetime") as clock:
            clock.utcnow.return_value=datetime(2026,1,2)
            charges=[(b["month"],b["status"],b["total_cents"]) for b in await statements(self.db,self.tid)
                     if b["kind"]=="overage"]
        self.assertEqual(charges,[("2026-01","accruing",15),("2025-12","issued",15)])

    async def test_trial_multi_page_and_capacity(self):
        import fitz
        await self.enroll()
        with fitz.open() as pdf:
            for _ in range(51):
                pdf.new_page()
            await meter(self.db,self.tid,"multi",data=pdf.tobytes(),ext="pdf")
        await meter(self.db,self.tid,"multi",event="used")
        self.assertEqual((await summary(self.db,self.sub))["used"],1)
        for i in range(24):
            await meter(self.db,self.tid,str(i),data=b"x",ext="jpg")
        with self.assertRaises(HTTPException):
            await meter(self.db,self.tid,"26",data=b"x",ext="jpg")
