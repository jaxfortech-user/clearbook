"""Validated trading details shared by extraction, editing and Tally export."""
from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


def require_xml_text(values):
    for value in values:
        if isinstance(value, str) and any((ord(c) < 32 and c not in "\t\n\r") or 0xD800 <= ord(c) <= 0xDFFF or ord(c) in (0xFFFE, 0xFFFF) for c in value):
            raise ValueError("Text contains a character that cannot be sent in Tally XML")


class StockLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    unit_price: Decimal = Field(ge=0, max_digits=18, decimal_places=6)
    per: str = Field(min_length=1, max_length=32)
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    ledger_name: str = Field(min_length=1, max_length=255)
    cost_centre: str | None = Field(default=None, max_length=255)
    godown: str = Field(default="", max_length=255)
    batch: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def reconcile(self):
        require_xml_text(self.model_dump().values())
        if abs(self.quantity * self.unit_price - self.amount) > Decimal("0.01"):
            raise ValueError("Item amount must equal quantity multiplied by rate; record discounts separately")
        return self


def stock_ledger_remainders(entries, stock_items, voucher_type):
    """Remove inventory allocations exactly once, leaving mixed service values.

    Shared by approval validation and XML export. Never consume a different
    ledger, cost centre, party bill allocation or accounting direction.
    """
    from collections import defaultdict
    allocated = defaultdict(Decimal)
    debit = str(voucher_type).casefold() in {"purchase", "credit note"}
    default = {"purchase": "Purchase Account", "credit note": "Sales Return",
               "debit note": "Purchase Return"}.get(str(voucher_type).casefold(), "Sales Account")
    for raw in stock_items:
        item = raw.model_dump() if isinstance(raw, StockLine) else raw
        key = (str(item.get("ledger_name") or default).casefold(), str(item.get("cost_centre") or "").casefold())
        allocated[key] += Decimal(str(item["amount"]))
    result = []
    for raw in entries:
        entry = dict(raw)
        key = (str(entry.get("ledger_name") or "").casefold(), str(entry.get("cost_centre") or "").casefold())
        amount = Decimal(str(entry.get("amount") or 0))
        if entry.get("is_debit") == debit and not entry.get("bill_ref"):
            used = min(amount, allocated[key])
            allocated[key] -= used
            amount -= used
        if amount:
            entry["amount"] = str(amount)
            result.append(entry)
    if any(amount > Decimal("0.01") for amount in allocated.values()):
        raise ValueError("Stock allocations exceed their financial ledger and cost centre amounts")
    return result


def normalize_stock_items(stock_items, voucher_type):
    """Convert extracted/legacy stock rows to the strict Tally stock-line shape."""
    kind = str(voucher_type or "").casefold()
    default_ledger = {"purchase":"Purchase Account","debit note":"Purchase Return",
                      "credit note":"Sales Return"}.get(kind,"Sales Account")
    allowed = {"name", "quantity", "unit_price", "per", "amount", "ledger_name", "cost_centre", "godown", "batch"}
    normalized = []
    for raw in stock_items or []:
        if not isinstance(raw, dict):
            normalized.append(raw)
            continue
        item = dict(raw)
        item["per"] = item.get("per") or item.get("unit")
        item["ledger_name"] = item.get("ledger_name") or item.get("ledger") or default_ledger
        item["cost_centre"] = item.get("cost_centre") or item.get("cost_center")
        discount = Decimal(str(item.get("discount_amount") or 0))
        if not discount.is_finite() or discount < 0:
            raise ValueError("Line discount must be finite and non-negative")
        if discount:
            qty = Decimal(str(item.get("quantity") or 0))
            rate = Decimal(str(item.get("unit_price") or 0))
            amount = Decimal(str(item.get("amount") or 0))
            if not all(v.is_finite() for v in (qty, rate, amount)) or qty <= 0 or abs(qty * rate - discount - amount) > Decimal("0.01"):
                raise ValueError("Printed rate less line discount must reconcile to the net line amount")
            # Tally receives a reconciled effective net rate. Printed rate and
            # discount remain on the source document and its revision history.
            item["unit_price"] = str((amount / qty).quantize(Decimal("0.000001")))
        # VAT is carried at voucher level; stock line VAT fields from extraction
        # are not part of the linked Tally stock-line contract.
        normalized.append({key: value for key, value in item.items() if key in allowed})
    return normalized


class NoteAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stock_line_index: int = Field(ge=0, le=499)
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=6)
    godown: str = Field(default="", max_length=255)
    batch: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def xml_text(self):
        require_xml_text((self.godown, self.batch))
        return self


class TransportDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    date: date
    dispatch_doc_no: str | None = Field(default=None, max_length=120)
    dispatched_through: str | None = Field(default=None, max_length=255)
    destination: str | None = Field(default=None, max_length=255)
    carrier_name: str | None = Field(default=None, max_length=255)
    bill_of_lading_no: str | None = Field(default=None, max_length=120)
    bill_of_lading_date: date | None = None
    motor_vehicle_no: str | None = Field(default=None, max_length=120)
    consignee_name: str | None = Field(default=None, max_length=255)
    consignee_address: str | None = Field(default=None, max_length=2000)
    consignee_state: str | None = Field(default=None, max_length=100)
    consignee_country: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)
    allocations: list[NoteAllocation] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def xml_text(self):
        require_xml_text(self.model_dump().values())
        return self


class DeliveryNote(TransportDetails):
    delivery_note_no: str = Field(min_length=1, max_length=120)


class ReceiptNote(TransportDetails):
    receipt_note_no: str = Field(min_length=1, max_length=120)


class TradingDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_subtype: Literal["item_invoice", "accounting_invoice", "as_voucher"]
    stock_items: list[StockLine] = Field(default_factory=list, max_length=500)
    delivery_notes: list[DeliveryNote] = Field(default_factory=list, max_length=100)
    receipt_notes: list[ReceiptNote] = Field(default_factory=list, max_length=100)
    logistics_mode: Literal["references_only", "linked_notes"] = "references_only"
    party_address: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def consistent(self):
        require_xml_text((self.party_address,))
        if self.invoice_subtype == "item_invoice" and not self.stock_items:
            raise ValueError("Item Invoice needs at least one stock line")
        if self.invoice_subtype != "item_invoice" and self.stock_items:
            raise ValueError("Stock lines are only allowed in Item Invoice mode")
        refs = [d.delivery_note_no.casefold() for d in self.delivery_notes]
        if len(refs) != len(set(refs)):
            raise ValueError("Delivery note numbers must be unique within the invoice")
        refs = [d.receipt_note_no.casefold() for d in self.receipt_notes]
        if len(refs) != len(set(refs)):
            raise ValueError("Receipt note numbers must be unique within the invoice")
        if self.delivery_notes and self.receipt_notes:
            raise ValueError("Use delivery notes for sales or receipt notes for purchases, not both")
        if self.logistics_mode == "linked_notes":
            if self.invoice_subtype != "item_invoice":
                raise ValueError("Linked stock notes require Item Invoice mode")
            notes = self.delivery_notes or self.receipt_notes
            if not notes:
                raise ValueError("Add at least one delivery or receipt note")
            totals = [Decimal(0) for _ in self.stock_items]
            for note in notes:
                if not note.allocations:
                    raise ValueError("Every linked note needs stock quantities")
                indices = [a.stock_line_index for a in note.allocations]
                if len(indices) != len(set(indices)):
                    raise ValueError("Allocate each stock line only once per note")
                for allocation in note.allocations:
                    if allocation.stock_line_index >= len(totals):
                        raise ValueError("A note refers to a stock line that no longer exists")
                    totals[allocation.stock_line_index] += allocation.quantity
            if any(total != line.quantity for total, line in zip(totals, self.stock_items)):
                raise ValueError("Delivery/receipt quantities must total exactly the invoice quantity for every stock line")
        elif any(n.allocations for n in self.delivery_notes + self.receipt_notes):
            raise ValueError("Stock allocations require linked note mode")
        return self


def validate_note_direction(details, voucher_type):
    kind = (voucher_type or "").lower()
    if details.receipt_notes and kind != "purchase":
        raise ValueError("Receipt notes are supported only on purchase invoices")
    if details.delivery_notes and kind != "sales":
        raise ValueError("Delivery notes are supported only on sales invoices; use receipt notes for purchases")


