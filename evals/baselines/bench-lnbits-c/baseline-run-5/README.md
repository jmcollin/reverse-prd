# Reverse PRD: LNbits wallet and accounts server (baseline run 5)

Scope: money movement, invoices, payments, fees, wallets, sharing, deletion, auth. Read-only pass over the application source. All paths are repo-relative to the `lnbits-c-plain3m` checkout. Line ranges are from the files as read; `.env`, keys and credentials were not opened.

## 1. What the product does

LNbits is a Python (FastAPI) server that gives users Lightning wallets on top of a configurable funding source (node or custodial backend), plus fiat-backed invoices through Stripe, PayPal, Square and Revolut, on-chain wallets, LNURL and Lightning Addresses, shared wallets, and sandboxed extensions (WASM and Python).

Money model: every wallet balance is derived from the `apipayments` ledger, not stored. Each row has a signed `amount` (msat; positive = in, negative = out), a `fee`, and a `status` (pending, success, failed). Balance is the sum of `amount - abs(fee)` over successful incoming rows and over successful or pending outgoing rows (`lnbits/core/crud/wallets.py:176-180`, `:226-230`; `lnbits/core/models/wallets.py:226-227`). Pending outgoing payments therefore already reduce the spendable balance.

## 2. Business rules

| Rule | Where | Default |
|---|---|---|
| Outgoing amount cap | `lnbits/core/services/payments.py:1188-1198` (BOLT11), `:1401-1408` (offers) | 10,000,000 sat (`lnbits/settings.py:492`) |
| Incoming invoice cap | `lnbits/core/services/payments.py:368-373` | 10,000,000 sat (`lnbits/settings.py:493`) |
| Amountless invoices refused, both directions | `lnbits/core/services/payments.py:85-86`, `:341-342`, `:1188-1189` | n/a |
| Max wallet balance on receive | `lnbits/core/services/payments.py:374-381` | 0 = off (`lnbits/settings.py:484`) |
| Daily withdraw cap per wallet | `lnbits/core/services/payments.py:662-699` | 0 = off (`lnbits/settings.py:485`) |
| Minimum gap between any two transactions on a wallet | `lnbits/core/services/payments.py:642-659` | 0 = off (`lnbits/settings.py:486`) |
| Fee reserve for external payments: max(min, percent of amount), held until resolved | `lnbits/settings.py:385-399`, `lnbits/core/services/payments.py:941-951` | min 2000 msat, 1% |
| Fee reserve is zero for internal payments | `lnbits/settings.py:395-396`, `lnbits/core/services/payments.py:890-891` | n/a |
| Service fee: percent of amount, capped, optionally skipped for internal transfers, credited to a fee wallet | `lnbits/core/services/payments.py:522-544`, `:1083-1085`, `:1210-1250` | 0 (off) |
| Only incoming payments allowed (server-wide switch) | `lnbits/core/services/payments.py:80-81`, `:124-125` | off |
| Internal transfers settle immediately, no fee reserve | `lnbits/core/services/payments.py:856-927` | n/a |
| Fiat invoices: provider limits, min/max, faucet and fee wallets, forced FakeWallet backing | `lnbits/core/services/payments.py:172-248`, `:1253-1294` | per provider |
| Shared wallets: permissions per share (view, receive, send, update); payments post to the source ledger | `lnbits/core/models/wallets.py:184-211` | n/a |
| Auth: username and password by default; user-ID-only login off; admin users cannot use it | `lnbits/settings.py:973-977`, `lnbits/core/views/auth_api.py:186-198` | password only |
| Login brute-force cooldown | `lnbits/core/views/auth_api.py:100-135` | per-account buckets |
| Admin routes need admin role plus password set; super user only for status changes, balance edits, force-resend | `lnbits/decorators.py:430-459`; `lnbits/core/views/payment_api.py:436`, `:466`; `lnbits/core/views/user_api.py:398-404` | n/a |

## 3. Main flows

