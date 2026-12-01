# Reverse PRD: LNbits (money and access risk focus)

Scope: the Python server under `lnbits/` in this repo: wallets, invoices, payments, fees, fiat providers, webhooks, extensions. Read-only review from code. Nothing was run and no tests were executed. Line references are repo-relative.

## 1. What the product does

LNbits is a multi-tenant Lightning wallet and accounts server. A user (account) owns wallets. Each wallet has an admin key (send and manage) and an invoice key (receive and read). Money moves in three ways:

- Lightning in and out, through a configurable funding source (`lnbits/wallets/*`).
- Internal transfers between wallets on the same server, settled without a Lightning hop.
- Fiat top-ups and subscriptions through Stripe, PayPal, Square and Revolut (`lnbits/fiat/*`, `lnbits/core/views/callback_api.py`).

Extensions (Python and WASM) run on top of the core and can read wallets and create payments, gated by per-user permissions (`lnbits/core/views/extension_api.py`, `lnbits/core/wasm_ext/api/permissions.py`).

## 2. Business rules

### 2.1 Ledger and balance

- A wallet balance is not stored. It is a SQL view over `apipayments`. Incoming counts when `success`. Outgoing counts when `success` or `pending`, as `amount - abs(fee)`. Deleted wallets and onchain wallets are excluded. Evidence: `lnbits/core/migrations.py:63-77` (first view), `lnbits/core/migrations.py:941-970` (current view, m053), `lnbits/core/migrations.py:450-480` (deleted-wallet exclusion, m018/m019).
- Amounts are stored in msat. Outgoing amounts are negative.
- Pending outgoing payments reserve funds immediately. Balance checks use the reserved amount plus fee reserve (`lnbits/core/services/payments.py:941-951`).

### 2.2 Incoming invoices

- Amount must be positive; amountless invoices are refused (`lnbits/core/services/payments.py:340-342`).
- Per-invoice cap `lnbits_max_incoming_payment_amount_sats` (`lnbits/core/services/payments.py:368-373`).
- Recipient wallet balance cap `lnbits_wallet_limit_max_balance` (`lnbits/core/services/payments.py:374-381`).
- Fiat wallets only accept cash or fiat-provider payments unless internal (`lnbits/core/services/payments.py:354-357`).
- Webhook URL is checked with `check_callback_url` at creation (`lnbits/core/services/payments.py:259-260`) and again at dispatch (`lnbits/core/services/notifications.py:273-277`).
- Internal invoices use the fake wallet; others use the configured funding source (`lnbits/core/services/payments.py:362`).

### 2.3 Outgoing payments

- Invoice must decode, have an amount, and be under `lnbits_max_outgoing_payment_amount_sats` (`lnbits/core/services/payments.py:1180-1207`).
- Paying an invoice that belongs to another LNbits wallet is an internal payment: no Lightning hop, fee is the internal fee (0 by default), and the receiver is credited immediately (`lnbits/core/services/payments.py:856-927`).
- External payments reserve `amount + fee_reserve_total` before paying. The fee reserve is the value passed to the funding source as the fee limit (`lnbits/core/services/payments.py:941-988`, `lnbits/core/services/payments.py:971`). Reserve formula: max(2 sat, 1 percent) by default (`lnbits/settings.py:385-399`).
- Failed payments are marked failed, and the reserve is released because pending is no longer counted. Ambiguous responses stay pending (`lnbits/core/services/payments.py:1494-1548`).
- Pending payments are re-checked periodically over a 15-day window, up to 1000 per run (`lnbits/core/services/payments.py:475-519`).
- Force-resend is restricted to super users and to pending outgoing BOLT11 payments (`lnbits/core/views/payment_api.py:436-463`).

### 2.4 Fees

- Service fee: percentage of the amount, optional cap, optional ignore for internal payments, credited to a service wallet on success (`lnbits/core/services/payments.py:531-544`, `lnbits/core/services/payments.py:1210-1250`). Default percent is 0 (`lnbits/settings.py:387`).
- Fiat service fee and faucet: computed from provider limits (`lnbits/core/services/payments.py:547-564`, `lnbits/core/services/fiat_providers.py:269-345`).
- Lightning address creation can be charged to the wallet by paying an internal invoice to the fee wallet (`lnbits/core/services/lightning_address.py:190-228`).

### 2.5 Limits

