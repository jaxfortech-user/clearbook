# Shared company with multiple Tally PCs

All users must belong to the same Jaxfor firm. Each PC needs its own Tally
Connector registered in that firm. The primary company remains the upload
location. Additional workspaces reuse the stored files and extracted evidence.
They keep separate Tally setup, drafts, approvals, and verification results.

1. In Settings → Tally PCs, register and connect each PC with its own setup file.
2. In the client’s Tally tab, assign and verify the primary connection.
3. Under Tally PCs for this company, select the additional connected PC and
   enter the matching company name as shown in Tally. Connect it.
4. In Accounting review, select the company and posting destination. Review
   the proposals for that destination before approving them.
5. Switch destinations to see the other PC’s independent posting status.
   Use Refresh shared documents after adding or correcting source documents.

The same invoice may be posted once to each independent Tally installation.
Use separate test company data when testing. Posting requires the normal
administrator approval and Tally read-back checks. A changed source cannot be
silently substituted for an existing posted entry. Resolve it in the affected
workspace before any further posting.

The database migration preserves existing company IDs and posting records.
Run the migration before starting the updated backend. Verify both PCs with
test data before using the feature for live accounting.
