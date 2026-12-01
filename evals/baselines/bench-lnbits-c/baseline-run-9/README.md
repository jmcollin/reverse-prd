# Reverse PRD: LNbits wallets, invoices, payments, fees, extensions

Scope: Python backend under `lnbits/` (core services, CRUD, views, models, WASM extension runtime). Read-only review, no code run, no tests read. Line references are to the files as they stand in this checkout. Money is tracked in msat in the `apipayments` ledger; balances are derived from it, not stored.

## 1. Product summary

LNbits is a multi-user Lightning wallet and accounts server. A user (account) owns one or more wallets. Each wallet has an admin key (send, create, manage) and an invoice key (receive, read). Wallets can create invoices, pay BOLT11 invoices and BOLT12 offers, receive payments from fiat providers (Stripe, PayPal, Square, Revolut), share lightning wallets with other accounts, and run extensions (Python and WASM) that may be granted narrow permissions, including background payments.

## 2. Business rules (as coded)

Amounts and ledger
- Ledger rows are in `apipayments`. Outgoing amounts are negative, incoming positive. Balance = sum of `amount - abs(fee)` over rows with status `success` or `pending`, and for outgoing also `failed` is excluded. (`lnbits/core/crud/wallets.py:173-180`, `lnbits/core/crud/payments.py:156-162`, `lnbits/core/models/payments.py:157-182`.)
- `checking_id` is the ledger key. Internal transfers use `internal_<hash>`, fiat uses `fiat_<provider>_<id>`, service fee rows use `service_fee_<hash>`. (`lnbits/core/models/payments.py:188-192`, `lnbits/core/services/payments.py:1230`.)
- Creating a row with an existing `checking_id` is refused in code (`lnbits/core/crud/payments.py:261-263`).

Fees and limits
- External outgoing: fee reserve = max(`lnbits_reserve_fee_min` 2000 msat, `lnbits_reserve_fee_percent` 1% of amount) plus service fee. The wallet must cover amount + reserve. The reserve is passed to the backend as the max routing fee. (`lnbits/settings.py:385-399`, `lnbits/core/services/payments.py:941-951`, `:971-988`.)
- Internal transfer: no routing reserve; service fee is charged unless `lnbits_service_fee_ignore_internal` (default true) applies. (`lnbits/core/services/payments.py:531-544`, `lnbits/settings.py:388`.)
- Service fee = percent of amount, capped at `lnbits_service_fee_max`, credited to `lnbits_service_fee_wallet` only if that wallet is set. Defaults are 0, so no fee is charged out of the box. (`lnbits/settings.py:387-390`.)
- Max outgoing 10M sat and max incoming 10M sat per invoice by default. (`lnbits/settings.py:492-493`.)
- Optional limits, all off (0) by default: max wallet balance, daily outgoing cap, minimum seconds between transactions. (`lnbits/settings.py:484-486`.)
- Fiat invoices: min/max per provider, fee wallet and faucet wallet checks, 24 h default expiry. (`lnbits/core/services/payments.py:202`, `:205`, `:1253-1294`.)
- Max-balance check on invoice creation: `lnbits/core/services/payments.py:374-381`.

Account and access rules
- New self-signup is off by default (`lnbits/settings.py:57`).
- Lightning Address for wallets is off unless enabled (`lnbits/settings.py:62`, `lnbits/core/views/wallet_api.py:207-214`).
- Invoice keys can create invoices and read payments. Admin keys can pay (`out: true`), manage labels, extra, and shares. Super user only: force resend, manual status change, reset keys. (`lnbits/core/views/payment_api.py:287-332`, `:436`, `:466`, `lnbits/core/views/wallet_api.py:110-136`.)
- Background (no-user-present) payments by extensions require an installed permission and a per-wallet grant, and are denied for shared wallets. (`lnbits/core/views/extension_api.py:412-425`, `lnbits/core/wasm_ext/api/background_payments.py:53-67`.)

## 3. Main flows

