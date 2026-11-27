# Reverse PRD: LNbits wallet and payments core

Scope: the Python server in this repository, focused on the core payment path (`lnbits/core/services/payments.py`), the API key and account auth (`lnbits/decorators.py`), the payment API (`lnbits/core/views/payment_api.py`), fiat webhooks (`lnbits/core/views/callback_api.py`, `lnbits/core/services/fiat_providers.py`) and extension installation (`lnbits/core/models/extensions.py`). Funding-source backends (`lnbits/wallets/`), on-chain, nodes, the WASM runtime and the frontend were not reviewed in depth. Every file:line below was read in this run. Line ranges are approximate to the sentence level.

## 1. Product summary

LNbits is a multi-user accounts server with Lightning wallets. A user account owns one or more wallets. Each wallet has an admin key (send and receive) and an invoice key (receive and read). Balances are not stored as a number that is edited. They are derived from the payments ledger (`lnbits/core/crud/payments.py:421-456`, the `balances` view and `SUM` queries near `lnbits/core/crud/payments.py:354` and `:469`). Money moves through three rails:

- Lightning out: BOLT11 or BOLT12 offer paid through the configured funding source.
- Lightning in: BOLT11 created through the funding source, settled by polling or by the paid-invoices stream.
- Internal: a payment to an invoice created on this same instance. It settles in the database at once.

Fiat (Stripe, PayPal, Square, Revolut) is a receive-only rail that creates an internal "fiat" invoice and marks it paid when the provider confirms it (`lnbits/core/services/payments.py:172-248`, `lnbits/core/services/fiat_providers.py:40-66`).

Extensions are installable packages that run in the same process and can register payment listeners (`lnbits/core/models/extensions.py`, `lnbits/core/services/extensions.py`).

## 2. Business rules

Amounts are stored in msat, and the API takes sats or a fiat unit.

| Rule | Default | Evidence |
|---|---|---|
| Outgoing invoice must have an amount, and be at most a configured max (sats) | 10,000,000 sat | `lnbits/core/services/payments.py:1180-1198`, `lnbits/settings.py:492` |
| Incoming invoice max | 10,000,000 sat | `lnbits/core/services/payments.py:368-373`, `lnbits/settings.py:493` |
| Amountless invoices refused both ways | n/a | `lnbits/core/services/payments.py:85-86`, `:341-342`, `:1188-1189` |
| Max wallet balance (0 = off) | 0 | `lnbits/core/services/payments.py:374-381`, `lnbits/settings.py:484` |
| Daily outgoing cap per wallet (0 = off, negative = no spending) | 0 | `lnbits/core/services/payments.py:662-699`, `lnbits/settings.py:485` |
| Minimum seconds between outgoing payments per wallet (0 = off) | 0 | `lnbits/core/services/payments.py:642-659`, `lnbits/settings.py:486` |
| Only incoming payments allowed (server switch) | off | `lnbits/core/services/payments.py:80-81`, `:124-125`, `lnbits/settings.py:487` |
| Fee reserve for external payments: max(min, percent of amount) | settings | `lnbits/settings.py:394-399` |
| Fee reserve for internal payments | 0 | `lnbits/settings.py:395-396` |
| Service fee: percent of amount, capped, optional wallet credit; internal payments excluded by default | percent 0 | `lnbits/core/services/payments.py:531-544`, `lnbits/settings.py:387-390` |
| Balance must cover amount + fee reserve before paying | n/a | `lnbits/core/services/payments.py:893-894`, `:943-951` |
| A payment is identified by its payment hash (external checking id = hash; offers get `temp_offer_` prefix) | n/a | `lnbits/core/services/payments.py:936-938`, `:757` |
| Same invoice paid twice from one wallet returns the existing record or raises "still pending" | n/a | `lnbits/core/services/payments.py:952-957`, `:1136-1140` |
| Force resend only for a pending outgoing BOLT11, with the same invoice | n/a | `lnbits/core/services/payments.py:1008-1016`, `lnbits/core/views/payment_api.py:436-463` |
| Incoming invoices fail after expiry | n/a | `lnbits/core/services/payments.py:459-462` |
| Fiat invoices: min/max sats, fee wallet, faucet wallet must cover amount | per provider | `lnbits/core/services/payments.py:1253-1294` |
| Hold invoices: created with a caller-supplied hash, settled or cancelled by admin key only | n/a | `lnbits/core/services/payments.py:383-398`, `:1297-1331`, `lnbits/core/views/payment_api.py:566-598` |

