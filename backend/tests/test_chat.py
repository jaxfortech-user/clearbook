import unittest

from app.api.v1.chat import _answer, _fallback_reply


class ChatFallbackTests(unittest.TestCase):
    def test_explicit_june_close_question_uses_selected_period_checklist(self):
        facts = {
            "client": {"name": "Meridian Coast Plumbing Trading LLC"},
            "period": {
                "label": "June 2026",
                "checklist_complete": 4,
                "checklist_total": 27,
                "checklist_pending": [
                    {"key": "bank", "title": "Reconcile bank statement", "status": "PENDING", "notes": None},
                    {"key": "vat", "title": "Review VAT return", "status": "IN_PROGRESS", "notes": None},
                ],
            },
        }
        sources = [{"id": "check-bank", "type": "checklist", "citation": "[E1]"}]

        reply = _fallback_reply("What’s left on the June 2026 month-end checklist?", facts, sources)

        self.assertIn("June 2026", reply)
        self.assertIn("4/27", reply)
        self.assertIn("Reconcile bank statement", reply)
        self.assertIn("Review VAT return", reply)
        self.assertIn("[E1]", reply)

    def test_missing_client_or_period_requests_context_instead_of_inventing_tasks(self):
        reply = _fallback_reply("What’s left for June close?", {"client": None, "period": None}, [])

        self.assertIn("select a client", reply)
        self.assertIn("accounting period", reply)
        self.assertNotIn("No pending checklist items", reply)


class ChatAnswerContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_question_without_client_requests_client_selection(self):
        reply = await _answer(
            "What’s left for June 2026?", [],
            {"client": None, "period": None}, [],
        )

        self.assertIn("Choose the client", reply)
        self.assertIn("Client selector", reply)

    async def test_close_question_without_period_requests_period_selection(self):
        reply = await _answer(
            "What’s left for June 2026?", [],
            {"client": {"name": "Meridian Coast Plumbing Trading LLC"}, "period": None}, [],
        )

        self.assertIn("Meridian Coast Plumbing Trading LLC", reply)
        self.assertIn("Select the period", reply)

    async def test_close_question_with_context_returns_checklist_evidence_directly(self):
        facts = {
            "client": {"name": "Meridian Coast Plumbing Trading LLC"},
            "period": {
                "label": "June 2026",
                "checklist_complete": 1,
                "checklist_total": 2,
                "checklist_pending": [
                    {"key": "bank", "title": "Reconcile bank statement", "status": "PENDING", "notes": None},
                ],
            },
        }
        sources = [{"id": "check-bank", "type": "checklist", "citation": "[E1]"}]

        reply = await _answer("What’s left for June 2026?", [], facts, sources)

        self.assertIn("June 2026", reply)
        self.assertIn("Reconcile bank statement", reply)
        self.assertIn("[E1]", reply)


if __name__ == "__main__":
    unittest.main()