A. Create invoice (receive)
Invoice key -> `POST /api/v1/payments` (`lnbits/core/views/payment_api.py:287-335`) -> `create_payment_request` (`lnbits/core/services/payments.py:151-169`) -> `create_wallet_invoice` (`:251-319`) -> `create_invoice` (`:322-441`): checks wallet can receive, amount limits and max balance, asks funding source for an invoice (fake wallet when `internal`), writes a pending row keyed by backend `checking_id`.

B. Pay BOLT11 (send)
Admin key with `out: true` -> `pay_invoice` (`lnbits/core/services/payments.py:66-102`) -> `_pay_from_wallet` (`:1423-1469`) -> `_check_wallet_for_payment` (`:1161-1177`: extension access, time limit, daily cap) -> `_pay_invoice` under a per-wallet asyncio lock (`:824-853`) -> internal path (`:856-927`, same-node invoice: sender row and receiver row flip to success) or external path (`:930-1005`: pending row first, backend pay in background task, wait up to the configured timeout, then return pending) -> `_handle_external_payment_response` (`:1494-1548`).

C. Pay BOLT12 offer
`pay_offer` (`:105-148`) with amount in sat, idempotent per `external_id` within a wallet (`:1585-1620`).

D. Status resolution
Pending outgoing and incoming rows are polled by `check_pending_payments` every run (`:475-519`, 15-day window) and on demand (`payment_api.py:407-433`). Incoming payments also arrive through the funding source's paid-invoice stream (`:1344-1381`). Success triggers ledger update, service fee credit (`:1071-1099`, `:1210-1250`), notifications and webhooks.

E. Fiat top-up
Fiat invoice (`:172-248`) creates an internal pending invoice and a provider invoice. Provider webhooks (`lnbits/core/views/callback_api.py:37-105`) verify signatures, then `check_fiat_status` re-queries the provider before marking success (`lnbits/core/services/fiat_providers.py:40-66`).

F. Admin balance change
`PUT /users/api/v1/balance` (`lnbits/core/views/user_api.py:398` onward) calls `update_wallet_balance` (`lnbits/core/services/payments.py:567-632`): credit creates an internal invoice row; debit creates an internal outgoing row.

G. Wallet lifecycle
Owner soft-deletes (`lnbits/core/views/wallet_api.py:227-238` -> `crud/wallets.py:104-121`). A second delete by admin hard-deletes the wallet row (`lnbits/core/views/user_api.py:376-395` -> `crud/wallets.py:124-130`). Owner or admin can invite others to share a lightning wallet (`lnbits/core/services/wallets.py:39-115`).

## 4. Ranked risks

Ranked by likely money loss, wrong ledger, then unauthorized access. "Verify" marks points inferred from code I did not run.

1. Daily-withdraw and time-between-payments limits are checked outside the wallet lock, so concurrent payments can each pass the check before either writes.
   Evidence: `lnbits/core/services/payments.py:1438` (limit check inside the first DB block), `:1461-1467` (lock and write happen later), `:830-834` (lock), `:662-699` (cap sums completed + pending outgoing), `:642-659`.
   Effect: a user can exceed the daily cap or send faster than the interval. Only when limits are configured (default off).

2. Wallet locking is in-process only. The balance check reads (`:893-894`, `:944-951`) and the write are not one atomic step across processes.
   Evidence: `lnbits/core/services/payments.py:62-63`, `:830-834`. Verify: deployment worker count (not found in `lnbits.sh`, `Dockerfile`, `__main__.py`; not checked further).
   Effect: with several worker processes, two payments can both pass the balance check and overdraw a wallet.

3. A user can soft-delete a funded wallet with no balance check. A later hard delete removes the wallet row, and the ledger rows are no longer reachable from the wallet listing or balance query.
   Evidence: `lnbits/core/views/wallet_api.py:227-238` (no balance check), `lnbits/core/crud/wallets.py:104-121`, `:124-130` (`DELETE FROM wallets`), `lnbits/core/views/user_api.py:392-394`, `lnbits/core/crud/wallets.py:173-180` (balance is read from the wallet row).
   Effect: funds become unreachable for the owner until an admin undeletes; the hard delete makes them disappear from accounting. Verify: whether `apipayments` has a cascade or FK that prevents orphaning.

