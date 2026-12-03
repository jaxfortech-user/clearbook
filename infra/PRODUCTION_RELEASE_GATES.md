# Clearbook production release gates

These items are required before a firm uses Clearbook for live bookkeeping. Code changes alone cannot establish that a client’s Tally company, AWS account, or UAE VAT treatment is correct.

## 1. Apply database migrations

Deploy the application and apply all Alembic migrations through `021_bank_match_uniqueness` in a staging database first. Confirm the new voucher posting-claim and document retention columns exist before starting API and worker processes. Do not use a live client company for the first migration rehearsal.

## 2. Configure AWS evidence and recovery

- Use an EC2 instance role with least-privilege S3, SQS, and Textract permissions. The app supports role credentials when `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are unset.
- Set `S3_BUCKET_NAME`, `S3_SERVER_SIDE_ENCRYPTION=aws:kms`, optional `S3_KMS_KEY_ID`, `SQS_QUEUE_URL`, `AWS_REGION`, `DATABASE_URL`, `SECRET_KEY`, and the exact `ALLOWED_ORIGINS` in the production secret store. The EC2 setup script is only a template; replace every placeholder. Existing documents already uploaded with SSE-S3 need a separately planned migration if the firm requires KMS encryption for the entire archive.
- Turn on S3 bucket versioning, default SSE-KMS encryption, public access blocking, and a tested cross-account or cross-region backup. Send server access logs to a separate logging bucket. AWS allows Object Lock to be enabled on an existing versioned bucket, but it cannot later be disabled; review the irreversible setting and choose its retention mode with counsel/CA before applying it ([AWS Object Lock configuration](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock-configure.html)).
- Configure RDS automated backups and point-in-time recovery to the firm’s approved recovery window. Document retention and legal-hold requirements in the AWS account. App retention dates and legal-hold flags are workflow metadata; they do not configure AWS Object Lock.
- Run and record a restore rehearsal for both the database and source files. A backup that has not been restored is not a proven recovery path.

## 3. Validate Tally before enabling posting

For each client, verify the Tally host/port/company, ledgers, inventory behavior, bill-wise references, VAT ledgers, and accounting period. In a controlled company, prove prepare → maker-checker approval → post → read-back → final status for purchase, sales, payment, receipt, credit note, debit note, and journal. Include a concurrent duplicate request, a timeout after request transmission, Tally offline before transmission, and a Tally rejection. Confirm retries do not create a second voucher and that ambiguous outcomes recover by reading back the stable Clearbook remote ID before any create attempt.

Do not enable a client’s posting until a CA has reviewed and signed this evidence matrix for that Tally configuration.

## 4. CA-validate VAT and close reports

- Approve the UAE FTA Form 201 box mapping and treatment rules against the [FTA VAT Returns User Guide](https://tax.gov.ae/-/media/Files/EN/PDF/Guides/VAT-Returns-User-Guide.pdf) and the client’s actual transactions.
- Reconcile the period’s sales, purchases, reverse-charge, imports, adjustments, recoverable input VAT, and net VAT to live Tally VAT control accounts and source invoices.
- The current VAT screen intentionally reports amounts as not calculated and the VAT approval endpoint is blocked. Remove that block only after the approved mapping, reconciled evidence, and review trail are implemented; do not turn it off with an environment flag.
- Check period-specific bank reconciliation, cash, stock, customer/supplier balances, VAT accounts, and adjustments. Record who reviewed each item.

## 5. Run a controlled pilot

Use separate preparer and approver accounts. For a small set of client LLCs, reconcile Clearbook and Tally independently through one complete monthly close and VAT period. Record each mismatch, its resolution, and the CA reviewer. Keep EmaraTax filing and confirmation under the authorized CA until the client signs off the pilot.

## Evidence-retention note

The default document marker is eight years from upload as a conservative minimum; CA admins can extend it and create an audited application legal hold. The application does not physically purge documents. UAE VAT invoices must be retained for at least five years, while Corporate Tax records must be retained for at least seven years following the end of the relevant Tax Period ([FTA VAT records FAQ](https://tax.gov.ae/en/faq.aspx?keyword=How+long+must+a+taxable+person+retain+VAT+invoices+for%3F), [FTA Corporate Tax records FAQ](https://tax.gov.ae/en/faq.aspx?keyword=How+long+must+I+keep+my+records+for+UAE+CT+purposes%3F)). Confirm each client’s relevant tax-period end, retention schedule, legal holds, backup schedule, and any S3 Object Lock settings with the responsible CA and legal adviser before production use.
