from app.services.company_readiness import readiness, impact


def test_unbound_catalog_never_authorizes():
    result = readiness({"company":"A","company_guid":"1"}, {"company":"B","company_guid":"2"})
    assert result["mode"] == "unknown"
    assert not result["can_execute"]


def test_required_questions_and_optional_starters():
    proposal = {"client_id":"c","company":"A","company_guid":"1","documents":2,
                "ledgers":[{"name":"Input VAT","purpose":"Required by documents","selected":False,
                            "sources":["a.pdf"]},
                           {"name":"Office Equipment","purpose":"Optional starter","selected":False}]}
    catalog = {"company":"A","company_guid":"1","ledger_names":["Cash","Rent"],"stock_items":[],
               "units":[],"godowns":[],"stock_groups":[]}
    result = readiness(proposal,catalog)
    assert result["mode"] == "partial"
    assert result["counts"] == {"required":1,"optional":1}
    assert {q["kind"] for q in result["questions"]} == {"ledgers","policy"}
    required = next(r for r in result["masters"] if r["tier"]=="required")
    assert impact(result,[required["id"]])["documents"] == ["a.pdf"]


def test_policy_is_scoped_to_proposal_and_does_not_verify_master():
    proposal = {"client_id":"c","company":"A","company_guid":"1",
                "policy":{"values":{"tax_registered":True,"vat_rate":5}},
                "ledgers":[{"name":"Input VAT","purpose":"Required by documents","selected":False}]}
    catalog = {"company":"A","company_guid":"1","ledger_names":["Cash"],"stock_items":[],
               "units":[],"godowns":[],"stock_groups":[]}
    result = readiness(proposal,catalog)
    assert [q["kind"] for q in result["questions"]] == ["ledgers"]
    assert not result["masters"][0]["verified"]

import unittest

class CompanyReadinessTests(unittest.TestCase):
    def test_unbound_catalog(self):
        test_unbound_catalog_never_authorizes()

    def test_required_questions(self):
        test_required_questions_and_optional_starters()

    def test_scoped_policy(self):
        test_policy_is_scoped_to_proposal_and_does_not_verify_master()