4. Paid-at-expiry incoming invoices can be marked failed. The expiry check runs before the backend status check. The stream path can flip FAILED to SUCCESS later, but only if the stream fires again.
   Evidence: `lnbits/core/services/payments.py:457-462` (expiry first), `:464-466`, `:1562-1581` (`current.success` guard lets FAILED be overwritten by a later success, `:1566`).
   Effect: money received by the node is not credited to the user. Recovery depends on the stream.

5. Outgoing payments still pending after 15 days are never rechecked. They stay reserved in the balance indefinitely.
   Evidence: `lnbits/core/services/payments.py:482` (15-day window), `:493-499` (filter), `lnbits/core/crud/payments.py:156-162` (pending outgoing counted in "complete"), `lnbits/core/crud/wallets.py:173-180`.
   Effect: user's funds are stuck in the ledger. Staff have no automatic path to resolve them except the super-user status change below.

6. Super-user manual status change: `success` can be set without a preimage, and the balance check reads the wallet without the lock.
   Evidence: `lnbits/core/views/payment_api.py:466-478` (super user only), `lnbits/core/services/payments.py:1028-1029` (unlocked read), `:1041-1047` (preimage check skipped when not supplied), `:1051-1057` (balance check), `:1085` (fee recomputed).
   Effect: a privileged mistake or a compromised super user can mark value as sent or received without proof. Audit trail not verified.

7. Admin balance credit/debit has no lock and uses a stale balance.
   Evidence: `lnbits/core/services/payments.py:581-583` (debit check on the in-memory balance), `:616-620` (credit max check on the in-memory balance), `:621-631` (no lock around the write).
   Effect: concurrent admin operations, or an admin action racing a payment, can overdraw or exceed a cap.

8. Stripe subscription `invoice.paid` webhook has no dedupe on the Stripe invoice id. Each redelivery creates a new fiat invoice. The subscription guard in `create_payment_request` is bypassed because the handler calls `create_fiat_invoice` directly.
   Evidence: `lnbits/core/views/callback_api.py:166-208` (no lookup before `create_fiat_invoice` at `:197`), `lnbits/core/services/payments.py:160-162` (guard), `:172-176` (fiat invoices). Verify: whether duplicate rows can be credited, since `fiat_checking_id` is the new provider invoice and not the Stripe invoice.
   Effect: duplicate ledger rows and possible double credit on webhook retries.

9. Payment identity is looked up by `payment_hash` across all wallets, and invoice creation accepts a caller-chosen `payment_hash`.
   Evidence: `lnbits/core/crud/payments.py:568-582` (`check_internal`, no wallet scope), `:585-601`, `lnbits/core/models/payments.py:325-330` (user-provided `payment_hash`), `lnbits/core/services/payments.py:383-398` (hold invoice with that hash), `:867-894` (match, then bolt11 check at `:884-888`).
   Effect: a second invoice with the same hash can make an internal payment fail or go to the wrong row (DoS or confusion). The bolt11 comparison stops the wrong credit.

10. Invoice creation accepts a caller-controlled `internal` flag, which routes the invoice to the fake funding source.
    Evidence: `lnbits/core/models/payments.py:319`, `lnbits/core/services/payments.py:296`, `:362` (fake wallet when internal).
    Effect: invoice-key holders can create invoices that the real backend will never settle. Mostly integrity and support cost.

11. Internal transfer writes several rows in sequence: sender row (SUCCESS), receiver row flip, service fee credit. Atomicity is not shown in this review.
    Evidence: `lnbits/core/services/payments.py:902-925`, `lnbits/db.py:207-295` (commits per operation), `:331` (`connect`). Verify: whether one transaction wraps the three writes.
    Effect: a failure between writes can leave a debited sender with an unpaid receiver.

