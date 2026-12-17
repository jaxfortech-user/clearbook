import hashlib
import unittest
from unittest.mock import AsyncMock, Mock, patch
from fastapi import WebSocketDisconnect
from app.api.v1 import tally_ws
from app.core.tally_tunnel import TallyTunnelManager


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_waits_for_valid_health_and_company(self):
        manager = TallyTunnelManager()
        socket = AsyncMock()
        company = hashlib.sha256(b"demo").hexdigest()
        socket.receive_json.side_effect = [
            {"state": "unresponsive", "tally_alive": False, "company_ids": []},
            {"state": "no_company", "tally_alive": False, "company_ids": []},
            {"state": "online", "tally_alive": True, "company_ids": [company]},
            WebSocketDisconnect(),
        ]
        def check(pc):
            self.assertTrue(manager.company_open(pc, " Demo "))
            self.assertFalse(manager.company_open(pc, "Other"))
        with patch.object(tally_ws, "tunnel_manager", manager), patch.object(
            tally_ws, "_connector_for_token", AsyncMock(return_value=("pc", "tenant"))
        ), patch.object(tally_ws, "_set_connector_status", AsyncMock()) as status, patch.object(
            tally_ws, "schedule_queue_retry", Mock(side_effect=check)
        ) as retry:
            await tally_ws.tally_connector_ws(socket, "test")
        retry.assert_called_once_with("pc")
        self.assertEqual([call.args[1] for call in status.await_args_list],
                         ["checking", "tally_unresponsive", "no_company", "connected", "offline"])
        self.assertIsNone(manager.company_open("pc", "Demo"))

    def test_replaced_socket_cannot_clear_new_session(self):
        manager = TallyTunnelManager()
        old, new = Mock(), Mock()
        manager.register("pc", old)
        manager.register("pc", new)
        self.assertFalse(manager.owns("pc", old))
        self.assertFalse(manager.deregister("pc", old))
        self.assertTrue(manager.owns("pc", new))
