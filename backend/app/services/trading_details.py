"""Validated trading details shared by extraction, editing and Tally export."""
from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StockLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    unit_price: Decimal = Field(ge=0, max_digits=18, decimal_places=6)
    per: str = Field(min_length=1, max_length=32)
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    ledger_name: str = Field(min_length=1, max_length=255)
    cost_centre: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def reconcile(self):
        if abs(self.quantity * self.unit_price - self.amount) > Decimal("0.01"):
            raise ValueError("Item amount must equal quantity multiplied by rate; record discounts separately")
        return self


class DeliveryNote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    delivery_note_no: str = Field(min_length=1, max_length=120)
    date: date
    dispatch_doc_no: str | None = Field(default=None, max_length=120)
    dispatched_through: str | None = Field(default=None, max_length=255)
    destination: str | None = Field(default=None, max_length=255)
    carrier_name: str | None = Field(default=None, max_length=255)
    bill_of_lading_no: str | None = Field(default=None, max_length=120)
    motor_vehicle_no: str | None = Field(default=None, max_length=120)
    consignee_name: str | None = Field(default=None, max_length=255)
    consignee_address: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=2000)


class TradingDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_subtype: Literal["item_invoice", "accounting_invoice", "as_voucher"]
    stock_items: list[StockLine] = Field(default_factory=list, max_length=500)
    delivery_notes: list[DeliveryNote] = Field(default_factory=list, max_length=100)
    party_address: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def consistent(self):
        if self.invoice_subtype == "item_invoice" and not self.stock_items:
            raise ValueError("Item Invoice needs at least one stock line")
        if self.invoice_subtype != "item_invoice" and self.stock_items:
            raise ValueError("Stock lines are only allowed in Item Invoice mode")
        refs = [d.delivery_note_no.casefold() for d in self.delivery_notes]
        if len(refs) != len(set(refs)):
            raise ValueError("Delivery note numbers must be unique within the invoice")
        return self


def normalize_delivery_notes(notes):
    """Accept legacy extraction aliases without discarding dispatch fields."""
    result = []
    for note in notes or []:
        if isinstance(note, dict):
            item = dict(note)
            alias = item.pop("number", None)
            item["delivery_note_no"] = str(item.get("delivery_note_no") or alias or "").strip()
            result.append(item)
    return result


def verify_stock_readback(node, stock_items):
    """Compare quantities/rates/units and every ledger/cost-centre allocation."""
    from collections import defaultdict
    expected, actual = defaultdict(lambda: [Decimal(0), Decimal(0)]), defaultdict(lambda: [Decimal(0), Decimal(0)])
    expected_allocations, actual_allocations = defaultdict(Decimal), defaultdict(Decimal)
    for item in stock_items:
        key = (str(item["name"]).casefold(), str(item.get("per") or item.get("unit")).casefold(), Decimal(str(item["unit_price"])))
        expected[key][0] += Decimal(str(item["quantity"]))
        expected[key][1] += Decimal(str(item["amount"]))
        allocation = (key[0], str(item["ledger_name"]).casefold(), str(item.get("cost_centre") or "").casefold())
        expected_allocations[allocation] += Decimal(str(item["amount"]))
    for line in node.findall(".//ALLINVENTORYENTRIES.LIST"):
        name = (line.findtext("STOCKITEMNAME") or "").casefold()
        qty = (line.findtext("BILLEDQTY") or "").replace(",", "").split(maxsplit=1)
        rate = (line.findtext("RATE") or "").replace(",", "").split("/", 1)[0]
        if len(qty) != 2 or not rate:
            return False
        key = (name, qty[1].casefold(), abs(Decimal(rate)))
        actual[key][0] += abs(Decimal(qty[0]))
        actual[key][1] += abs(Decimal(line.findtext("AMOUNT") or "0"))
        for allocation in line.findall("ACCOUNTINGALLOCATIONS.LIST"):
            ledger = (allocation.findtext("LEDGERNAME") or "").casefold()
            cost_centres = allocation.findall(".//COSTCENTREALLOCATIONS.LIST")
            if cost_centres:
                for cc in cost_centres:
                    actual_allocations[(name, ledger, (cc.findtext("NAME") or "").casefold())] += abs(Decimal(cc.findtext("AMOUNT") or "0"))
            else:
                actual_allocations[(name, ledger, "")] += abs(Decimal(allocation.findtext("AMOUNT") or "0"))
    return (expected.keys() == actual.keys() and expected_allocations.keys() == actual_allocations.keys()
            and all(expected[k][0] == actual[k][0] and abs(expected[k][1] - actual[k][1]) <= Decimal("0.01") for k in expected)
            and all(abs(amount - actual_allocations[k]) <= Decimal("0.01") for k, amount in expected_allocations.items()))