- Minimum time between outgoing payments (`lnbits/core/services/payments.py:642-659`), default 0 (`lnbits/settings.py:486`).
- Daily outgoing cap per wallet (`lnbits/core/services/payments.py:662-699`), default 0 (no cap) (`lnbits/settings.py:485`).
- Fiat provider min, max and faucet balance (`lnbits/core/services/payments.py:1253-1294`).

### 2.6 Fiat

- A fiat invoice is an internal invoice plus a provider invoice. The provider reference is stored in `extra` and the checking id becomes `fiat_<provider>_<ref>` (`lnbits/core/services/payments.py:172-248`).
- Fiat status is confirmed by polling the provider (`lnbits/core/services/fiat_providers.py`, `check_fiat_status`) and by webhooks (`lnbits/core/views/callback_api.py:37-105`).

### 2.7 Access

- Keys: invoice key reads and creates invoices; admin key sends and manages. Super user and admin checks are dependencies on the routes (`lnbits/core/views/payment_api.py`, `lnbits/core/views/admin_api.py`).
- Public payment lookup by hash returns status for everyone, and the preimage and details only to the wallet owner (`lnbits/core/views/payment_api.py:497-538`).
- Wallet reset and delete check that the wallet belongs to the caller (`lnbits/core/views/wallet_api.py:156-170`, `lnbits/core/views/wallet_api.py:227-238`).
- Extension install, upgrade, removal and permission grants are admin only (`lnbits/core/views/extension_api.py:101`, `:246`, `:532`, `:683`, `:750`).

## 3. Main flows

1. Create invoice: `POST /api/v1/payments` with `out: false` (`lnbits/core/views/payment_api.py:287-335`) to `create_payment_request` (`lnbits/core/services/payments.py:151-169`) to `create_wallet_invoice` (`:251-319`) to `create_invoice` (`:322-441`) to funding source, then ledger row (`lnbits/core/crud/payments.py:246-288`).
2. Pay invoice: `POST /api/v1/payments` with `out: true` and admin key (`payment_api.py:287-326`) to `pay_invoice` (`services/payments.py:66-102`) to `_pay_from_wallet` (`:1423-1469`) to `_pay_invoice` under per-wallet lock (`:824-853`) to internal (`:856-927`) or external (`:930-1005`).
3. Settle external payment: funding source response to `_handle_external_payment_response` (`:1494-1548`) to `update_payment_success_status` (`:1071-1099`), which sets fee, preimage and credits the service fee.
4. Incoming settle: paid-invoice stream or polling to `update_invoice_from_paid_invoices_stream` (`:1344-1365`) to `_update_incoming_payment_status` (`:1551-1582`) to invoice queue to webhook and notifications.
5. Fiat webhook: `POST /api/v1/callback/{provider}` (`lnbits/core/views/callback_api.py:37-105`) to signature check to event handler to `check_fiat_status` or, for subscriptions, a new `create_fiat_invoice` per event (`callback_api.py:166-208`, `:257-295`).
6. Extension install: admin route (`extension_api.py:101`) to `install_extension` (`lnbits/core/services/extensions.py:194-256`).

## 4. Ranked risks

Ranked by money impact, then by how easily it can happen.

### R1. Double pay or double credit when the process runs more than one worker (high)

Concurrency controls are process-local `asyncio.Lock` objects. The per-wallet payment lock is `wallets_payments_lock` (`lnbits/core/services/payments.py:62-63`, `:830-834`). The DB connection lock is an instance attribute of `Database` (`lnbits/db.py:327-350`). Neither works across processes or replicas. The database has no unique constraint on `checking_id` in the code path: the uniqueness check is a read followed by an insert (`lnbits/core/crud/payments.py:259-263`).

Internal payment path: `check_internal` returns pending invoices only (`lnbits/core/crud/payments.py:568-582`). Two payers from different wallets can both see the invoice as pending. Each payer gets a debit row; the receiver is credited once because the incoming row is updated, not guarded (`lnbits/core/services/payments.py:899-913`). Result: two payers debited, one credited.

Fix: a DB-level unique constraint on the internal and external checking ids, a conditional update (`WHERE status = pending`) that is checked by row count before crediting, and a DB transaction around check and insert.

### R2. Stripe and PayPal subscription webhooks credit on every delivery (high)

`_handle_stripe_subscription_invoice_paid` calls `create_fiat_invoice` on every `invoice.paid` event with a new internal invoice and no `payment_hash` (`lnbits/core/views/callback_api.py:166-208`). PayPal does the same for `PAYMENT.SALE.COMPLETED` (`callback_api.py:257-295`). The event id is read only for logging (`callback_api.py:109`, `:124`, `:144`). The subscription invoice id is stored in `extra` but never looked up before creating. Stripe and PayPal retry deliveries that get no 2xx, so a retried or duplicated event credits the wallet again. The Revolut and Square paths do look up existing payments before creating (`callback_api.py:426`, `:540`, `:570`, `:620`), so the gap is specific to Stripe and PayPal subscriptions.