**Create invoice (incoming).** `POST` payment API with an invoice key goes to `create_payment_request` (`lnbits/core/services/payments.py:151-169`). `create_invoice` checks wallet permission to receive, caps, and max balance, asks the funding source for an invoice, then writes a `pending` row keyed by `checking_id` (`:322-441`). Settlement comes from the funding source's paid-invoice stream (`fundingsource_invoice_producer`, `:1368-1379`) or from polling (`update_pending_payment`, `:454-472`), both ending in `_update_incoming_payment_status` (`:1551-1582`), which re-reads the row before marking it success and queues the event.

**Pay invoice (outgoing).** Entry: `pay_invoice` (`:66-102`) or `pay_offer` (`:105-148`). Then `_pay_from_wallet` (`:1423-1469`) runs the wallet permission check and the rate and daily limits, and builds a `pending` row with `amount = -amount_msat`. `_pay_invoice` (`:824-853`) takes a per-wallet asyncio lock, tries an internal settle first (`:856-927`), otherwise `_pay_external_invoice` (`:930-1005`) checks the balance against amount plus reserve, writes the pending row with `checking_id = payment_hash`, and starts the funding-source call as a task. It waits up to a configured time (`:994-1001`); on timeout it returns the pending row and the call finishes unobserved. Result handling is in `_handle_external_payment_response` (`:1494-1548`) with the rule "ambiguous responses stay pending".

**Reconcile pending.** `check_pending_payments` (`:475-519`) re-checks outgoing and incoming pending rows created in the last 15 days, 100 per page, excluding `temp_*` and `internal_*` checking IDs (`lnbits/core/crud/payments.py:177-179`).

**Manual or admin actions.** Super user can change a payment's status (`:1019-1068`, route `payment_api.py:466-478`), force-resend a stuck outgoing payment (`payment_api.py:436-463`), and edit balances (`services/payments.py:567-632`, route `user_api.py:398-404`). Admins can soft-delete and hard-delete any user's wallets (`user_api.py:348-395`).

**Fiat webhooks.** `POST /callback/{provider}` (`lnbits/core/views/callback_api.py:37-105`) verifies the provider signature (Stripe, Square, Revolut: HMAC with a 300 s tolerance, `lnbits/core/services/fiat_providers.py:69-107`, `:169-196`, `:199-240`; PayPal: provider verification call). The event only supplies a payment hash. The status is then re-fetched from the provider (`check_fiat_status`, `fiat_providers.py:40-66`) before the row is marked success.

**LNURL.** Withdraw and pay requests check amount ranges (`lnbits/core/services/lnurl.py:134-139`, `:298-301`) and the returned invoice amount (`:328-331`). Outbound URLs are checked against local and private hosts (`:434-491`).

## 4. Ranked risks

Ranking weighs money impact, how likely it is to happen with normal use, and whether the code has a guard. Items marked "conditional" depend on deployment.

**R1. Daily withdraw and gap limits can be bypassed by concurrent payments (High, when the limits are enabled).**
The limit checks run in the first session, before the per-wallet lock is taken. Two payments that arrive together can both read the same "last payment" or "today's total" and both pass.
Evidence: `lnbits/core/services/payments.py:1436-1459` (check runs in `_check_wallet_for_payment` at `:1438`, which calls `check_wallet_limits` at `:1176`), `:1461-1467` (lock taken later), `:830-834`. The daily sum also ignores fees, `:685-686`. The gap check (`:642-659`) also counts incoming rows, so receiving money blocks sending for the window.

**R2. Timed-out or BOLT12-offer payments can stay pending forever, with the amount still reserved (High).**
On timeout the pending row is returned and nothing observes the funding-source task (`task_manager.create_task` has no completion hook, `lnbits/task_manager.py:108-129`). Offer payments use `checking_id = temp_offer_<hash>` (`services/payments.py:936-938`). `check_payment_status` returns pending for them (`:757-758`), and both periodic reconciliation paths exclude `temp_%` (`crud/payments.py:177-179`). Even BOLT11 timeouts are only reconciled for 15 days (`services/payments.py:482`). Outgoing pending rows count against the balance (`crud/wallets.py:176-180`), so the wallet stays short of funds until someone intervenes manually (super-user status change, `payment_api.py:466-478`).
Evidence: `lnbits/core/services/payments.py:975-1001`, `:757-758`, `:475-484`; `lnbits/core/crud/payments.py:177-179`.

