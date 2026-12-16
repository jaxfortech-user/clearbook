import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from app.api.v1.reports import get_ageing, get_balance_sheet
from app.core.tally_routing import dashboard_tally_read


class ReportReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_protected_reports(self):
        client = SimpleNamespace(id="a", tally_company="Demo", tally_direct_mode=False)
        result = Mock()
        result.scalar_one.return_value = client
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=True))
        connector = SimpleNamespace(id="pc", name="Shared PC")
        with patch("app.core.tally_routing._connector_for_client", AsyncMock(return_value=connector)), \
             patch("app.core.tally_routing.tunnel_manager.send_and_wait", AsyncMock()) as send:
            for report in (get_balance_sheet, get_ageing):
                async with dashboard_tally_read(client):
                    with self.assertRaises(HTTPException) as busy:
                        await report(request, "a", "2026-07-31", db)
                    self.assertEqual(busy.exception.status_code, 409)
                    self.assertIn("already reading", busy.exception.detail)
                with self.assertRaises(HTTPException) as closed:
                    await report(request, "a", "2026-07-31", db)
                self.assertIn("closed", closed.exception.detail)
            send.assert_not_awaited()