Fix: look up by provider invoice id or event id before `create_fiat_invoice`, and store a unique key on the payment.

### R3. Unauthenticated endpoint moves funds from an LNURL-withdraw source (high, depends on card secret)

`POST /api/v1/payments/{payment_request}/pay-with-nfc` has no auth dependency (`lnbits/core/views/payment_api.py:601-618`). It calls `perform_withdraw(lud17, payment_request)` (`lnbits/core/services/lnurl.py:155-176`), which fetches the LNURL-withdraw and sends the caller-supplied invoice to its callback. The callback URL is checked (`lnurl.py:168`), so this is not an SSRF, but anyone holding a lud17 string can trigger a withdraw to any invoice without an LNbits account. The route is not rate limited in the code read.

Fix: require auth, or confirm the endpoint is intentionally public and add rate limits and an audit record.

### R4. Wallet soft-delete ignores balance, so funds leave the accounting (high)

`api_delete_wallet` checks ownership only (`lnbits/core/views/wallet_api.py:227-238`). `delete_wallet` sets `deleted = true` (`lnbits/core/crud/wallets.py:104-121`). The balance view then excludes deleted wallets (`lnbits/core/migrations.py:450-480`). A wallet with sats can be deleted and its balance disappears from totals and from the owner's view. No restore route was found in the wallet router (`lnbits/core/views/wallet_api.py` route list). Deleted wallet keys may still be valid for the ledger.

Fix: refuse deletion when balance is not zero, or sweep the balance first; add restore.

### R5. Payment timeout cancels an in-flight Lightning payment (medium)

`_pay_external_invoice` runs the funding-source payment as a task and awaits it with `asyncio.wait_for` (`lnbits/core/services/payments.py:987-1001`). On timeout, `wait_for` cancels the awaited task (Python asyncio semantics). The HTTP or gRPC call to the node may be cancelled after the node has already accepted the payment. The function returns the payment as pending, so the state is ambiguous until `check_pending_payments` or a manual check resolves it (`lnbits/core/services/payments.py:454-472`, `:475-519`). The reserve stays locked in the meantime.

Fix: shield the task from cancellation (`asyncio.shield`) and let it finish in the background, or do not cancel the pay call on timeout.

### R6. Process-wide DB lock held across an external payment wait (medium, availability)

`Database.connect()` takes a single `asyncio.Lock` per database object for the whole life of the connection (`lnbits/db.py:327-350`). `_pay_from_wallet` holds one connection for all of `_pay_invoice`, including the external payment wait (`lnbits/core/services/payments.py:1461-1467`, with the wait at `:994-1001`). Every other database operation in the process can wait behind a Lightning payment that is still in flight. This is an availability risk, and it also makes the transaction boundary hard to reason about. Verify before acting: the lock may be intended as a connection pool substitute for SQLite only.

### R7. Daily withdrawal cap can be bypassed (medium)

`check_wallet_daily_withdraw_limit` sums payments with `complete=True` and uses `pay.amount` (`lnbits/core/services/payments.py:662-699`, `:683-686`). Pending outgoing payments are not counted, so several payments started while earlier ones are still pending can exceed the cap. Fees are not counted either. Confirm what `complete=True` filters on in `lnbits/core/crud/payments.py`.

Fix: count pending outgoing and include fees.

### R8. Admin status change and balance adjustments are not serialized (medium)

`change_payment_status` reads the wallet and payment, checks `balance_after` against a balance read before the lock, then writes (`lnbits/core/services/payments.py:1019-1068`). It accepts a `fee_msat` from the request (`lnbits/core/views/payment_api.py:466-478`, super user only). `update_wallet_balance` for negative amounts checks `wallet.balance` from memory (`lnbits/core/services/payments.py:580-583`) and has no lock. Concurrent admin operations can overdraw. Risk is low in normal use because the caller is a super user.

### R9. Extension install has no integrity check (medium, admin gated)

Install downloads an archive and validates config and permissions, but no hash or signature check was found in `lnbits/core/services/extensions.py` (grep for sha, checksum, digest, signature, verify returned nothing). Installed extensions run code with access to wallets when granted permission (`install_extension` at `lnbits/core/services/extensions.py:194-256`, download at `:218-219`, `:837-847`). Admin gated (`lnbits/core/views/extension_api.py:101`).

