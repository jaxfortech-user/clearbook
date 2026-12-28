# Stage A.10 — Continuous authorized setup

Company discovery collects explicit company currency and inventory tracking fields from a GUID-bound Tally export. Fresh values prefill the policy form; unrecognized fields stay unknown. A document tax rate alone cannot establish the company's registration or standard rate. Policy approval remains an administrator action and existing approved policies are reused.

An administrator can authorize future eligible ledger groups and customer or supplier creation for 30 days, alongside exact ledger selections. Each operation requires current source evidence and the original administrator's active authorization. Party automation requires a complete identity, a 15-digit tax identifier and matching name/identifier evidence. The worker rechecks the connected company and explicit policy facts before writes. Changes to the approved policy invalidate grants. Existing review, Tally readback, mapping persistence and affected-draft preparation handle execution and recovery.

Bank, cash, tax, asset and inventory master creation remain reviewed. Unsupported identities and ambiguous sources remain in the review queue. Voucher posting requires separate approval. Check live Tally exports and disposable-company readback before enabling grants in production. Run the PostgreSQL workflow checks and frontend tests before release.
