# Filled-in settings and accounts

Agreeing documents now fill in the company policy form and tick the accounts they settle. This supersedes the "currency is never suggested" rule in the A.13 and A.14 notes for the review form only. Document values never become effective settings by themselves.

| Item | Filled in when | Stays a question when |
| --- | --- | --- |
| VAT registration and rate | Two distinct invoices issued under the company's own tax number show the same positive, reconciled rate | One invoice, several rates, a tax identity or reference conflict, an incomplete sample |
| Currency | The same two invoices print one currency and no checked document shows another | A second currency, conflicting Tally currency records, an unidentified document, an incomplete sample |
| Bank account | The documents name exactly one bank account with strong evidence and Tally has none | Tally already has any bank-like account, or the documents name two |
| Input and Output VAT accounts | The policy is confirmed or verified in Tally and the account rate matches it | The policy is unconfirmed or the rate differs |

Petty cash, warehouses, returns, courier and fixed assets are unchanged and still ask.

## What did not change

- An administrator still confirms the policy and approves the accounts. Nothing is written to Tally before that.
- Approved and verified Tally values always win over documents.
- Automatic ledger grants never cover a filled-in bank or tax account.
- Voucher posting keeps its separate approval and the Phase 1A checks.

## Release

There is no database migration. Deploy the API first, then the web app. Startup queues one recheck per active company because the discovery version is now 17. In a test company check that the form is filled in, that the confirmation box is empty, and that a changed document asks for a fresh review. To roll back, restore the previous API and web release. Approved policies remain valid.

## Rounding, odd documents and terms

- VAT may differ from the calculated amount by one smallest currency unit per invoice line, capped at ten. Posting checks already use this limit.
- A document whose own sums fail is named and set aside. It does not stop the suggestions when it prints the same rate as the other documents. A different rate, currency, tax identity or reference still does.
- Printed terms such as "Payment terms 30 days", "Net 30 days" and "Payment due within 30 days" set the credit period of a new party. Different periods across one party's invoices stay a question. Terms counted from the end of a month are not read.
- A question about the company, such as VAT registration, appears once with every affected document.

## Service income, bank fees and stock groups

- Service and labour lines on a sale go to the company's own service income ledger. A new company gets *Service Revenue* under Sales Accounts. An existing company without such a ledger keeps its general sales ledger, and *Service Revenue* is offered as an optional account.
- An untouched draft that mixed both is rebuilt when checks are refreshed. Reviewed, edited or submitted drafts are never replaced.
- A fee printed on a bank statement proposes *Bank Charges*.
- Common product families suggest a stock group. Unknown or ambiguous products still ask.
- A blank capitalization threshold is no longer listed as an open policy question. Each asset purchase still needs its own review.

## Payments that name an invoice

- A receipt or payment with one printed document label, such as *Related invoice* or *Against document*, is linked to that document. Two different labels ask.
- One that names an invoice but is not linked is held with a question. It is never offered as an on-account entry. A person can still leave it unlinked by correcting the field.
- A discount of zero is accepted when the printed amounts need no discount.

## New companies

If a complete Tally read shows only built-in masters (Cash, Profit & Loss A/c, Main Location, Primary), there is nothing to match or duplicate. The proposal then also ticks petty cash, returns, courier and fixed asset accounts, the only warehouse named in the documents, and stock items with their suggested group. Evidence of at least 85/100 is still required, and any conflict, similar name, second warehouse, possible item match or weak evidence stays a question. Creating a fixed asset account does not decide how a purchase is recorded.

One reviewed approval creates the selection. After that the company is no longer new, so later masters return to the normal questions. An existing company never gets this wider proposal.

The policy section is now first and open until it is confirmed, and confirming it refreshes the proposal.

## Entries that wait for an earlier posting

- A sale whose batch comes from a prepared purchase waits as *Awaiting purchase posting*. Tally has no such batch until the purchase posts. Posting still requires a verified batch.
- A physical return waits for its original invoice to be posted and verified. It then rechecks automatically.
- Linked invoices take their warehouse from the receipt or delivery note. An empty invoice line is not reported as unassigned.
- A refund waits for its credit note, then settles the credit balance on the original invoice.
- A sale without a delivery note uses the warehouse printed on the invoice. Dated Tally stock must prove every item, warehouse and batch before posting, and read-back checks them again.
