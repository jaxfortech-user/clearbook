# Manual EC2 release

The backend GitHub workflow now runs only when explicitly dispatched. Pushing the source code does not restart EC2. The Vercel frontend and EC2 backend are separate releases; new party/invoice features need this backend update.

## Run on the existing Ubuntu EC2 server

Connect using your existing SSH login, then run:

```bash
cd ~/clearbook
git status --short
git pull --ff-only origin main
bash backend/scripts/deploy_backend.sh "$(git rev-parse HEAD)"
```

If the server has local changes, stop and preserve/review them before pulling. Do not reset or delete the server's `.env` file. The script uses the existing `backend/.env`; the repository and Docker image exclude it.

The release script builds the new image, checks for duplicate bank matches, creates a restricted PostgreSQL backup in `~/.clearbook-release-backups`, validates that archive, and applies Alembic migrations through `023_linked_tally_stock_notes` while the old API is still running. Only then does it replace the application container. It verifies database readiness and the exact release identifier. If the new application does not become ready, it restores the previous application image without downgrading accounting data. The dump check is not a full restore rehearsal.

Backup or migration failures stop the release before the API is replaced. Resolve the reported issue before retrying. Migration 021 rejects a voucher matched to more than one bank line; review those records in Clearbook before proceeding.

## Build fails with no space left on device

Run `df -h /` and `docker system df` to inspect disk use. `docker builder prune -af` removes unused build cache and can free space without removing running containers or database volumes. Do not remove PostgreSQL volumes or use a volume-pruning command. Retain the running and previous application images for recovery. Pull the latest source before retrying the release; its PDF dependency is pinned and the release identifier is placed after dependency installation so source-only releases can reuse that layer. If free space remains insufficient after cache cleanup, expand the EC2 disk before another build.

## Repeated statement uploads

Use `backend/scripts/repair_duplicate_statements.py` only after reviewing the retained statement and extra upload IDs. It can run through the existing API container using `docker exec -i clearbook_api python - --keep UUID --archive UUID UUID < backend/scripts/repair_duplicate_statements.py`. Without `--apply`, it validates and previews the proposed action. Add `--apply` to archive validated duplicate uploads.

The script checks every header, balance and transaction, requires the retained statement to be fully matched, and refuses conflicting voucher identities or completed copies. A successful action saves the original statement and transaction snapshots in the audit trail, clears the copies' matches and archives them in one database transaction. It does not delete transactions, change vouchers or call Tally. If it stops with a conflict, inspect the named vouchers; do not bypass that check to finish deployment.

If review establishes that Purchase/Sales/Credit/Debit Note vouchers were incorrectly used as bank matches, `--clear-invoice-links` explicitly audits and removes those unsupported bank links before duplicate validation. The invoices remain unchanged. In this mode the retained statement can remain partly unmatched; it is not marked complete. Conflicting distinct Payment/Receipt vouchers still stop the repair. Unresolved payment lines require review, approval, posting and read-back through the normal workflow afterward.

The updated app excludes archived copies from active reconciliation and month-end totals. Identical/overlapping uploads are rejected, and the existing-statement selector opens the retained reconciliation without uploading it again.

## Verify the public release

```bash
curl --fail https://clearbook-app.duckdns.org/health
curl --fail https://clearbook-app.duckdns.org/health/ready
docker logs --tail 50 clearbook_api
```

Readiness must return `status: ready`, the current commit in `release`, and `database_revision: 023_linked_tally_stock_notes`. If Nginx returns 404 for `/health/ready` but the same path works on `http://127.0.0.1:8000`, check its health-location proxy configuration. The repository's `location /health` prefix forwards this path.

Keep one Uvicorn worker: the Tally connector registry is currently in memory. Confirm the connector reconnects after the restart. Authentication now uses the configured `SECRET_KEY`, so existing sessions may need to sign in again. Use a strong private key value already managed in the server environment; never paste it into a chat or commit it.

## After the backend update

Open the frontend, sign in, and check Customers & Suppliers, an existing invoice, and bank reconciliation. Existing sales/purchase counterparties need verified Party Master records before new invoice postings. VAT 201 approval remains blocked until its mapping and VAT control reconciliation are implemented and validated. This deployment does not substitute for the dedicated Tally acceptance exercise.

## Linked stock-note testing

This release enables the linked posting adapter and recovery controls after migration 023. Follow `infra/LINKED_TALLY_TESTING.md` in the dedicated Meridian Coast test company. The native acceptance exercise has not been run merely by deploying the release. Existing posted invoices are not automatically converted.