Authorization rules:

- Invoice key: read payments, create invoices. Create an outgoing payment only with an admin key (`lnbits/core/views/payment_api.py:287-332`).
- Admin key: pay, set labels, settle and cancel hold invoices, update extra (`lnbits/core/views/payment_api.py:338-404`, `:566-598`).
- Super user only: force resend, change payment status (`lnbits/core/views/payment_api.py:436`, `:466`). Super user requires credentials (`lnbits/decorators.py:448-459`).
- Admin users (not super user) must have credentials (`lnbits/decorators.py:430-445`) and cannot log in by user ID (`lnbits/core/views/auth_api.py:195-198`).
- Impersonation: admin only, cookie based, cannot target admins (`lnbits/core/views/auth_api.py:203-254`).

## 3. Main flows

### 3.1 Pay a BOLT11 invoice (outgoing, Lightning)

1. Validate the request and decode the invoice (`lnbits/core/services/payments.py:66-102`, `:1180-1207`). If the hash is already paid internally, refuse (`:88-89`).
2. `_pay_from_wallet` loads the wallet and runs `check_user_extension_access`, `check_time_limit_between_transactions` and `check_wallet_daily_withdraw_limit` in one DB connection (`lnbits/core/services/payments.py:1423-1459`, `:1161-1177`, `:635-699`).
3. In a second connection, `_pay_invoice` takes the per-wallet asyncio lock and re-reads the wallet (`lnbits/core/services/payments.py:824-853`).
4. Internal first: if the hash matches a pending local invoice, settle both sides in the DB (`:856-927`). Otherwise external (`:930-1005`).
5. External: check balance vs amount + reserve (`:943-951`), check for an existing record (`:953-957`), insert a PENDING row with negative amount and negative fee reserve (`:964-969`), then call the funding source in a background task and wait up to the configured timeout (`:986-1001`). On timeout the pending row is returned.
6. Response mapping: failed marks FAILED and raises; success records fee and credits the service fee wallet; pending stays pending (`lnbits/core/services/payments.py:1494-1548`, `:1071-1099`).
7. Pending payments are reconciled by polling (`lnbits/core/services/payments.py:444-519`), by `POST /check-status` (`lnbits/core/views/payment_api.py:407-433`) and by `GET /api/v1/payments/{hash}` (`:497-538`).

### 3.2 Create an invoice (incoming)

1. Check the wallet can receive, and that a fiat wallet is not used for Lightning (`lnbits/core/services/payments.py:344-357`).
2. Convert the amount to sats, using the rate at creation time (`:364-366`, `:702-737`).
3. Check max incoming and max balance (`:368-381`).
4. Ask the funding source (or the fake wallet for internal use) for an invoice, optionally a hold invoice (`:383-415`).
5. Persist a PENDING row with the wallet's source wallet id (`:418-439`).
6. Optional `lnurl_withdraw` is called after the row is saved (`lnbits/core/services/payments.py:303-317`).

### 3.3 Settle an incoming invoice

- Polling: `update_pending_payment` asks the funding source (`:454-472`). Expired incoming invoices become FAILED (`:459-462`).
- Stream: `update_invoice_from_paid_invoices_stream` and the listener queue (`:1344-`, `lnbits/tasks.py:83-87`).
- Both funnel into `_update_incoming_payment_status`, which re-reads under a DB connection and only then sets SUCCESS and enqueues the event (`lnbits/core/services/payments.py:1551-1582`).

### 3.4 Fiat invoice and webhook

1. `create_fiat_invoice` checks provider enabled, user allowed, limits and faucet balance, then creates an internal invoice and asks the provider for a checkout (`lnbits/core/services/payments.py:172-248`).
2. Provider webhook arrives at `POST /api/v1/callback/{provider}`. Signatures are checked for Stripe, PayPal, Square and Revolut (`lnbits/core/views/callback_api.py:37-105`).
3. Event handlers find the internal payment (by hash, order id, or subscription) and call `check_fiat_status`, which asks the provider and, on success, marks the payment SUCCESS, runs fee and faucet bookkeeping and enqueues the event (`lnbits/core/services/fiat_providers.py:40-66`, `:269-340`).
4. Subscription events create new internal payments (`lnbits/core/views/callback_api.py:166-208`, `:396-522`, `:525-657`).

