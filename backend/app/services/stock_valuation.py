"""Weighted-average on-hand valuation from verified posted voucher stock items."""
from collections import defaultdict


def calculate_stock(vouchers) -> dict[str, dict]:
    balances: dict[str, dict] = defaultdict(lambda: {"item_name": "", "unit": "", "qty": 0.0, "value": 0.0, "negative_stock": False})
    for voucher in sorted(vouchers, key=lambda row: (
        row.voucher_date.isoformat() if row.voucher_date else "",
        row.created_at.isoformat() if row.created_at else "",
    )):
        vtype = (voucher.voucher_type or "").strip().lower()
        side = voucher.declared_side or ""
        is_purchase = vtype in {"purchase", "purchase_invoice", "purchase invoice"} or side == "supplier_invoice"
        is_sale = vtype in {"sales", "sales_invoice", "sales invoice"} or side == "our_sales_invoice"
        is_customer_return = vtype in {"credit note", "credit_note"} and side == "our_credit_note"
        is_supplier_return = vtype in {"credit note", "credit_note"} and side == "supplier_credit_note"
        if not any((is_purchase, is_sale, is_customer_return, is_supplier_return)):
            continue
        for item in voucher.stock_items or []:
            name = str(item.get("item_name") or item.get("name") or item.get("description") or "").strip()
            unit = str(item.get("unit") or item.get("per") or "Nos").strip()
            quantity = float(item.get("quantity") or item.get("qty") or 0)
            if not name or quantity <= 0:
                continue
            key = f"{name.casefold()}|{unit.casefold()}"
            state = balances[key]
            state["item_name"], state["unit"] = name, unit
            amount = float(item.get("amount") or item.get("total") or 0)
            average_cost = state["value"] / state["qty"] if state["qty"] > 0 else 0.0
            if is_purchase:
                old_qty = state["qty"]
                state["qty"] += quantity
                if old_qty < 0:
                    state["value"] = amount * max(0.0, state["qty"]) / quantity
                else:
                    state["value"] += amount
            elif is_sale or is_supplier_return:
                state["qty"] -= quantity
                state["value"] -= average_cost * quantity
            elif is_customer_return:
                return_cost = float(item.get("unit_cost") or 0) or average_cost
                state["qty"] += quantity
                state["value"] += return_cost * quantity
            state["negative_stock"] = state["qty"] < -0.0001
            if state["qty"] <= 0:
                state["value"] = 0.0
    return dict(balances)
