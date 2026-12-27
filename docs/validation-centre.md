# AI Accuracy & Validation Centre

The /validation page uses the [Stage A scorer](accounting-benchmark.md). Each firm owns its runs. Staff and admins share visibility within that firm, including answers and reports. Use separate firm accounts for unrelated organisations. Do not give client logins staff permissions to access results.

## Release checks

1. Run the accounting checks with CLEARBOOK_TEST_POSTGRES_URL pointed at an isolated PostgreSQL database. Confirm the validation tests ran without skips. The browser smoke test is node tests/validation.cjs from frontend after a production build. It uses mocked API responses.
2. Back up PostgreSQL and use the normal backend deploy script for the tested commit. Confirm the public readiness response shows that release and database revision 042_validation_centre. The application starts a validation worker in each API process. Verify storage access and set a real RELEASE_SHA.
3. Release the matching frontend. Sign in as staff, open /validation and prepare a small stored run. With a different admin account, check the originals, freeze answers, start and inspect the report. Test live read-back with a known posted voucher and a deliberately missing posting in a test company before enabling operational use.
4. Before a rollback, cancel queued runs and allow outstanding calls to finish. Preserve the additive table when rolling back application code. Downgrading the migration drops validation history.

## Run a benchmark

1. Select New benchmark. Choose a mode and select existing originals from one or more companies. Set each company's catalog according to whether existing mappings were available. This is a cohort label. It does not clear company learning. Limits are 20 companies and 200 files per run, with a 4 MB saved answer limit. Split larger cohorts along complete transaction chains. Files without stored SHA-256 hashes need verified ingestion before selection.
2. Use originals and independently verified accounting records to enter answers. Keep the source set separate from training and corrections. Include related documents in the same company selection. Enter dates in ISO format, positive journal amounts with explicit sides, and transactions in statement order. Empty lists assert that no rows, issues, links or entries are expected. A blank field asserts absence. Do not use blanks for unknown answers.
3. For bulk entry download the answer sheet, complete the expected sections offline and import JSON. Keep company IDs and hashes unchanged. A hash without a company must uniquely identify a selected file. An imported answer replaces the saved answer for that original. Review every imported value, including expected exceptions and ledger names, before submitting. Never derive expected answers from the predictions being evaluated.
4. A different firm administrator checks the sources and either returns the draft with a reason or freezes the answers. A firm admin starts the run. Paid modes require explicit consent. The recorded approval binds the answers, company selections, identities and mode. It records an attestation and cannot prove the reviewer was blind to previous work outside this page.
5. Inspect coverage before reading scores. Open each company and assessment separately. Compare expected and observed values with the original. Assign discrepancies to senior reviewers. Resolution records an investigation without changing scores. Create a retest draft to run again with new approval. Use a new selection if source files or the connected company changed.

## Interpretation

- Current compares saved extraction, including corrections, recalculated candidate relationships, issues and proposed journals. Accounting limits scoring to relationships, issues and journals.
- First pass requires unchanged, release-matched extraction evidence. Older records may have no eligible evidence. Never interpret missing evidence as a successful extraction.
- Fresh AI sends selected originals to the configured provider, incurs usage and scores extraction separately. It does not replace live extraction. It cannot reproduce an earlier model run.
- Live Tally verifies linked posted vouchers through read-only requests. It checks connected company identity and compares verified entries with expected journals. A file with no expected or linked posting can match by absence. This does not search the entire Tally ledger for unrelated or duplicate entries, verify balances or establish tax compliance.
- Full runs current, first pass, live Tally and fresh AI separately. A failed live check can still be followed by paid extraction. Missing evidence or a failed gate prevents an overall pass. The centre never approves masters, prepares vouchers or posts entries.

## Operations and privacy

API workers claim queued runs with database locks. A missing heartbeat for ten minutes marks a running job interrupted. Cancellation prevents subsequent work and discards late results. In-flight requests may still incur charges. Check the audit trail, provider usage, release, connector and company identity before manually retesting. An interrupted run does not retry automatically.

Treat database snapshots, exports and answers as sensitive accounting records. Original preview URLs expire after five minutes. Store downloads only in approved private storage. Include validation_runs in backup, access review and retention procedures. Archived originals can block future inspection without erasing historical answers. No automatic purge is configured.
