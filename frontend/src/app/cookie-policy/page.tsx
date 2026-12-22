import { Contact, PolicyDocument, policyMetadata } from "../policy-document";
import { operator } from "@/lib/policies";

const path = "/cookie-policy";
const summary = "What Jaxfor Finance stores in your browser, how long it stays there and how to clear it on shared devices.";
export const metadata = policyMetadata(path, summary);

export default function Page() {
  return <PolicyDocument path={path} summary={summary} sections={[
    ["scope", "When browser storage is used", <>
      <p>{operator} uses browser storage to recognise signed-in sessions and display workspace information. Public policy pages can be read without signing in. A cookie travels with matching web requests. Local storage stays in your browser until the site, browser or user removes it.</p>
    </>],
    ["cookie", "Sign-in cookie", <>
      <p><code>clearbook_token</code> helps route signed-in users to protected pages. It is set after sign-in with a maximum lifetime of seven days and a SameSite setting of Lax. The application’s access token can expire sooner. A cookie remaining in your browser does not extend the server’s authorisation period.</p>
    </>],
    ["storage", "Local storage", <>
      <ul><li><code>clearbook_token</code> supplies the access token used for authenticated API requests.</li><li><code>clearbook_user</code> holds profile details such as your user ID, name, email, role and firm ID for the interface.</li></ul>
      <p>These entries have no built-in browser expiry. Signing out clears both entries and the sign-in cookie for this site. Closing a tab alone may leave them in the browser.</p>
    </>],
    ["third-parties", "External services", <>
      <p>Cloudflare Turnstile checks browser signals when a protected form loads. Google Identity Services may use Google sign-in state when you choose a Google account. Google Fonts receives requests for typefaces. Network requests can include IP addresses and browser details even without cookies.</p>
      <p>Provider storage and expiry can vary by browser and service. See <a href="https://policies.google.com/technologies/cookies">Google’s cookie information</a> and <a href="https://www.cloudflare.com/privacypolicy/">Cloudflare’s privacy notice</a>.</p>
    </>],
    ["controls", "Your choices", <>
      <p>Sign out before leaving a shared device. To clear stored data manually, open your browser’s site settings, search for jaxforfin.com and clear cookies and site data for the domains you used. This may sign you out and require another security check.</p>
      <p>Blocking cookies or local storage may prevent sign-in. Clearing the browser does not close your firm’s account or delete invoices. See the <a href="/privacy-policy#contact">privacy request process</a> or contact <Contact subject="Browser storage"/>.</p>
    </>],
  ]}/>;
}