### 3.5 Internal transfer between two wallets on this instance

Covered in 3.1 step 4. The sender's row is inserted directly as SUCCESS, the receiving invoice is then marked SUCCESS, and the receiver is notified through the internal queue (`lnbits/core/services/payments.py:897-925`). A service fee is credited on the spot (`:925`).

### 3.6 Admin balance changes and status overrides

- `update_wallet_balance` writes an internal "admin" credit or debit (`lnbits/core/services/payments.py:567-632`). It is not used through the HTTP API in the code I read; check callers before relying on that.
- `change_payment_status` (super user) can mark an outgoing lightning payment SUCCESS or FAILED, with an optional preimage and fee (`lnbits/core/services/payments.py:1019-1068`, `lnbits/core/views/payment_api.py:466-478`).

## 4. Ranked risks

Ranking reflects likely impact on money (loss, double payment, wrong amount) and on access, weighted by how easily it can be triggered. "Confirmed" means the code path is visible in the cited lines. "Needs check" means the trigger depends on deployment or on code I did not read.

### R1. Per-process locks do not protect balances in a multi-process or multi-replica deployment (high, needs check on deployment)

Evidence:
- `lnbits/core/services/payments.py:62-63` (`payment_lock`, `wallets_payments_lock`) and `:830-834`. These are `asyncio.Lock` objects, which only serialize within one Python process.
- `lnbits/db.py:327-350`: the DB "connect" lock is also an in-process `asyncio.Lock`. It guards the check-then-write blocks used for duplicate protection (`lnbits/core/services/payments.py:1226-1232`, `:1562-1566`).
- Balance check and the PENDING insert are only atomic because of these locks (`lnbits/core/services/payments.py:834-853`, `:893-894`, `:943-969`).

Impact: with two workers or replicas, two requests can each see the old balance and both spend it. The same race exists for duplicate checks on service-fee credits and for invoice settlement events (double webhook, double extension notification). I did not confirm how the server is deployed (worker count) because the relevant config was outside the files I read. The Dockerfile and the `lnbits.sh` launcher are the next place to look.

### R2. Daily and time-between-payments limits are checked outside the wallet lock (high, confirmed)

Evidence:
- `lnbits/core/services/payments.py:1436-1459` runs `_check_wallet_for_payment`, which calls `check_wallet_limits` (`:1161-1177`, `:635-699`), inside its own DB connection block. That block ends before `:1461-1467`, where `_pay_invoice` takes the wallet lock and inserts the PENDING row.
- `check_time_limit_between_transactions` (`:642-659`) and `check_wallet_daily_withdraw_limit` (`:662-699`) read the ledger, not a reservation.

Impact: two concurrent `POST /api/v1/payments` calls with out=true from the same admin key can both pass the daily cap and the spacing rule before either records a pending payment. The daily check does count pending outgoing rows (`lnbits/core/crud/payments.py:152-162`), but only those already written. Spending limits are therefore soft under concurrency.

### R3. Invoice key can run admin-only route after a cache hit, and deleted-wallet keys stay valid for the cache window (medium, confirmed)

Evidence:
- `lnbits/decorators.py:146-184` (`LightKeyChecker`). On a cache hit (`:161-166`) it returns the cached `BaseWalletTypeInfo` at once. It skips `_extract_key_type`, which is the only place that enforces `expected_key_type` (`:107-115`, called at `:178`). The cache key is shared between invoice and admin checkers (`:157`).
- The only route using the admin variant of this checker is `PUT /api/v1/payments/{payment_hash}/labels` (`lnbits/core/views/payment_api.py:338-346`, via `require_base_admin_key` at `lnbits/decorators.py:199-208`). Other admin routes use the non-cached `KeyChecker`.
- The cached path also skips the `deleted = false` filter used by the DB lookup (`lnbits/core/crud/wallets.py:330-331`, `:354-355`). Cache lifetime is `auth_authentication_cache_minutes`, default 10 (`lnbits/settings.py:981`).

Impact: an invoice key whose result was cached by an invoice route can relabel payments on the admin variant within the cache window. A deleted wallet's keys keep reading its payments for up to 10 minutes. Whether the pay flow also rejects deleted wallets depends on the default filter of `get_wallet`, which I did not read in full, so the spending exposure is unconfirmed. Read exposure is confirmed.

