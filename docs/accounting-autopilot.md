# Jaxfor AI Autopilot

Open Accounting Review and select a company. All three views use the selected company’s accounting queue. Document counts and decision counts measure different things. One document can have several issues, and one missing ledger can affect several documents.

## Daily workflow

1. Upload documents once. The accounting worker handles extraction, company discovery, preparation and batch comparison. You can close the browser while the worker runs. Use Prepare / refresh checks to rerun preparation if a check stopped, or Refresh batch evidence in Professional Review to retry a comparison.
2. Check AI Autopilot for pending work, waiting records, provisional settlement matches, bank corroboration and unresolved decisions. A match is a suggestion. Verify the underlying source before approving anything.
3. Use Guided Review for unresolved document checks. Compare the source with the proposed entry. Correct fields only with evidence. If a decision requires help, send a question to the review inbox. Do not put passwords, tokens or full account credentials in a note.
4. An accounting administrator can answer from the inbox. The answer remains advice. Correct the source, resolve the master or take the indicated action, then let preparation check the result. Changed source evidence or a changed group of affected documents can invalidate an earlier thread. Earlier messages remain visible in History.
5. In Professional Review, check the decision register, relationship evidence, reconciliations, company setup and proposed entries. Viewing this screen grants no permissions. Review master creation separately. Marking a draft reviewed saves review progress. The existing Approve & queue action authorizes posting to the connected Tally company. Check the destination first.

## Release checks

- Run the accounting checks against the exact release commit. Deploy the API and accounting workers together before the frontend. The existing 041 schema supports the new job and audit events. Avoid running workers from mixed releases. Before rolling back, drain batch_analysis jobs with a compatible worker.
- In staging, use separate trial workspaces for Copper Dune and Saffron Gate. Confirm the connected Tally company and unique company identity for each. Use a clean copy for each run to avoid duplicate uploads.
- Upload each 30-document pack and close the tab. Reopen after the worker drains. Check all 30 files, including supporting documents, and trace each invoice chain, credit, refund, partial allocation and statement movement against the source pack. Record any unexplained differences. Check that no master or voucher was written by preparation.
- Use separate staff and administrator sessions. Ask about a shared blocker. Check that the other company cannot see the request. Answer, refresh and verify the source is still blocked until the underlying correction passes. Change a source in staging and verify the previous decision cannot be applied to the new version.
- Confirm or reject a relationship in one session and check the second session after its next refresh. Check history for the actor and action. Verify that a waiting document produces no guided question until an actionable issue exists.
- For an authorized posting test, use disposable Tally copies. Verify each approved entry by reading it back from the correct company, reconcile stock and account balances, and check for duplicate entries after retries. Keep production posting disabled during trial validation.
