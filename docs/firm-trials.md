# CA firm self-service rollout

Self-service enrollment is opt-in. Existing tenants, including older tenants named trial, have no firm_subscriptions row. Their previous entitlement policy remains in place. The original admin provisioning form creates unmetered accounts. Use the new public flow when testing a seven-day trial.

## Configuration

Set these backend environment variables in the deployment environment. Use a secret store for credentials. Never include the Turnstile secret, database URL, signing key or mail credentials in a frontend build.

| Variable | Purpose |
| --- | --- |
| SIGNUP_ENABLED | Defaults to false. Enable only after staging acceptance |
| SIGNUP_HOSTNAME | Exact hostname serving the registration form, without scheme or path |
| SIGNUP_TURNSTILE_SECRET | Turnstile widget secret for that hostname |
| EMAIL_PROVIDER | Set to `resend` for Resend or `ses` for AWS. Defaults to `ses` for existing deployments |
| EMAIL_FROM | Verified sender, e.g. `Jaxfor Finance <noreply@jaxforfin.com>` |
| RESEND_API_KEY | Backend-only sending key restricted to the verified sending domain |
| ALERT_EMAIL_FROM | Legacy SES sender when EMAIL_FROM is empty |
| AWS_REGION | SES region. The deployment identity needs permission to send from the verified address |
| REDIS_URL | Private shared Redis for atomic throttles. Verify reachability and access restrictions |
| SECRET_KEY | Existing stable application signing secret. Keep private |
| SIGNUP_TERMS_VERSION | Version identifying the published pair of terms and privacy documents |
| SIGNUP_BLOCKED_DOMAINS | Optional comma-separated disposable domain list. Overrides defaults |
| UPGRADE_EMAIL | Optional internal mailbox for requests. Requests are always recorded on the dashboard |
| SIGNUP_GOOGLE_CLIENT_ID | Optional Google web client ID for registration and returning owners |
| TRIAL_EXTRACTION_TOKEN_LIMIT | Default 1000000 recorded tokens. Checked before extraction. Concurrent in-flight calls may finish above this threshold |
| EXTRACTION_INPUT_USD_PER_MILLION, EXTRACTION_OUTPUT_USD_PER_MILLION | Optional model rates for estimating recorded extraction cost |

Set these frontend build variables and rebuild.

| Variable | Purpose |
| --- | --- |
| NEXT_PUBLIC_TRIAL_ENABLED | Set to true to promote the trial |
| NEXT_PUBLIC_TURNSTILE_SITE_KEY | Public widget key |
| NEXT_PUBLIC_LEGAL_APPROVED_VERSION | Leave unset for drafts. After approval match the policyVersion in frontend/src/lib/policies.ts and backend SIGNUP_TERMS_VERSION. |
| NEXT_PUBLIC_GOOGLE_CLIENT_ID | Same optional client ID. Authorize the exact frontend origin |
| NEXT_PUBLIC_API_URL | Existing backend base URL |

Configure the production origin in CORS. Pass client IP addresses only through trusted proxy hops. Confirm private network access to Redis and PostgreSQL. Test real delivery with the selected provider before enabling registration. Confirm Google and Turnstile are permitted by site content policies.

## Resend and Google setup

1. Add `jaxforfin.com` in Resend to retain the existing From address. Publish the sending records shown in its dashboard in GoDaddy. Use a distinct return-path host such as `send`. Preserve the SES records for `mail`, existing DKIM selectors, DMARC and web records. Leave receiving disabled.
2. After verification, create a sending-only key. Configure EMAIL_PROVIDER, EMAIL_FROM and RESEND_API_KEY on the backend and recreate the API. Check the provider dashboard for accepted, delivered, bounced and complained messages. SES notification subscriptions only cover SES. Arrange separate Resend monitoring before launch.
3. Send a test to a controlled mailbox. Confirm delivery, sender authentication, the ten-minute code expiry and trial notice delivery. A provider error must not create a usable new code. Switch back explicitly with EMAIL_PROVIDER=ses and a permitted sender only when SES can reach the intended recipients. There is no automatic failover after an uncertain response.
4. Create a Google web client with authorized JavaScript origin `https://www.jaxforfin.com`. Use a separate client for staging. Set both client ID variables and rebuild the frontend. Use Google Identity Services popup credentials. No client secret is required for this flow.
5. Test verified Gmail and hosted Google Workspace signup without a code or password. Check that the one-time signup proof expires after ten minutes. Third-party Google email addresses still require a code and password. Google sign-in only works for the previously linked owner and matching Google subject. Keep the same client ID for returning owners.

## Release and verification