### R4. Fiat webhook processing can credit or debit twice on concurrent deliveries (medium-high, needs check on provider retry behavior)

Evidence:
- `lnbits/core/services/fiat_providers.py:40-66`. `check_fiat_status` decides on a payment object loaded by the caller, asks the provider, then calls `update_payment` with SUCCESS and runs `handle_fiat_payment_confirmation` with no compare-and-set. Two overlapping calls for the same payment both reach the success branch.
- Fee credit `_credit_fiat_service_fee_wallet` (`lnbits/core/services/fiat_providers.py:269-303`) writes `service_fee_{hash}` with no existence check, unlike the Lightning path (`lnbits/core/services/payments.py:1227-1232`). Faucet debit `_debit_fiat_service_faucet_wallet` (`:306-340`) has no check either. Both are wrapped in `try/except` that only logs (`lnbits/core/services/fiat_providers.py:26-37`), so a unique-key failure would be hidden.
- The subscription paths create a new internal payment for each event with no dedupe on the provider invoice or subscription id (`lnbits/core/views/callback_api.py:166-208` for Stripe, `:603-657` for Square), while Revolut and Square intent dedupe by order or payment id (`:426-432`, `:619-629`).
- The success path enqueues `internal_invoice_queue` (`lnbits/core/services/fiat_providers.py:64`), so extension listeners and webhooks can fire twice.

Impact: double faucet debit, double fee credit, or double invoice event for one fiat payment. Stripe and Square retry webhooks, so the window is real.

### R5. Super user and admin ledger writes bypass the normal invariants (medium, confirmed; trust-dependent)

Evidence:
- `change_payment_status` (`lnbits/core/services/payments.py:1019-1068`): the preimage check runs only when a preimage is supplied (`:1041-1047`). The fee is taken from `fee_msat` as given by the caller (`:1048-1050`), so 0 is accepted. The `balance_after < 0` check (`:1051-1057`) is the only guard. SUCCESS on an outgoing payment with no proof is accepted.
- `update_wallet_balance` (`lnbits/core/services/payments.py:567-632`): the credit path reads `wallet.balance` before any lock or transaction (`:616-620`), so the max-balance check can be passed by concurrent credits. The debit path has the same stale read (`:581-583`). Callers come from code paths I did not fully trace.
- `api_change_payment_status` (`lnbits/core/views/payment_api.py:466-478`) is super user only, which limits exposure, but there is no audit entry in this function. Audit logging exists in `lnbits/core/crud/audit.py`, which I did not verify is called here.

Impact: a super user account compromise, or a bad admin action, can create or clear balances without an on-chain or Lightning proof.

### R6. Force resend can pay the same invoice again if the backend does not refuse duplicates (medium, needs check on backend)

Evidence:
- `lnbits/core/views/payment_api.py:436-463` calls `pay_invoice(force_resend=True)`. `_pay_external_invoice` sets `spent_amount_msat = 0` (`lnbits/core/services/payments.py:943`), so the balance check no longer covers the amount, only the fee reserve (`:944-951`). It then reuses the pending row (`:959-962`) and calls the funding source again (`:986-988`).
- The protection against a second payment is delegated to the backend. Nothing in the server stops the node from sending the HTLC a second time if the first attempt is still in flight.

Impact: the first attempt is still reserved, so the user is not charged twice on the ledger. The real risk is a double payment on the node if the backend accepts a second send for the same hash.

### R7. Pending outgoing payments can be left unreconciled (medium, confirmed)

Evidence:
- `check_pending_payments` looks back only 15 days (`lnbits/core/services/payments.py:481-482`) and stops after 10 pages of 100 (`:491`). Anything older, or beyond 1,000 pending rows per run, is never checked by the task. Each pending outgoing row keeps its amount and reserve locked out of the spendable balance (`lnbits/core/services/payments.py:1486-1491`, `lnbits/core/crud/payments.py:339-354`).
- Outside the 15-day window, the only way to clear a pending row is a manual call to `check-status` or to `GET /{hash}` by the holder or a super user.

Impact: money stuck in pending for funds that were in fact paid or failed. It is a reconciliation gap rather than a loss, but it blocks balances.

### R8. Fee and rate arithmetic rounds in floats and is applied at two different points (medium-low, confirmed)

