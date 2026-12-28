# Stage A.13 multi-source policy discovery

## Deployment and compatibility

Deploy the matching API and frontend together. Reload any open review pages. The policy approval API now requires the evidence_version from the current accounting-policy response along with the company GUID, revision and confirmation. Outdated evidence returns HTTP 409. Existing approved settings and authorizations remain in place. There is no schema migration or Windows connector change. Roll the API and frontend back together if required.

On startup the continuous validation worker queues active companies whose previous result lacks policy_discovery. Subsequent document changes trigger the existing validation queue. The policy panel watches the validation generation on the existing heartbeat and reloads on change. It warns about changed evidence during editing. Discovery runs over the 200 most recently updated nonarchived documents with extraction data per tenant and client. A truncated sample suppresses the rate suggestion. The current projection is stored in company_validation.result and policy approvals record the evidence version and source information in the audit log.

## Interpretation

* Verified company fields and approved policy are the only inputs to effective settings. Currency codes in business documents are transaction currencies. They cannot prove a base currency. VAT identifiers on invoices cannot establish registration.
* New digital PDF extractions store the page, normalized bounding box and numeric value for aligned VAT percentage cells. Existing text layers support inline rates and a conservative quantity, unit price, VAT percentage and net table layout. Unknown layouts stay unresolved. There is no automatic PDF re-upload or OCR reprocessing.
* Rate observations require a company role in the source and arithmetic reconciliation. The service checks available extracted rates, line information, discounts, subtotal, tax and total. Duplicate text, file hashes and matching supplier invoice references do not contribute extra votes. A buyer-side observation cannot establish the company's own standard rate.
* Two independent company-issued documents with one positive reconciled rate can suggest review when evidence is complete and free of detected conflicts. Multiple rates may reflect different tax treatments. No suggested rate is applied automatically. Threshold prompts depend on detected asset lines. Changes to masters and postings retain their existing authorization requirements.
* Tally discovery retains bounded exports. It recognizes additional representations of base markers, currency names and dated VAT records when returned. The evidence panel exposes field names and snapshot time without showing tax numbers or raw XML. Unsupported fields may remain absent.

## Acceptance checks

Run the backend suite and the frontend build followed by node tests/automatic-masters.cjs. In staging verify a newly uploaded invoice, a historical text-only invoice, a different tax identity, multiple rates and an archived duplicate. Confirm the evidence generation changes without refreshing Tally manually. Verify a stale approval is refused. Use an isolated Tally company to confirm field availability and check that a transaction currency never overwrites the configured base currency.