1. Deploy backend via the existing release script with signup disabled. Verify readiness at migration 037_annual_usd. Keep the backup and test restore independently. Downgrading through 035_firm_subscriptions deletes subscription records and must never be used to pause a trial.
2. Confirm a legacy firm can work as before. Use an isolated staging origin and test credentials for first enrollment. Enable the backend, then the frontend flag. Check /signup, /login, /workspace, /workspace-demo and /admin/subscriptions.
3. Check CAPTCHA failures, email retry after 60 seconds, a wrong code, correct code and replay. The owner must be a tenant-scoped CA administrator. Google is optional and linked only at signup.
4. Test one owner plus one staff account, two distinct firms, inaccessible cross-firm file URLs and connectors, file duplicates, concurrent imports, statement uploads, failed extraction retries, and an expired trial. Verify there are no new report reads or accounting postings from expired accounts.
5. Confirm the owner can request an upgrade, the administrator sees the flag, and the audit log shows who changed which limits and why. Test suspension and resumption. Confirm a test connection to Tally separately with a disposable company.
6. Verify notification delivery and retry history. The worker scans every five minutes. Inspect unsent firm_notices rows with six attempts and application logs. Notices use UTC and may be retried after a crash.
7. To pause new signups, turn off SIGNUP_ENABLED and disable the public trial button in the next frontend build. Leave the migrated backend running so enrolled workspaces retain enforcement.

## Turnstile rollout

Create a Managed widget for `jaxforfin.com` with pre-clearance off. This also authorizes `www.jaxforfin.com`. Set the production public site key in Vercel and keep its matching secret only in the backend environment. Use `SIGNUP_HOSTNAME=www.jaxforfin.com` because Vercel redirects the apex domain to www. Confirm the final browser hostname after redirects and include its HTTPS origin in the backend CORS configuration. The server checks both the exact hostname and the `signup` action. Deploy the matching client and server together before enabling enrollment.

Use a separate widget and exact hostname for staging. With signup still disabled, sign in as a super admin and open /admin/turnstile. Select Test Turnstile, complete the challenge, then select Verify challenge. Check the returned hostname. This uses Redis and the signup verifier without sending an email or creating a firm. Verify in staging that an expired or reused token cannot trigger another email, that retry renders a fresh challenge, and that one successful check triggers one code. Keep signup disabled if the real widget and Siteverify have not been tested together.

## Billing and counting

The trial runs for 168 hours from verification. Limits apply per firm across staff. The trial includes 25 files and one active client. A single multipage invoice PDF counts once. Upload each invoice separately. An active duplicate in the same client is reused. File reservations count while pending. Processing failures release capacity, review-required extractions count, and archiving does not restore spent credits. Automatic extraction has three attempts per document and a firm-level attempt check. Statements have an additional hourly throttle. New upload integrations must go through the same metered endpoints. The sample company is a browser simulation with no external posting.

Super-admins activate the agreed annual plan after a signed order, renew expired terms and adjust seats. Trials may be extended without resetting usage. Annual Starter costs USD 2,000 for 5 active clients and 5,000 documents. Pro costs USD 4,500 for 12 clients and 15,000 documents. Enterprise has a negotiated annual USD fee and unlimited documents and clients. Activation requires pending files to finish. It resets usage for the next year, including a February 28 anniversary for leap-day starts. Existing paid agreements keep their previous caps until renewal.

The firm owner and super-admin can download the statement CSV. An annual charge is recorded once per term. Extra Starter and Pro completions accrue at USD 0.15 and 0.09 respectively by UTC calendar month. A month closes automatically at the start of the next month. If renewal occurs mid-month, the statement distinguishes charges by term. No payment processing, collections, tax calculation or automatic renewal is enabled. Review the agreed order before issuing an external invoice. Usage notices at 80%, 90% and 100% use the existing email worker.

Extraction cost estimates use configured rates and recorded tokens, and exclude chat, OCR, provider retries without a response and rolled-back statement transactions.

An expired workspace retains read access to local records. No deletion or Tally reversal runs automatically. Review expired firms at 30 days under the approved retention policy and any applicable holds. Suspending a firm blocks business access. Already dispatched external requests may still finish. Reconcile uncertain writes before resuming.

## Tests

Use a disposable PostgreSQL database for CLEARBOOK_TEST_POSTGRES_URL when running the backend unittest suite. For the isolated browser flow build the frontend with the trial flag set, NEXT_PUBLIC_LEGAL_APPROVED_VERSION=2 and a test site key, then run node tests/trial-flow.cjs. The test intercepts CAPTCHA and API requests and does not send email or contact Tally.