Evidence:
- `service_fee` and `service_fee_fiat` use float math: `int(amount_msat / 100 * service_fee_percent)` (`lnbits/core/services/payments.py:538`, `:560`).
- `fiat_rate` and `btc_rate` are derived from floats (`:712-716`, `:728-729`), and fiat amounts are rounded to 3 digits (`:714`, `:727`) while sats are truncated (`:718`).
- `change_payment_status` computes the balance effect using `service_fee(payment.amount, internal=False)` (`:1050`), while `update_payment_success_status` recomputes the stored fee at `:1083-1085`. For internal payments the values differ by design, but the admin override uses the external value.
- Fiat service fee uses `service_fee_fiat` at invoice creation (`:233-235`) and again on the callback path (`lnbits/core/views/callback_api.py:515`). The two calls can disagree if limits change between them.

Impact: one-msat or one-sat differences, and in rare cases a fee that does not match the balance the ledger reports.

### R9. Hold invoice cancel does not check current status (medium-low, needs check on funding source)

Evidence:
- `cancel_hold_invoice` (`lnbits/core/services/payments.py:1316-1331`) sends the cancel to the backend and then sets the local row to FAILED. It does not check whether the hold invoice was already settled. `settle_hold_invoice` (`:1297-1313`) releases the preimage and sets `hold_invoice_settled` on the row, but does not block a later cancel.
- Both endpoints take a `for_update=True` row lock (`lnbits/core/views/payment_api.py:566-598`), which is only a DB lock within one process (R1).

Impact: if the backend accepts a cancel after settle, or the local row is marked FAILED while funds were claimed, the ledger and the node disagree.

### R10. Extension archives are only hash-checked when a prior install recorded a hash (medium, confirmed)

Evidence:
- `lnbits/core/models/extensions.py:649-658`. The downloaded archive is compared with `installed_release.hash` only if that value is set. The value comes from the registry manifest (`lnbits/core/models/extensions.py:439`).
- Extension code runs in the same process with full access to the database and keys (`lnbits/core/services/extensions.py`, `lnbits/core/models/extensions.py:717-755`). No signature check was found in the files I read.

Impact: a manifest without a hash, or a compromised registry, installs unverified code that can read keys and move funds. This is a supply-chain risk for a super user who installs extensions.

### R11. Unauthenticated status lookup triggers backend calls for any hash (low-medium, confirmed)

Evidence:
- `GET /api/v1/payments/{payment_hash}` needs no key (`lnbits/core/views/payment_api.py:497-538`). For a pending row it calls `update_pending_payment` (`:521-522`), which calls the funding source (`lnbits/core/services/payments.py:454-472`).

Impact: anyone who can guess or observe a payment hash can make the server query the backend. Preimages are withheld for unauthenticated callers (`:524-535`), so the direct money impact is low. It is a DoS and cost amplifier.

### R12. Login and user-ID login are not visibly throttled (low-medium, needs check)

Evidence:
- A global limiter exists with a default of 200 requests per minute (`lnbits/app.py:502-512`, `lnbits/settings.py:473-474`). I did not find any per-route limiter decorator in the Python sources.
- Login by username and password (`lnbits/core/views/auth_api.py:148-165`) and login by user ID (`:185-200`) have no visible attempt counter.
- User-ID login is off by default (`lnbits/settings.py:973-977`). When it is on, a passwordless non-admin account can be used with only its user UUID (`lnbits/decorators.py:336-347`, `lnbits/core/views/auth_api.py:185-200`).

Impact: brute force against passwords if the global limit is not applied to these routes. If user-ID login is enabled, the UUID is the only credential.

### R13. Fiat faucet balance is checked but not reserved (low-medium, confirmed)

Evidence:
- `_check_fiat_invoice_limits` compares faucet balance with the requested amount (`lnbits/core/services/payments.py:1284-1294`). Nothing reserves that amount, and the debit happens only when the payment succeeds (`lnbits/core/services/fiat_providers.py:306-340`).

Impact: several pending fiat invoices can each pass the check and then exceed the faucet when paid.

### R14. Stored lnurl-withdraw result is not persisted as failure (low, confirmed)

Evidence:
- `create_wallet_invoice` marks the in-memory payment FAILED on lnurl-withdraw error but does not save it (`lnbits/core/services/payments.py:303-317`). The comment says the save is skipped on purpose to avoid a race with listeners.