12. LNURL-withdraw failure is recorded only in memory. The invoice stays pending in the database while the caller gets FAILED.
    Evidence: `lnbits/core/services/payments.py:303-318` (comment at `:316-317`).
    Effect: an unpayable-looking invoice can still be paid later, and the caller's view disagrees with the ledger.

13. Default auth token lifetime is 365 days.
    Evidence: `lnbits/settings.py:971`.
    Effect: a leaked token keeps working for a year. Login throttling exists (`lnbits/core/views/auth_api.py:104-117`).

14. Default fake-wallet signing secret is a known constant. It signs fake-wallet invoices, including internal top-ups.
    Evidence: `lnbits/settings.py:554`, `lnbits/core/services/payments.py:598-599`.
    Effect: forged invoices are possible if the fake wallet is used outside development. Verify that production config overrides it.

15. Latent unscoped delete: `delete_wallet_payment` deletes by `checking_id` only, ignoring the `wallet` parameter it binds.
    Evidence: `lnbits/core/crud/payments.py:556-565`. No callers found in `lnbits/core`.
    Effect: none today; a future caller could delete another wallet's row.

16. Force resend (super user) re-pays a pending outgoing payment without debiting the balance again.
    Evidence: `lnbits/core/services/payments.py:943`, `:959-962`, `lnbits/core/views/payment_api.py:436-463`.
    Effect: intended, but a duplicate attempt can exist at the node level while the ledger shows one debit.

17. Time-between-payments check counts incoming payments too, so receiving money blocks sending for the interval.
    Evidence: `lnbits/core/services/payments.py:648-653` (no direction filter).
    Effect: probably unintended business rule; confirm.

18. Tag is caller-controlled on invoices and used on ledger rows.
    Evidence: `lnbits/core/crud/payments.py:278`, `lnbits/core/services/payments.py:608`, `:626`.
    Effect: no decision in this review trusts `tag`; any future check on it would be spoofable. Verify.

## 5. Controls that hold (checked)

- Webhook signatures: Stripe with a 300 s tolerance and constant-time compare (`lnbits/core/services/fiat_providers.py:69-109`), Square HMAC (`:169-196`), Revolut timestamp and signature (`:199-227`), PayPal verify API (`:112-166`), dispatch in `lnbits/core/views/callback_api.py:37-105`.
- Stripe handlers trust only the `payment_hash` in the event and re-query the provider (`lnbits/core/views/callback_api.py:123-163`, `lnbits/core/services/fiat_providers.py:40-66`).
- Hold invoice settlement verifies the preimage (`lnbits/core/services/payments.py:1297-1299`).
- External payments are not paid twice for the same hash: existing row is returned and verified (`:953-957`, `:1133-1158`).
- Service fee credit is idempotent by `service_fee_<hash>` (`:1226-1232`).
- LNURL-pay amount bounds enforced (`lnbits/core/services/lnurl.py:298-300`). Private-IP callbacks off by default (`lnbits/settings.py:480`).
- Ownership checks on wallet delete and key reset (`lnbits/core/views/wallet_api.py:159-163`, `:229-233`). Admin-only routes gated by `check_admin` at router level (`lnbits/core/views/user_api.py:61`).
- Background extension payments need an installed permission, a user grant per wallet, and deny shared wallets (`lnbits/core/views/extension_api.py:412-425`, `lnbits/core/wasm_ext/api/background_payments.py:53-67`).
- Shared-wallet invitations are created by the owner through admin key; the mirror wallet is checked before permissions change (`lnbits/core/services/wallets.py:90-115`).

## 6. Gaps and limits of this review

- No code was executed; no tests were read; no concurrency test was attempted.
- Not checked: `lnbits.sh`, `Dockerfile`, worker count; `lnbits/db.py` transaction scope beyond the commit lines; the paid-invoice stream (`lnbits/core/services/payments.py:1344-1381`); the audit log for manual status changes; the wallet share permission model in detail; WASM permission enforcement beyond the listed checks.
- Default settings disable most limits (`lnbits/settings.py:484-486`) and service fee (`:387`). Results above assume defaults unless a deployment says otherwise.
