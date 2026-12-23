# Jaxfor Document Intelligence

The shared document upload worker runs this flow for all firms, including new clients. It uses the existing document and audit tables. Install the backend requirements and release the API and worker together before the frontend. No database migration or supplier template is required.

## Operator checks

1. Upload a new single invoice, a continuation PDF, a separate multi-invoice file and a photographed receipt in a test company. The original files remain unchanged.
2. Open Accounting Review, then Review / correct source fields. Check each field against its source line and page. A strong match means that the value appears in the source. A repeated number can appear on the wrong line.
3. Review handwriting, missing evidence and inconsistent totals. Correct the fields and confirm the latest version. Incomplete OCR coverage and ambiguous tax identifiers retain their own checks. Separate invoices must be split when detected. No accounting approval is granted by extraction.
4. Open an existing document with saved source text for display-only checks. Historical approvals stay unchanged. Saving a correction to a current report recomputes checks from saved text without a new AI request. Re-extract explicitly requests another paid run.
5. After verified postings, check the suggestions for another invoice from the same party. Confirm a second client has no access to the first client's history. A firm administrator can exclude or restore a document for future suggestions from its detail page. This leaves posted vouchers and previously prepared suggestions unchanged.
6. As super admin, expand Document intelligence under CA Firms. Compare the recorded usage for a sample document with the provider records before relying on the estimates.

## Cost settings

Set these optional variables in the backend environment before the release. Use contract rates for the configured model and region. Leave unknown values unset.

| Setting | Unit |
| --- | --- |
| DI_INPUT_USD_PER_MILLION | USD per million input tokens |
| DI_OUTPUT_USD_PER_MILLION | USD per million output tokens |
| DI_ANALYSIS_USD_PER_PAGE | Combined forms and tables rate per page |
| DI_DETECT_USD_PER_PAGE | Text detection rate per page |
| DI_MONTHLY_BUDGET_USD | Monthly extraction budget across firms |

The dashboard warns at 80% and 100%. It does not disable processing. Rates are captured at extraction. Missing usage or rates produce partial totals. OCR estimates count submitted pages, including attempted jobs. Provider discounts, transport retries, bank reconciliation and chat are outside the estimate. A retry in this report means a repeat extraction event for that document in the selected UTC month. The fee comparison uses the current annual subscription divided by twelve. It excludes overages, infrastructure, operating costs and taxes.

## Learning and validation limits

The worker consults at most 60 recent approved and verified vouchers for the same firm and client. Matching requires the counterparty name and tax identifier in the current source. Ledger and stock hints are conservative single-line suggestions. They never supply historical monetary values or invoice identifiers. Text extraction can replace vision on matching short single-page digital layouts with no embedded images after two verified vision examples. This still uses AI and requires review. The token difference compares that call to the mean of the matched historical vision calls.

Source matches, flagged runs and correction events measure review activity. For extraction accuracy, compare first-pass results against independently reviewed examples by field and document type. Include new layouts, mixed scripts, poor scans, handwriting and continued tables. Measure false matches as well as missing values. Do not infer language-specific recognition quality or tax filing support from a successful text match.
