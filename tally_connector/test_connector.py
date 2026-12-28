import asyncio
import ctypes
import json
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import connector as c


class WizardLaunchTests(unittest.TestCase):
    def test_wizard_runs_in_separate_process_and_reloads_after_save(self):
        process = SimpleNamespace(poll=lambda: 0, wait=lambda: 0)
        with patch.object(c, "_wizard_process", None), patch.object(
            c.subprocess, "Popen", return_value=process
        ) as launch, patch.object(c._reload, "set") as reload, patch.object(
            c.threading, "Thread"
        ) as thread:
            c._launch_credentials_wizard()
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-1], "--configure")
            thread.call_args.kwargs["target"]()
            reload.assert_called_once()

    def test_cancelled_wizard_does_not_reload(self):
        process = SimpleNamespace(poll=lambda: 1, wait=lambda: 1)
        with patch.object(c, "_wizard_process", None), patch.object(
            c.subprocess, "Popen", return_value=process
        ), patch.object(c._reload, "set") as reload, patch.object(
            c.threading, "Thread"
        ) as thread:
            c._launch_credentials_wizard()
            thread.call_args.kwargs["target"]()
            reload.assert_not_called()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(c._recovering, clear=True))
        self.enterContext(patch.object(c, "pending_local_read", return_value=False))
        self.enterContext(patch.object(c, "RECOVERY_SECONDS", 0))

    async def test_reconnect_respects_cooldown_and_checks_pending_before_resuming(self):
        clock = [100]
        with patch.object(c, "monotonic", lambda: clock[0]), patch.object(
                c, "RECOVERY_SECONDS", 120), patch.object(c, "_state", "checking"), patch.object(
                c, "pending_local_read", side_effect=[False, True, False]) as pending, patch.object(
                c, "forward_to_tally", AsyncMock(side_effect=[TimeoutError(),
                '<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><COLLECTION/></ENVELOPE>'])) as send:
            for now in (100, 115, 219, 220, 325):
                clock[0] = now
                self.assertEqual((await c.probe("localhost", 9000))[0], "unresponsive")
            self.assertEqual(pending.call_count, 2)
            send.assert_awaited_once()
            clock[0] = 340
            self.assertEqual((await c.probe("localhost", 9000))[0], "no_company")
            self.assertEqual(send.await_count, 2)

    async def test_wait_for_tally_to_release_timed_out_connections(self):
        with patch.object(c, "_state", "unresponsive"), patch.object(
                c, "pending_local_read", side_effect=[True, False]), patch.object(
                c, "forward_to_tally", AsyncMock(return_value="<ENVELOPE><HEADER><STATUS>1</STATUS>"
                    "</HEADER><COLLECTION/></ENVELOPE>")) as read:
            self.assertEqual((await c.probe("localhost", 9000))[0], "unresponsive")
            read.assert_not_awaited()
            self.assertEqual((await c.probe("localhost", 9000))[0], "no_company")
            read.assert_awaited_once()

    async def test_unsafe_export_never_reaches_http(self):
        with patch.object(c.httpx, "AsyncClient") as http:
            with self.assertRaises(ValueError):
                await c.forward_to_tally("<HEADER><SUBTYPE>Company</SUBTYPE></HEADER>", "localhost", 9000)
            http.assert_not_called()
        c.validate_export(c._HEALTH_XML)

    async def test_application_response(self):
        body = '<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><COLLECTION>{}</COLLECTION></ENVELOPE>'
        for value, expected in [
            (httpx.ConnectError("closed"), "offline"),
            (TimeoutError(), "unresponsive"),
            ("<html/>", "unresponsive"),
            (body.format(""), "no_company"),
            (body.format('<COMPANY NAME="A &amp; B"/>'), "online"),
        ]:
            with patch.object(c, "forward_to_tally", AsyncMock(side_effect=[value])):
                state, names = await c.probe("localhost", 9000)
                self.assertEqual(expected, state)
                if names:
                    self.assertEqual(names, {c.company_id("a & b")})

    async def test_idle_restart_and_recovery(self):
        stop = threading.Event()
        states = []
        async def send(data):
            message = json.loads(data)
            self.assertIs(message["policy_scalars"],True)
            states.append(message["state"])
            if len(states) == 3:
                stop.set()

        ws = SimpleNamespace(send=send, recv=lambda: asyncio.sleep(2))
        with patch.object(c, "HEALTH_INTERVAL", 0.025), patch.object(
            c, "probe", AsyncMock(side_effect=[("offline", set()), ("unresponsive", set()),
                                              ("online", {c.company_id("Demo")})])
        ):
            await asyncio.wait_for(c.session(ws, stop), 1)
        self.assertEqual(states, ["offline", "unresponsive", "online"])

    async def test_wrong_company_and_timeout_block_new_work(self):
        stop = threading.Event()
        replies = []
        async def send(data):
            msg = json.loads(data)
            if "request_id" in msg:
                replies.append(msg["error"])
                if len(replies) == 3:
                    stop.set()

        def msg(name):
            return json.dumps({"request_id": "123", "xml": f"<SVCURRENTCOMPANY>{name}</SVCURRENTCOMPANY>"})
        ws = SimpleNamespace(send=send, recv=AsyncMock(side_effect=[msg("Wrong"), msg("A &amp; B"), msg("A &amp; B")]))
        with patch.object(c, "probe", AsyncMock(return_value=("online", {c.company_id("A & B")}))), patch.object(
            c, "forward_to_tally", AsyncMock(side_effect=TimeoutError())
        ) as forward:
            await c.session(ws, stop)
        self.assertIn("Wrong", replies[0])
        self.assertIn("did not respond", replies[1])
        self.assertIn("unavailable", replies[2])
        forward.assert_awaited_once()

    def test_rejection(self):
        self.assertTrue(c.rejected(SimpleNamespace(response=SimpleNamespace(status_code=403))))
        self.assertTrue(c.rejected(SimpleNamespace(status_code=401)))
        self.assertTrue(c.rejected(SimpleNamespace(rcvd=SimpleNamespace(code=4001))))
        self.assertFalse(c.rejected(TimeoutError()))

    def test_windows_lock(self):
        with patch.object(c, "_MUTEX_NAME", "TestConnector" + uuid.uuid4().hex):
            handle = c._acquire_single_instance()
            try:
                with self.assertRaises(SystemExit):
                    c._acquire_single_instance()
            finally:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))

    def test_access_denied_stops_safely(self):
        with patch.object(ctypes, "WinDLL") as dll:
            create = dll.return_value.CreateMutexExW
            def denied(*args):
                ctypes.set_last_error(5)
                return None
            create.side_effect = denied
            with self.assertRaises(SystemExit) as result:
                c._acquire_single_instance()
            self.assertEqual(result.exception.code, 1)
            create.assert_called_once_with(None, c._MUTEX_NAME, 0, 0x100000)

    def test_autostart_uses_quoted_current_executable(self):
        with patch.object(c, "winreg") as reg, patch.object(c.sys, "frozen", True, create=True):
            c._set_autostart(True)
            self.assertEqual(reg.SetValueEx.call_args.args[-1], f'"{c.sys.executable}"')
            c._set_autostart(False)
            reg.DeleteValue.assert_called_once()