Fix: pin a hash from the release metadata and verify before extraction.

### R10. Lightning address fee charged before the address is saved (low-medium)

`set_wallet_lightning_address` charges the fee (`lnbits/core/services/lightning_address.py:56-57`), then saves (`:59-60`). If the save fails, or the request is retried after the charge, the user pays again or pays without getting the address. The charge is an internal payment to the fee wallet (`:203-226`). The route is `lnbits/core/views/wallet_api.py:216-221`.

### R11. Fiat service fee credit has no duplicate guard, and faucet debit has no balance check (low-medium)

`_credit_fiat_service_fee_wallet` creates `service_fee_<hash>` without the existence check the core fee path has (`lnbits/core/services/fiat_providers.py:269-303`; compare `lnbits/core/services/payments.py:1227-1232`). A second call raises from `create_payment` after the payment was already marked successful. The faucet debit is written without a balance check (`lnbits/core/services/fiat_providers.py:306-345`). The pre-check at `lnbits/core/services/payments.py:1284-1294` is not reserved, so concurrent invoices can overdraw the faucet wallet.

### R12. Rounding and truncation in amounts (low)

Sat amounts from fiat or float input are truncated with `int(amount)` (`lnbits/core/services/payments.py:718`). Service fee is computed as `int(amount_msat / 100 * percent)` (`:538`, `:560`), which truncates per payment. Small amounts can round to zero fee. Rate fields use float division (`:715-716`, `:728-729`). Not a loss on its own, but reconciliation will be off by fractions of a sat.

### R13. Time-between-transactions limit counts incoming payments (low)

`check_time_limit_between_transactions` queries all recent payments on the wallet without an outgoing filter (`lnbits/core/services/payments.py:648-659`). A recent deposit blocks the next payment. Likely unintended.

### R14. Outgoing webhook URL not validated at payment creation (low, defence in depth)

`pay_invoice` and the pay route accept `webhook` without `check_callback_url` (`lnbits/core/views/payment_api.py:317-325`, `lnbits/core/services/payments.py:83-102`). The check happens at dispatch (`lnbits/core/services/notifications.py:273-277`), so the server does not POST to a bad URL, but the stored value is unchecked.

## 5. Controls that hold up

- Stripe, Square and Revolut webhook signatures are verified with constant-time compares and a timestamp window (Stripe) (`lnbits/core/services/fiat_providers.py:69-110`, `:169-196`, `:199-242`). PayPal uses the provider's verify API (`fiat_providers.py:114-148`).
- Preimage is verified before a manual success or hold-invoice settle (`lnbits/core/services/payments.py:1041-1047`, `:1297-1299`).
- Preimage is returned only to the wallet owner, and only after success (`lnbits/core/views/payment_api.py:497-538`).
- Service fee credit is idempotent on the core path (`lnbits/core/services/payments.py:1227-1232`).
- Incoming settle checks the current row before queuing (`lnbits/core/services/payments.py:1562-1581`).
- Force-resend and manual status change are super user only (`lnbits/core/views/payment_api.py:436`, `:466`).
- Wallet reset and delete check ownership (`lnbits/core/views/wallet_api.py:156-170`, `:227-238`).
- Fee reserve used for the balance check is the same value passed as the fee limit to the funding source (`lnbits/core/services/payments.py:941-988`; warning comment at `lnbits/settings.py:392-393`).
- Pay and invoice routes check keys: invoice key cannot pay, admin key needed (`lnbits/core/views/payment_api.py:292-332`).

## 6. Open questions

1. Is the server ever run with more than one worker or replica? R1 is much worse if yes.
2. Is the pay-with-nfc route intentionally public?
3. Does `complete=True` in the daily-limit query mean success only? (R7)
4. Is there a supported way to restore a deleted wallet? (R4)
5. Is the DB lock in `lnbits/db.py:327-350` meant to be global, or is it a SQLite-only workaround? (R6)
6. Does Stripe or PayPal de-duplicate subscription invoices on the provider side? That would reduce R2, but nothing in this code checks it.

## 7. Method and limits

- Read: the core services, views, crud, migrations, settings, db, fiat providers and extension service. Route dependencies were read from decorators.
- Not read: `.env` and key files (not opened), the wallet backends in depth, the WASM runtime, the frontend, tests.
- Not run: no tests, no app start, no database inspection.
