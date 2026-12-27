# Continuous validation

Accounting Review displays the most recent automatic checks for the selected company. A conflict needs investigation. Review means more evidence or a judgement is needed. Open includes incomplete settlements and unmatched movements that can be normal. Follow the original links and correct the source or use the existing review workflow. The next committed edit schedules another check.

These checks measure internal consistency. They cannot determine whether a plausible value was extracted correctly. Keep independently reviewed benchmark answers separate in AI Accuracy & Validation. The worker never calls a paid extractor, signs a review, changes accounting data or reads or writes live Tally. Saved verification only describes the last recorded read-back. Use live verification for changes made outside Jaxfor. Stock comparisons cover linked quantities and saved masters, not physical stock counts. Financial voucher approval now requires exact debit and credit equality and explicit boolean directions.

## Deployment and operations

1. Back up PostgreSQL. Apply Alembic revision 043_continuous_validation before starting the updated API. Allow a maintenance window for trigger installation on busy tables. Deploy the frontend after the API. Existing companies queue automatically. New companies and edits use the same triggers. No company list or manual benchmark is required.
2. Confirm the API lifespan worker is running. Open Accounting Review as firm staff. Verify a company progresses from updating to a timestamped result. Test a correction in a non-production workspace. Check that unrelated firms cannot read the result. The endpoint is GET /api/v1/accounting-review/{client_id}/continuous-validation?offset=0 and returns up to 20 findings.
3. Monitor pending age, failed scopes, worker logs, database load and API memory during backfill. Each worker evaluates one company at a time using its active history in memory. Test the largest portfolios at normal write rates before expanding a rollout. A constantly changing company may remain pending. No queue age target is assumed.

```sql
SELECT count(DISTINCT (tenant_id, client_id)) AS pending,
       now() - min(created_at) AS oldest
FROM validation_changes;
SELECT count(*) AS retrying, max(failures) AS most_failures, min(retry_at) AS next_retry
FROM company_validation WHERE failures > 0;
```

Markers commit with the business transaction. Workers claim the oldest available company, consume its markers and publish in one transaction. A crash rolls back the claim. A concurrent edit leaves a new marker and hides the old result on subsequent reads. Failures clear the result and retry after five seconds with exponential backoff capped at fifteen minutes. Only the latest report is stored. Restrict database access and backups like the underlying financial data.

After changing rules or restoring data without triggers, enqueue a complete refresh once after confirming triggers are enabled.

```sql
INSERT INTO validation_changes (tenant_id, client_id)
SELECT tenant_id, id FROM clients WHERE tenant_id IS NOT NULL
ON CONFLICT DO NOTHING;
```

For rollback, revert the frontend and API first. Revision 042 code can coexist with the extra tables while markers accumulate. Downgrading to 042 drops the queue, reports and triggers. Upgrading again rebuilds the queue from clients.