Impact: the caller gets FAILED, the invoice is still live at the backend, and a later payment is recorded as SUCCESS. The mismatch is cosmetic for the ledger but confusing for users.

### R15. Callback and outbound URL rules are permissive by default (low, confirmed)

Evidence:
- The default callback rule accepts any dotted hostname (`lnbits/settings.py:477-479`). Private IPs are blocked by default (`lnbits/settings.py:480`), and webhooks use `SafeHttpClient` with `allow_private_ips` from settings (`lnbits/core/services/notifications.py:505-511`). `check_callback_url` runs first (`lnbits/helpers.py:256-290`, `lnbits/core/services/notifications.py:277`).

Impact: SSRF is limited by the private-IP block. Operators who turn that block off, or add broad rules, reopen it.

### R16. Hard delete of wallets is a manual CLI command (low, confirmed)

Evidence:
- `remove_deleted_wallets` runs `DELETE FROM wallets WHERE deleted = true` (`lnbits/core/crud/wallets.py:150-151`) and is called only from the CLI (`lnbits/commands.py:198`).

Impact: ledger rows for those wallets remain in `apipayments` with no owning wallet. Balances for deleted wallets are no longer reachable, which is intended, but the audit trail is shaped differently. Verify whether `apipayments` has a foreign key before running it.

## 5. Positive controls observed

- Webhook signatures are verified for Stripe, PayPal, Square and Revolut before any event is processed (`lnbits/core/views/callback_api.py:45-93`). Revolut completed orders are re-read from the API, not trusted from the payload (`lnbits/core/views/callback_api.py:465-491`).
- Payment identity is checked on every resume: a pending row must keep the same BOLT11 (`lnbits/core/services/payments.py:1013-1014`, `:884-888`), amount and payer note for offers (`:1606-1614`).
- Internal payments check invoice amount and BOLT11 match, not only the hash (`lnbits/core/services/payments.py:880-888`).
- Preimage verified before a manual SUCCESS when supplied (`lnbits/core/services/payments.py:1041-1047`) and before settling a hold invoice (`:1297-1299`).
- Deleted wallets are excluded from the uncached key lookup by the DB query (`lnbits/core/crud/wallets.py:330-331`, `:354-355`).
- Fiat service fee credit has a duplicate guard in the Lightning path (`lnbits/core/services/payments.py:1227-1232`).
- Auth checks re-run user access and two-factor on cache hits (`lnbits/decorators.py:282-286`).
- Impersonation cannot target admins or the super user (`lnbits/core/views/auth_api.py:213-219`).

## 6. Open questions and what I did not verify

1. Deployment: worker count, number of replicas and whether a single Postgres or SQLite file is shared. This decides R1 and R9 severity.
2. Funding source behavior on duplicate send (R6) and on cancel after settle (R9). These live in `lnbits/wallets/`, which I did not read.
3. Whether `apipayments` has a unique key on `(wallet, checking_id)`. The migration grep I ran found none, which matters for R4.
4. Whether `POST /api/v1/payments` is also guarded by two-factor for admin keys. `lnbits/core/services/two_factor.py:292-310` only lists auth-related paths as sensitive in the part I read.
5. Whether the global rate limiter applies to `/api/v1/auth` (R12).
6. Subscription invoice creation for Stripe (R4): whether the provider call in `create_fiat_invoice` (`lnbits/core/services/payments.py:213-223`) yields a payable checkout per event, or whether these events credit nothing. I did not trace the Stripe provider.
7. On-chain wallets, node integrations, WASM extensions and the frontend were out of scope.
8. Tests: I did not run the test suite and did not read `tests/api/test_payment_api.py` or `tests/api/test_auth.py`, so the claims above are from code reading only.

## 7. Suggested first actions

1. Move the wallet-scoped limit checks inside the same locked block as the PENDING insert (R2), and add a compare-and-set on payment status for fiat and webhook transitions (R4).
2. Replace the in-process locks with DB row locks or a status compare-and-set, or document and enforce a single worker (R1).
3. In `LightKeyChecker`, re-run the expected key type and the deleted filter on cache hits, or stop sharing one cache key between checkers (R3).
4. Require a preimage or provider proof for any admin SUCCESS, and add an audit entry for `change_payment_status` (R5).
5. Require a non-empty hash on extension releases and verify it on first install too (R10).
