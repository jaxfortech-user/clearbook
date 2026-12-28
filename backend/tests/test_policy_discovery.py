import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

from app.services.autonomous_policy import (tally_facts, suggestions, conflicts,
    effective_policy, document_rates)


class PolicyDiscoveryTests(unittest.TestCase):
    def test_verified_tax_fields_and_identity(self):
        company = ET.fromstring("""<COMPANY><BASECURRENCYNAME>AED</BASECURRENCYNAME>
        <ISTRACKINGON>Yes</ISTRACKINGON><VATREGISTRATIONSTATUS>Registered</VATREGISTRATIONSTATUS>
        <VATREGISTRATIONNUMBER>123456789012345</VATREGISTRATIONNUMBER>
        <VATSTANDARDRATE>5%</VATSTANDARDRATE></COMPANY>""")
        self.assertEqual(tally_facts(company, "123456789012345"),
                         dict(currency="AED", inventory_tracking=True, tax_registered=True, vat_rate=5))
        wrong = tally_facts(company, "999999999999999")
        self.assertNotIn("tax_registered", wrong)
        self.assertIn("tax_identity_mismatch", conflicts({}, wrong))

    def test_no_registration_inference_from_number_or_rate(self):
        company = ET.fromstring("""<COMPANY><VATREGISTRATIONNUMBER>123456789012345</VATREGISTRATIONNUMBER>
        <VATSTANDARDRATE>5</VATSTANDARDRATE></COMPANY>""")
        self.assertEqual(tally_facts(company, "123456789012345"), {})
        company = ET.fromstring("<COMPANY><VATREGISTRATIONSTATUS>Not Registered</VATREGISTRATIONSTATUS></COMPANY>")
        self.assertEqual(tally_facts(company), {"tax_registered": False})

    def test_approved_threshold_reused_without_inventing_values(self):
        self.assertEqual(effective_policy({"capitalization_threshold": 1000, "currency": None},
                                          {"currency": "AED"}),
                         {"capitalization_threshold": 1000, "currency": "AED"})
        self.assertNotIn("capitalization_threshold", effective_policy({}, {"currency": "AED"}))

    def test_printed_rates_are_corroboration_only(self):
        data = dict(source_text_method="pdf_text", source_text="Buyer 123456789012345 VAT rate: 5% VAT 0%")
        self.assertEqual(document_rates(data, "123456789012345"), [0, 5])
        self.assertEqual(document_rates(data, "999999999999999"), [])
        self.assertEqual(document_rates(dict(data, source_evidence_review=True), "123456789012345"), [])

    def test_expired_or_unbound_tax_facts_are_not_used(self):
        client = NS(tally_company="Example", connector_id="other", tally_setup={"company_guid":"g",
            "catalog":{"company_guid":"g","company":"Example","connector_id":"p",
            "synced_at":datetime.now(timezone.utc).isoformat(),"policy_facts":{"tax_registered":True}}})
        self.assertEqual(suggestions(client), {})
