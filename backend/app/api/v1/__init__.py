from fastapi import APIRouter, Depends
from app.core.deps import get_current_user
from app.api.v1.clients import router as clients_router
from app.api.v1.documents import router as documents_router
from app.api.v1.vouchers import router as vouchers_router
from app.api.v1.auth import router as auth_router
from app.api.v1.chat import router as chat_router
from app.api.v1.tally import router as tally_router
from app.api.v1.tally_ws import router as tally_ws_router          # NEW
from app.api.v1.connector_key import router as connector_key_router  # NEW
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.reports import router as reports_router
from app.api.v1.bank_reconciliation import router as bank_rec_router
from app.api.v1.checklist import router as checklist_router
from app.api.v1.tenants import router as tenants_router
from app.api.v1.ledgers import router as ledgers_router
from app.api.v1.periods import router as periods_router
from app.api.v1.tally_masters import router as tally_masters_router
from app.api.v1.opening_balances import router as opening_balances_router
from app.api.v1.logistics import router as logistics_router
from app.api.v1.parties import router as parties_router

api_router = APIRouter(prefix="/api/v1")


def include_business_router(router, **kwargs):
    # Public login and connector websocket are the only exceptions below.
    api_router.include_router(router, dependencies=[Depends(get_current_user)], **kwargs)

include_business_router(parties_router, prefix="/parties", tags=["parties"])
from app.api.v1.accounting_review import router as accounting_review_router
include_business_router(accounting_review_router,prefix='/accounting-review',tags=['accounting-review'])
from app.api.v1.month_close import router as month_close_router
include_business_router(month_close_router, prefix="/accounting-review", tags=["accounting-review"])
from app.services.continuous_validation import router as continuous_router
include_business_router(continuous_router, prefix="/accounting-review", tags=["accounting-review"])
from app.api.v1.validation import router as validation_router
include_business_router(validation_router, prefix="/validation", tags=["validation"])
api_router.include_router(auth_router)
from app.api.v1.turnstile import router as turnstile_router
api_router.include_router(turnstile_router)
from app.api.v1.subscriptions import router as subscriptions_router
api_router.include_router(subscriptions_router)
include_business_router(clients_router)
from app.api.v1.tally_workspaces import router as tally_workspaces_router
include_business_router(tally_workspaces_router, prefix="/clients", tags=["tally-workspaces"])
include_business_router(documents_router,     prefix="/documents",           tags=["documents"])
include_business_router(vouchers_router,      prefix="/vouchers",            tags=["vouchers"])
include_business_router(chat_router,          prefix="/chat",                tags=["chat"])
include_business_router(tally_router,         prefix="/tally",               tags=["tally"])
api_router.include_router(tally_ws_router,      prefix="/tally",               tags=["tally-ws"])   # NEW
include_business_router(connector_key_router, prefix="/connector",           tags=["connector"])  # NEW
from app.api.v1.tally_pairing import admin_router as pairing_admin, public_router as pairing_public
include_business_router(pairing_admin, prefix="/connector", tags=["tally-pairing"])
api_router.include_router(pairing_public, tags=["tally-pairing"])
from app.api.v1.tally_queue_api import router as tally_queue_router
include_business_router(tally_queue_router,     prefix="/tally-queue",         tags=["tally-queue"])
include_business_router(dashboard_router,     prefix="/dashboard",           tags=["dashboard"])
include_business_router(reports_router,       prefix="/reports",             tags=["reports"])
include_business_router(bank_rec_router,      prefix="/bank-reconciliation", tags=["bank-reconciliation"])
include_business_router(checklist_router,     prefix="/checklist",           tags=["checklists"])
include_business_router(tenants_router,       prefix="/tenants",             tags=["tenants"])
include_business_router(ledgers_router,       prefix="/ledgers",             tags=["ledgers"])
# ── Periods — 6-phase CA monthly workflow ─────────────────────────────────────
include_business_router(
    periods_router, prefix="/periods", tags=["periods"]
)
include_business_router(tally_masters_router, prefix="/tally-masters", tags=["tally-masters"])
include_business_router(opening_balances_router, prefix="/clients", tags=["opening-balances"])
include_business_router(logistics_router, prefix="/logistics", tags=["logistics"])

from app.api.v1.company_setup import router as company_setup_router
include_business_router(company_setup_router, prefix="/clients", tags=["company-setup"])
from app.api.v1.inventory_operations import router as inventory_operations_router
include_business_router(inventory_operations_router,prefix='/clients',tags=['inventory-operations'])
