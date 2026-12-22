import { Contact, PolicyDocument, policyMetadata } from "../policy-document";
import { operator } from "@/lib/policies";

const path = "/privacy-policy";
const summary = "How we handle account information and client records, where data may travel, and how to exercise your privacy rights.";
export const metadata = policyMetadata(path, summary);

export default function Page() {
  return <PolicyDocument path={path} summary={summary} sections={[
    ["roles", "Who handles your information", <>
      <p>{operator} operates Jaxfor Finance. We decide how to use information for account administration, billing, support and security. When a firm uploads client records, the firm normally directs that processing. A firm acting for another organisation must also follow that organisation’s instructions.</p>
      <p>If your information appears in an invoice or ledger, contact the firm that manages the record first. We can help route a request if you cannot identify the firm.</p>
    </>],
    ["data", "Information and purposes", <>
      <ul><li><strong>Account and firm details.</strong> Name, email, mobile number, country, firm name, role and plan help us set up access, administer trials and respond to requests.</li><li><strong>Sign-in information.</strong> We use password hashes, verification challenges and session identifiers to authenticate you. If you choose Google, we use your email, verification status, account identifier, name and hosted domain when available. Signing in does not grant us access to your Gmail messages or Drive files.</li><li><strong>Financial records.</strong> Invoices, statements, tax identifiers, addresses, bank details, vouchers, ledger entries and uploaded images can identify clients, employees and suppliers. We use them for extraction, matching, reporting and authorised accounting actions.</li><li><strong>Activity and support.</strong> Requests, IP addresses, browser information, error reports, usage counters, approval history and support messages help us resolve issues, enforce limits and investigate abuse.</li></ul>
      <p>Provide only necessary information. Without the required identity and firm details we cannot open a workspace. You can use email verification instead of Google where offered.</p>
    </>],
    ["sharing", "Who receives data", <>
      <p>Authorised firm users see records according to their access. We use providers for hosting, storage, AI processing, email and security. See the <a href="/data-processing#providers">provider list</a> for their functions. Email notifications may include account or queue details. We may disclose information to comply with binding legal orders or to protect legal rights as permitted by law.</p>
      <p>We process information with consent or another ground permitted for the specific purpose under applicable law. These may include performing a requested service, meeting legal duties or protecting systems. A firm must establish its own authority for sharing client records.</p>
    </>],
    ["ai", "AI and human review", <>
      <p>Document images, extracted text, accounting context and questions you submit may go to OCR and AI services. Their output can omit an amount, misread a tax rate or suggest the wrong ledger. Check the original record before relying on an answer or approving a posting. Avoid including unrelated personal information in prompts.</p>
    </>],
    ["locations", "International processing", <>
      <p>Our current AWS backend is in Mumbai, India. The configured Resend sending region is Tokyo, Japan. Hosting, email, identity, AI and security providers may process data in additional locations. A UAE firm should expect processing outside the UAE. We do not offer an India-only or UAE-only processing commitment under these standard terms.</p>
      <p>Before transferring restricted records, agree the required safeguards with us. See the <a href="/data-processing#transfers">transfer provisions</a>.</p>
    </>],
    ["retention", "Retention and deletion", <>
      <p>Registration challenges expire after ten minutes. Expiry makes a challenge unusable. Background cleanup may occur later. Trial expiry restricts workspace access and does not erase records. Keep independent copies of originals and contact us to arrange export or deletion.</p>
      <p>Account and workspace records are held while needed to provide the service, address disputes or meet retention duties. When those purposes end, records should be deleted or anonymised. Backups, prior file versions and audit records may persist beyond removal from the active workspace. Confirm a deletion schedule with us before uploading records subject to fixed deadlines.</p>
    </>],
    ["rights", "India and UAE privacy rights", <>
      <p><strong>India.</strong> Depending on the provisions in force, you may request information about processing and sharing, correction, completion, updating or erasure, raise a grievance and nominate a person to exercise rights in the event of death or incapacity. The <a href="https://www.indiacode.nic.in/bitstream/123456789/22037/1/a2023-22.pdf">Digital Personal Data Protection Act</a> has a <a href="https://www.meity.gov.in/static/uploads/2025/11/c56ceae6c383460ca69577428d36828b.pdf">phased commencement</a>. Other applicable rules include India’s sensitive personal data rules while in force.</p>
      <p><strong>United Arab Emirates.</strong> Where the <a href="https://uaelegislation.gov.ae/en/legislations/1972/download">federal personal data law</a> applies, rights may include information, transfer of data, correction, erasure, restriction, objection and human review of certain automated decisions. DIFC, ADGM and some regulated sectors have separate rules.</p>
      <p>Where we rely on consent, you can withdraw it by contacting us. This does not affect earlier lawful processing. Withdrawal may prevent us from continuing the affected service.</p>
    </>],
    ["contact", "Requests and grievances", <>
      <p>Email <Contact subject="Privacy request"/> from your account address with your country, firm and request. Do not attach financial documents or identity papers initially. We may need to verify identity and authority before acting. We will explain any legal limits on your request.</p>
      <p>If unresolved, ask for escalation to the privacy lead. You may also approach the competent authority where available, including India’s Data Protection Board after applicable grievance steps, the UAE Data Office or the relevant free-zone regulator.</p>
    </>],
  ]}/>;
}