def linked_note_plan(voucher_id, details):
    """Deterministic review plan; this does not create stock movements or send XML."""
    import uuid
    if details.logistics_mode != "linked_notes":
        return []
    result = []
    from decimal import ROUND_HALF_UP
    allocated_amounts = [Decimal(0) for _ in details.stock_items]
    remaining_quantities = [line.quantity for line in details.stock_items]
    for note in details.delivery_notes or details.receipt_notes:
        number = getattr(note, "delivery_note_no", None) or note.receipt_note_no
        note_type = "Delivery Note" if isinstance(note, DeliveryNote) else "Receipt Note"
        remote_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"clearbook:{voucher_id}:{note_type}:{number.casefold()}"))
        items = []
        for a in note.allocations:
            line = details.stock_items[a.stock_line_index]
            remaining_quantities[a.stock_line_index] -= a.quantity
            amount = ((a.quantity * line.unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                      if remaining_quantities[a.stock_line_index] else line.amount - allocated_amounts[a.stock_line_index])
            allocated_amounts[a.stock_line_index] += amount
            items.append({**line.model_dump(mode="json"), "quantity": str(a.quantity), "amount": str(amount),
                          "godown": a.godown, "batch": a.batch, "stock_line_index": a.stock_line_index})
        result.append({"remote_id": remote_id, "tracking_number": remote_id, "voucher_type": note_type,
                       "number": number, "details": note.model_dump(mode="json"), "items": items})
    return result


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


def normalize_receipt_notes(notes):
    result = []
    for note in notes or []:
        if isinstance(note, dict):
            item = dict(note)
            number = item.pop("delivery_note_no", None) or item.pop("number", None)
            item.pop("number", None)
            item["receipt_note_no"] = str(item.get("receipt_note_no") or number or "").strip()
            result.append(item)
    return result


def verify_dispatch_readback(node, delivery_notes=None, receipt_notes=None):
    """Require every exported reference and header to survive Tally read-back."""
    from collections import Counter
    from xml.etree import ElementTree as ET
    from app.api.v1.tally import _apply_dispatch, _dispatch_payload
    _, tags = _apply_dispatch("", _dispatch_payload(delivery_notes, receipt_notes=receipt_notes))
    expected = ET.fromstring(f"<EXPECTED>{tags}</EXPECTED>")
    for tag in {e.tag for e in expected}:
        def signature(element):
            return (element.tag, (element.text or "").strip(), tuple(signature(child) for child in element))
        if Counter(signature(e) for e in expected.findall(tag)) != Counter(signature(e) for e in node.findall(tag)):
            return False
    return True


def verify_stock_readback(node, stock_items, voucher_type=None):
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
    kind = (voucher_type or '').casefold()
    placed_sale = (kind == 'sales' and all(item.get('godown') for item in stock_items)
                   and any(item.get('batch') for item in stock_items))
    if kind in ('credit note','debit note') or placed_sale:
        expected_locations, actual_locations = defaultdict(lambda:[Decimal(0),Decimal(0)]), defaultdict(lambda:[Decimal(0),Decimal(0)])
        for item in stock_items:
            if not placed_sale and (not item.get('godown') or not item.get('batch')):
                return False
            key=(item['name'].casefold(),item['godown'].casefold(),(item.get('batch') or 'Primary Batch').casefold())
            expected_locations[key][0]+=Decimal(str(item['quantity']))
            expected_locations[key][1]+=Decimal(str(item['amount']))
        for line in node.findall('.//ALLINVENTORYENTRIES.LIST'):
            if (line.findtext('ISDEEMEDPOSITIVE') or '').casefold() != ('no' if kind in ('debit note','sales') else 'yes'):
                return False
            for batch in line.findall('BATCHALLOCATIONS.LIST'):
                key=((line.findtext('STOCKITEMNAME') or '').casefold(),
                     (batch.findtext('GODOWNNAME') or '').casefold(),(batch.findtext('BATCHNAME') or '').casefold())
                qty=(batch.findtext('ACTUALQTY') or '').replace(',','').split(maxsplit=1)
                if len(qty)!=2 or not batch.findtext('AMOUNT'):
                    return False
                actual_locations[key][0]+=abs(Decimal(qty[0]))
                actual_locations[key][1]+=abs(Decimal(batch.findtext('AMOUNT')))
        if expected_locations != actual_locations:
            return False
    return (expected.keys() == actual.keys() and expected_allocations.keys() == actual_allocations.keys()
            and all(expected[k][0] == actual[k][0] and abs(expected[k][1] - actual[k][1]) <= Decimal("0.01") for k in expected)
            and all(abs(amount - actual_allocations[k]) <= Decimal("0.01") for k, amount in expected_allocations.items()))
