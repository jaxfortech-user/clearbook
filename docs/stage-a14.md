# Stage A.14 - Autonomous evidence resolution and policy completion

## Evidence and decisions

The policy endpoint and continuous worker use the same company-scoped projection. Each field has a status, a qualitative confidence label and a review flag. Approved settings retain precedence. Verified Tally settings populate missing fields on the bound company. Conflicts remain visible and existing write restrictions still apply. The capitalization threshold is requested only when asset evidence requires it. A policy approval still requires a company administrator and a current evidence version. Master creation requires a separate valid grant.

Payment vouchers, receipts, orders, bank and movement records do not vote on the standard VAT rate. Their printed issuer, recipient, payer, payee, supplier and buyer labels are recorded separately. A supporting or unclassified record with tax signals is held for review. Documents lacking a type still require the full identity and numeric checks. The system never interprets the issuer of a payment as the supplier merely because they issued the payment.

Two distinct company-issued, reconciled documents showing the same positive rate can support a suggestion. Ambiguous identities on tax records, contradictory amounts, conflicting references, multiple rates, incomplete samples and statutory disagreements suppress the suggestion. The bounded sample covers up to 200 recent non-archived extractions per client. On larger sets the UI shows the sample limitation. A suggestion can be copied to the form without checking confirmation. It cannot change the effective policy, create masters or post vouchers.

Transaction currencies do not establish a base currency. The reader uses explicit company codes, formal names or a uniquely bound currency master. VAT registration uses explicit status or matching tax identity with enabled VAT and a current dated record. Historical records must leave a single applicable period. An end date is treated as the first inactive day. Missing or ambiguous settings require evidence. Source diagnostics expose filenames, labels and exclusions without printing source text or tax numbers.

## Rollout and checks

1. Run accounting checks and the connector workflow for the same merge commit. Deploy the API and web app first. No schema change is required.
2. Startup queues active companies with older discovery results through the existing validation queue. Normal source updates, catalogue refreshes and periodic checks maintain the projection. Existing grants and approved revisions are unchanged.
3. Exit the old tray connector and install the matching build on each Windows PC. Older connections keep the original field list. The upgraded connector advertises support for additional scalar fields with each heartbeat. No wildcard export, additional company scan or direct diagnostic POST is required.
4. Allow the normal catalogue refresh. Check Accounting Review, Company accounting policy, Sources and exclusions. Verify the snapshot time, fields returned, document roles and any suppressed suggestions. Unsupported Tally fields may remain absent. Never substitute country or invoice currency for the base currency.
5. Check that the review form shows outstanding items first and that Show all policy fields reveals the remaining values. Verify that user edits invalidate confirmation and that changed evidence prevents stale approvals.

For rollback, restore the previous API and web release using the standard deployment procedure. The extended connector accepts the older safe request set. If needed, exit the connector and restore the backed-up executable. Keep the existing connector configuration.
