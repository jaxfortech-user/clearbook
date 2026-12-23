import { Contact, PolicyDocument, policyMetadata } from "../policy-document";
import { operator } from "@/lib/policies";

const path = "/data-processing";
const summary = "Proposed processing instructions and safeguards for firms handling client records in India and the UAE. This agreement takes effect only when both parties agree.";
export const metadata = policyMetadata(path, summary);

export default function Page() {
  return <PolicyDocument path={path} summary={summary} sections={[
    ["scope", "Parties and scope", <>
      <p>The customer identified in the service order appoints {operator} to process personal data for the customer’s accounting work. The customer acts as controller or Data Fiduciary, or as an authorised processor for a client. In the latter case, the customer must obtain permission to engage us as a further processor.</p>
      <p>This agreement applies when incorporated into a signed order or otherwise expressly accepted by both parties. Processing for our own account administration is covered separately by our <a href="/privacy-policy">Privacy Policy</a>.</p>
    </>],
    ["schedule", "Processing schedule", <>
      <ul><li><strong>People.</strong> Firm staff, client representatives, customers, suppliers, employees and individuals named in supporting documents.</li><li><strong>Records.</strong> Contact details, signatures, invoice images, payment references, bank information, tax identifiers, accounting entries, prompts and approval records.</li><li><strong>Operations.</strong> Receive, store, extract, classify, reconcile, display, transmit approved entries, report and delete or return information.</li><li><strong>Duration.</strong> The service term and the agreed return, retention and deletion period.</li></ul>
      <p>Exclude unrelated identity documents, medical records, payment credentials and other restricted information unless the parties have documented a lawful purpose and suitable controls.</p>
    </>],
    ["instructions", "Instructions and confidentiality", <>
      <p>The order, enabled features and authorised user actions provide documented instructions. We will process client data only on those instructions or as legally required. We will inform the firm of a binding disclosure requirement where permitted and flag instructions we believe conflict with applicable data protection law.</p>
      <p>We will limit access to personnel who need it for their duties and who are bound by confidentiality. The firm remains responsible for collection notices, lawful authority, accurate instructions and professional confidentiality.</p>
    </>],
    ["providers", "Providers and their functions", <>
      <p>The following services may receive data depending on the features used. A provider’s role may vary by function.</p>
      <ul><li><strong>AWS</strong> hosts the API, stores documents, queues tasks and provides Textract document recognition. Amazon SES is an alternative email provider.</li><li><strong>Vercel</strong> serves the web application and handles web requests.</li><li><strong>OpenAI</strong> processes submitted document content, text or prompts for supported AI features.</li><li><strong>Resend</strong> handles recipient addresses, transactional messages and delivery events.</li><li><strong>Cloudflare Turnstile</strong> evaluates browser and challenge signals to detect automated abuse.</li><li><strong>Google</strong> provides optional identity verification and serves web fonts.</li></ul>
      <p>The firm authorises the listed processing where needed for its selected services. We will impose appropriate contractual obligations on subprocessors and remain responsible for their performance under this agreement. We will notify the firm before material additions or replacements and allow reasonable time to raise a documented data protection objection. If unresolved, the parties will consider an alternative or ending the affected service.</p>
    </>],
    ["transfers", "India and UAE transfers", <>
      <p>Core AWS infrastructure is configured in Mumbai. Resend sending is configured in Tokyo. Other service providers may process data elsewhere. Before enabling an international transfer, the parties will document destinations, provider terms, permitted transfer grounds and additional safeguards required for the records involved.</p>
      <p>For India, assess applicable transfer restrictions, financial data rules and any sector-specific localisation duties. For the UAE, assess federal transfer conditions and any separate sector, <a href="https://www.difc.com/business/registrars-and-commissioners/commissioner-of-data-protection">DIFC</a> or <a href="https://www.adgm.com/operating-in-adgm/office-of-data-protection">ADGM</a> requirements. Pause the affected transfer if its conditions cannot be met.</p>
    </>],
    ["incidents", "Safeguards and incidents", <>
      <p>The parties will maintain controls appropriate to the risks. Our <a href="/security">Security and Trust</a> page describes access, storage and operational safeguards. The firm must secure its devices, user permissions and Tally installation.</p>
      <p>On becoming aware of a personal data breach affecting the firm, we will notify its designated contact without undue delay and within applicable deadlines. We will share available details of the event, records affected, likely consequences and mitigation, provide updates and assist with legally required notifications. Each party retains its own reporting obligations.</p>
    </>],
    ["assistance", "Requests, assessment and audit", <>
      <p>We will refer individual requests to the firm where it controls the processing and assist with access, correction, portability, restriction, deletion and impact assessments as applicable. On reasonable notice we will provide relevant control information and cooperate with proportionate audits under confidentiality safeguards. Reviews must protect other customers’ information and preserve regulators’ powers.</p>
    </>],
    ["exit", "Return and deletion", <>
      <p>At the end of service, the firm may instruct us to return or delete client data and remove remaining copies unless retention is legally required. Agree the export format, deadline, backup lifecycle and deletion confirmation in the order. Retained copies must remain protected and restricted to the reason for retention. Instructions do not remove records held independently in the firm’s books.</p>
      <p>To arrange a signed agreement, submit processing instructions or request a provider review, email <Contact subject="Data processing agreement"/>.</p>
    </>],
  ]}/>;
}
