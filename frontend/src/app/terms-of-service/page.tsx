import { Contact, PolicyDocument, policyMetadata } from "../policy-document";
import { operator } from "@/lib/policies";

const path = "/terms-of-service";
const summary = "The terms for firms and authorised users who review documents, reconcile accounts and connect their accounting systems to Jaxfor Finance.";
export const metadata = policyMetadata(path, summary);

export default function Page() {
  return <PolicyDocument path={path} summary={summary} sections={[
    ["agreement", "Who can use the service", <>
      <p>These terms are between {operator} and the firm identified at registration or in a signed order. You must be at least 18 and authorised to act for your firm. Use the service for professional or business purposes. A signed order governs conflicting commercial terms. An agreed <a href="/data-processing">Data Processing Agreement</a> governs conflicting processing terms.</p>
    </>],
    ["accounts", "Accounts and client authority", <>
      <p>Give each user a separate account. Keep passwords, verification codes and connector keys private. Administrators must review access, remove departing staff and report suspected misuse promptly. Obtain client authority before sharing documents, connecting a company or initiating a posting. Review the <a href="/privacy-policy">Privacy Policy</a> before inviting users.</p>
    </>],
    ["trial", "Trial and usage limits", <>
      <p>A new self-service trial runs for seven days (168 hours) from successful registration. One firm may use one client and two active users. The trial includes 25 documents. A multipage invoice uploaded as one file counts once. Pending files reserve capacity. Processing attempts, chat and AI usage may also be limited.</p>
      <p>At expiry, access is restricted to selected read-only views and upgrade requests. Keep your source files and save required results before expiry. An upgrade request alone does not activate a paid plan. Existing accounts provisioned separately follow their agreed plan.</p>
    </>],
    ["pricing", "Paid service and cancellation", <>
      <p>Annual document allowances apply across the firm. Starter includes 5,000 documents and Pro includes 15,000. Additional successfully processed documents are billed monthly in USD at $0.15 and $0.09 each respectively. Enterprise includes unlimited clients and documents. Confirm the price, currency, applicable taxes, billing period, renewal, cancellation and refund terms in a written order before starting paid service. Contact us to request cancellation or a change of plan. No payment is authorised by accepting a free trial. Mandatory rights under applicable law remain available.</p>
    </>],
    ["review", "Your review responsibilities", <>
      <p>Jaxfor Finance supports accounting work. It does not issue audit opinions, certify accounts, submit returns on your behalf or replace professional judgement. Check source documents, amounts, tax treatment, currencies, dates and classifications, including Indian GST or UAE VAT where relevant.</p>
      <p>Before approving a Tally entry, confirm the company and accounting period. A queued voucher can post after reconnection. If a request times out, check Tally and the posting history before resubmitting. Maintain independent books, backups and statutory records.</p>
    </>],
    ["ownership", "Ownership and acceptable use", <>
      <p>You retain rights in your records. You authorise us and our providers to handle them as needed to provide, secure and support the requested functions, subject to agreed instructions and law. We retain our software and brand rights. Your firm receives limited access for its authorised work during the agreed term.</p>
      <p>Do not access other firms’ records, bypass usage limits, create duplicate trials, introduce harmful software, falsify records or resell access without written permission.</p>
    </>],
    ["termination", "Suspension and exit", <>
      <p>We may restrict access for security threats, unlawful activity, material breach or overdue amounts under a paid order. Where practicable, we will explain the reason and allow a remedy. Contact us to arrange return or deletion of records before closing a workspace. Ending access does not remove entries already posted to your accounting system.</p>
    </>],
    ["liability", "Service limits and disputes", <>
      <p>Availability depends on connectivity and third-party systems. We cannot guarantee uninterrupted operation or error-free recommendations. Any negotiated service levels and liability limits belong in the signed order. No clause excludes liability that applicable law prevents the parties from excluding.</p>
      <p>Raise disputes with <Contact subject="Service terms"/> and identify the firm, issue and requested resolution. Governing law and forum follow the signed order or, where silent, the applicable rules of jurisdiction and law. Mandatory protections in India or the UAE remain unaffected.</p>
    </>],
    ["changes", "Changes to these terms", <>
      <p>Material changes will be communicated before they apply, with renewed acceptance where required. Keep a copy of the version your firm accepts. Contact <Contact subject="Terms question"/> for clarification or a copy of your agreement.</p>
    </>],
  ]}/>;
}
