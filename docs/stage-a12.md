# Stage A.12 - Safe autonomous discovery and recovery

## Rollout

Use the normal checked backend deployment and matching frontend build. Rebuild the Windows connector using build-connector.yml and install the release on each connected PC. The server accepts the earlier heartbeat format. Older connectors lack the local export guard and pause countdown. No database migration or company-specific setup is required. Settings update on the next successful catalog refresh for a linked company. Existing approved values retain precedence.

## Discovery boundaries

1. Both request boundaries reject company object exports without a named target and explicit scalar fetch list. Company listing is limited to names. Keep both tally_guard.py modules identical.
2. Read base currency fields first. If unresolved, request five fields from currency masters. Require one explicit base marker or one exact usable company symbol match and a recognized code or formal name. Recheck company GUID. The English name table comes from ICU 78.3. Unknown symbols, country and a single unmarked currency cannot determine base currency.
3. Request only named VAT scalars alongside company identity. Accept explicit registration with a valid identifier or enabled VAT with a matching client identifier and an effective registration date. A feature flag alone is insufficient. Missing or unsupported fields can require review. This checks Tally configuration only.
4. The API serializes traffic for each connector or direct endpoint. The connector serializes local probes and requests. Run one API process for the existing in-memory tunnel registry. Multiple API workers require shared routing and coordination first.
5. Timeouts, cancellation in flight and empty responses pause the route. The connector checks local pending reads and uses the existing name-only probe for recovery. It never terminates Tally.
6. The cooldown is 120 seconds. A failed probe extends recovery. The transport never retries writes. Check readback before resubmitting any write whose outcome is unknown. Direct mode has no connector heartbeat and gates the next request by time only.
7. Failed refreshes leave prior snapshots intact. Partial policy responses retain missing values as dated history within the same binding. History never authorizes changes. Stale evidence is excluded from effective policy.
8. Up to 200 recent client documents can corroborate rates using reliable PDF text with a matching company tax ID. Explicit percentages only. No automatic standard rate from an invoice.
9. The policy panel lists sources, unresolved fields, previous observations and conflicts. A threshold requires approved policy. Discovery grants no new permissions.
10. The authenticated discovery-health route reads connector state without sending XML. The panel checks every 15 seconds when visible. Heartbeats at least 50 seconds old block routing.

## Release checks

Use a disposable company on an isolated workstation. Confirm the connector heartbeat, company identity and actual scalar field availability for each supported Tally version. Verify a non-default currency, a conflicting tax ID, unavailable currency fields and an expired snapshot. Simulate timeouts with a local stub, never a broad export against a running company. Check that the second read is suppressed and a successful probe restores eligibility. Review master changes and voucher readback separately under existing authorizations.

External applications and manual HTTP requests directly to Tally bypass both application guards. Keep those requests out of testing. If a connector release must be rolled back, retain the backend guard and pause automated discovery on the affected PC until its status has been verified.