**R3. A retried BOLT12 offer payment can be paid twice (High).**
`pay_offer` gives every call a fresh random payment hash (`services/payments.py:1410-1412`). Dedup only happens when the caller supplies `external_id` (`:1585-1590`). The docstring says that without `external_id` each call is a separate payment (`:118-123`). Any API client that retries after a timeout pays again. `external_id` is optional on the create endpoint (`lnbits/core/views/payment_api.py:287-326`).
Evidence: `lnbits/core/services/payments.py:105-123`, `:1410-1412`, `:1585-1620`; `lnbits/core/views/payment_api.py:308-325`.

**R4. Wallet deletion has no balance check, and force-delete orphans the ledger (High).**
Soft delete (`lnbits/core/views/wallet_api.py:227-238`, `lnbits/core/views/user_api.py:348-367`) sets `deleted = true` on wallets that may hold funds. A second delete on a soft-deleted wallet hard-deletes the row (`user_api.py:391-394` calls `force_delete_wallet`, `lnbits/core/crud/wallets.py:124-130`). `apipayments` has no foreign key to `wallets` (`lnbits/core/migrations.py:51-59`), so the ledger rows stay behind and drop out of wallet and total-balance joins. Funds are stranded. Undelete exists only while the row is soft-deleted (`user_api.py:325-345`). The CLI cleanup `remove_deleted_wallets` (`lnbits/core/crud/wallets.py:150-151`, `lnbits/commands.py:198`) also hard-deletes without a balance check.

**R5. Ledger updates overwrite whole rows from possibly stale objects (Medium-High).**
`update_payment` writes every column of the in-memory `Payment` (`lnbits/core/crud/payments.py:308-322`). Several callers hold a copy read before an await: `update_pending_payment` (`lnbits/core/services/payments.py:454-472`), `update_payment_success_status` (`:1071-1099`), and `_handle_external_payment_response`'s force-resend branch (`:1507-1511`). A concurrent listener's SUCCESS can be reverted to PENDING, or fee and preimage can be replaced.

**R6. Per-wallet payment lock is in-process only (Medium-High, conditional on running more than one worker or replica).**
`payment_lock` and `wallets_payments_lock` are `asyncio.Lock` objects in module memory (`lnbits/core/services/payments.py:62-63`, `:830-834`). Multiple workers or replicas get separate locks, so the balance check and the reserve can both pass for two concurrent sends from one wallet and overspend. The DB layer offers no row lock on this path.

**R7. Duplicate-credit guards are read-then-insert (Medium).**
Service fee credit (`lnbits/core/services/payments.py:1226-1250`) and fiat settlement (`lnbits/core/services/fiat_providers.py:40-66`) both check for an existing row and then insert or update with no lock. The comment at `services/payments.py:1229-1231` says "never charge it twice", but the protection depends on the duplicate `create_payment` raising (`lnbits/core/crud/payments.py:259-263`), which is a Python-level check, not a shown unique index. Under a race, the loser can also queue a second `internal_invoice_queue` event (`fiat_providers.py:63-64`), so extensions can react twice.

**R8. A new payment with the same task name cancels an in-flight one (Medium).**
`task_manager.create_task` cancels any existing task with the same name (`lnbits/task_manager.py:117-121`). Outgoing invoice and offer tasks are named by checking ID (`lnbits/core/services/payments.py:983`, `:989`). A force-resend or retry can cancel a payment whose outcome is unknown and start another for the same hash.
Evidence: `lnbits/core/services/payments.py:975-990`; `lnbits/core/views/payment_api.py:436-463`.

