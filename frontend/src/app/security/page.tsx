import { Contact, PolicyDocument, policyMetadata } from "../policy-document";
import { operator } from "@/lib/policies";

const path = "/security";
const summary = "How Jaxfor Finance protects access, what your firm controls and what to do if you suspect a security incident.";
export const metadata = policyMetadata(path, summary);

export default function Page() {
  return <PolicyDocument path={path} summary={summary} sections={[
    ["report", "Report a concern", <>
      <p>Contact {operator} at <Contact subject="Security report"/>. Include the affected feature, approximate time and time zone, the impact and a safe way to reach you. Ask for a secure transfer channel before sharing evidence.</p>
      <p>Do not email passwords, connector keys, verification codes, session tokens, bank statements or unredacted client files. For suspected compromise, alert your firm administrator immediately and pause affected postings.</p>
    </>],
    ["identity", "Identity and permissions", <>
      <p>The service uses password hashes and time-limited access tokens. Registration checks include Cloudflare Turnstile and request limits. Where enabled, Google identity tokens are checked on the server and linked to a specific Google account. A matching email alone does not automatically link an existing user.</p>
      <p>Assign each person a separate account. Review staff access when responsibilities change, remove unused accounts and protect your email and Google accounts with multi-factor authentication.</p>
    </>],
    ["storage", "Storage and infrastructure", <>
      <p>The production API uses an AWS instance role for temporary service credentials. The document bucket has server-side encryption and versioning enabled. The document queue uses service-managed encryption.</p>
      <p>These controls describe the document bucket and queue. They do not establish encryption coverage for every server disk, database, backup or local copy. Request a deployment-specific review before sending records with special handling requirements.</p>
    </>],
    ["tally", "Tally and financial controls", <>
      <p>Keep connector credentials on authorised workstations and restrict who can change company mappings. Verify extracted amounts against original invoices before approval. Review the selected company, voucher and period before posting.</p>
      <p>A disconnected connector can leave approved vouchers queued. On reconnection, check the queue, posting history and Tally books before repeating an action. Preserve timestamps and reference numbers when reporting discrepancies.</p>
    </>],
    ["resilience", "Recovery and supplier review", <>
      <p>The release process checks API readiness and creates a database backup before migrations. A successful backup check does not guarantee a recovery time. Firms should maintain independent exports and confirm recovery objectives in a signed service agreement.</p>
      <p>Review our <a href="/data-processing#providers">provider list</a> before enabling AI or cloud processing. Contact <Contact subject="Security due diligence"/> for evidence relevant to your assessment. This overview makes no claim of independent certification.</p>
    </>],
  ]}/>;
}
