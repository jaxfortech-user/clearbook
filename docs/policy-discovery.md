# Automatic policy discovery

Company discovery reads explicit Tally company fields from the bound company
export. Currency codes and explicit inventory settings populate the policy
view while the catalog is fresh. Tax registration requires an explicit
registration status. A registered company must have a matching
client tax identifier. A standard rate is accepted only from the explicit
company standard-rate field and a verified registered company.

Approved company policy values are reused by company GUID and tenant/client
scope. The capitalization threshold is read only from approved policy.
Disagreement with verified Tally settings pauses automated writes and
document preparation for review. Existing authorization grants remain
separately scoped to their approved policy revision.

The policy view reports printed VAT rates from up to 200 recent documents
with usable PDF text and a matching company tax number. These are
corroboration only. A printed rate may reflect an exemption or a special
transaction and does not establish the company's standard rate.

Tally installations may omit the optional VATRegistrationStatus,
VATRegistrationNumber and VATStandardRate export fields. Missing or
unsupported fields remain unknown. Validate the connector's actual export
against these fields before enabling unattended tax-dependent work.
Refresh company discovery after deploying to obtain the new facts.
Policy approval and creation grants still require an authorized
administrator when no existing approval covers the action.