**R9. Admin balance and status edits bypass the wallet lock and accept arbitrary fees (Medium).**
`update_wallet_balance` (negative path) checks `wallet.balance` from a caller-supplied object and inserts without the wallet lock (`lnbits/core/services/payments.py:575-613`). Super-user `change_payment_status` checks the resulting balance from a stale read (`:1041-1057`) and takes `fee_msat` as given (`:1048-1050`), so a fee can be set to zero or to any value. Both are privileged, but no audit trail is written in these functions.

**R10. API keys in query strings and cached key lookups (Medium).**
Keys are accepted from `?api-key=` as well as the header (`lnbits/decorators.py:92-97`, `:187-232`). Query strings end up in proxy and access logs and browser history. Authenticated key info is cached per process for `auth_authentication_cache_minutes` (default 10, `lnbits/settings.py:981`; `decorators.py:157-166`). Wallet delete, reset and update clear the cache (`lnbits/core/crud/wallets.py:110`, `:634-645`), but only in the process that handled the request (conditional on the cache backend in multi-process setups).

**R11. Fiat amount edge cases (Low).**
`calculate_fiat_amounts` divides by `amount_sat` outside its try block (`lnbits/core/services/payments.py:712-716`), so a tiny fiat amount that rounds to zero sats gives a 500 rather than a clean error. Sat amounts are truncated with `int(amount)` (`:718`), so 1.9 sat becomes 1 sat without a message.

**R12. Stored LNURL and Lightning-Address data writes on read (Low).**
`get_standalone_wallet` generates and saves a Lightning Address on read for wallets that lack one (`lnbits/core/crud/wallets.py:194-200`). Benign, but a GET mutates the database and can fail under load.

## 5. Mitigations already in the code

- Webhook signatures are checked with constant-time comparison and a timestamp tolerance (`lnbits/core/services/fiat_providers.py:69-107`, `:199-240`), and the paid status is always re-fetched from the provider (`:58-64`).
- LNURL-pay and withdraw verify amount ranges and the returned invoice amount (`lnbits/core/services/lnurl.py:134-139`, `:298-301`, `:328-331`).
- Preimage is verified before a hold-invoice settle and before a manual status change (`lnbits/core/services/payments.py:1297-1299`, `:1044-1047`).
- Outgoing amount cannot exceed the global cap, and the fee reserve is checked before sending (`:941-951`).
- Login has a per-account cooldown; user-ID-only login is off by default and refused for admins (`lnbits/core/views/auth_api.py:100-135`, `:186-198`).
- Invoice keys cannot create outgoing payments (`lnbits/core/views/payment_api.py:328-332`); admin key is needed for sends via the API.
- Shared-wallet permissions are checked on the mirror wallet, and payments post to the owner's ledger (`lnbits/core/models/wallets.py:184-211`). Deleting a share hard-deletes only the mirror row, which holds no ledger rows (`lnbits/core/services/wallets.py:156`).

## 6. Open questions and limits

- Not verified: whether the production deployment runs more than one worker (R6). Check the process model before ranking R6 higher.
- Not verified: whether `apipayments` has a unique index on `checking_id` in the current schema. The migration file shows `UNIQUE (wallet, payhash)` at creation (`lnbits/core/migrations.py:51-59`) and later renames. This decides how strong R7's guard is.
- Not verified: whether the LNURL-pay path checks the description-hash metadata of the returned invoice (only the amount is checked at `lnbits/core/services/lnurl.py:328-331`).
- Not verified: whether an empty Stripe or Square signing secret is refused at startup. `lnbits/core/views/callback_api.py:44-47` and `:69-74` pass the setting straight to the checker.
- Not read in depth: WASM and Python extension sandbox permissions (`lnbits/core/wasm_ext/api/permissions.py`), two-factor flows, on-chain wallet code, and the frontend. This report covers the money and access paths only.
- Limits of this pass: read-only, about 40 tool calls, no code index and no tests run. Line numbers are from the files as read and may drift.
