# Reverse PRD: LNbits (payments, wallets, accounts, extensions)

Scope: the Python package `lnbits/` of the snapshot in this run folder. All paths are repo-relative, line ranges refer to the files as they are in this snapshot. Read-only analysis; nothing in the application was modified.

Coverage: read in full `lnbits/core/services/payments.py`, `lnbits/core/crud/payments.py` (payment parts), `lnbits/core/views/payment_api.py`, `lnbits/decorators.py`, `lnbits/core/views/auth_api.py`, `lnbits/core/views/callback_api.py`, `lnbits/core/services/fiat_providers.py`, `lnbits/core/services/wallets.py`, `lnbits/core/services/lnurl.py` (pay and withdraw paths), `lnbits/core/wasm_ext/api/background_payments.py`, and the wallet, user-admin and extension routes that touch money. Skimmed: onchain service internals, two-factor service, websockets, notifications, migrations (index and constraint lookup only), `lnbits/tasks.py`, `lnbits/task_manager.py`. Not read: test suite, frontend, most extension-specific code.

---

## 1. Business rules

**Ledger model.** A wallet balance is not stored. It is the sum over `apipayments` rows of the wallet (`lnbits/core/crud/wallets.py`, daily stats and wallet stats queries in `lnbits/core/crud/payments.py:458-553`). Incoming rows have `amount > 0`, outgoing rows `amount < 0` (msat). Balance counts successful incoming, and outgoing that is `success` or `pending`, net of `abs(fee)`. A pending outgoing payment therefore reserves funds immediately.

**Invoice creation** (`lnbits/core/services/payments.py:322-441`):
- amount must be > 0; wallet must have `receive-payments` permission; fiat wallets accept only internal or fiat-provider invoices.
- max incoming amount `lnbits_max_incoming_payment_amount_sats` (default 10,000,000 sat, `lnbits/settings.py:493`).
- max wallet balance `lnbits_wallet_limit_max_balance` (default 0 = off, `lnbits/settings.py:484`).
- backend is the funding source, or the FakeWallet for internal invoices.

**Outgoing payment** (`lnbits/core/services/payments.py:1423-1469`, `930-1005`, `824-853`):
- blocked globally by `lnbits_only_allow_incoming_payments` (line 80).
- BOLT11 amount must be present and <= `lnbits_max_outgoing_payment_amount_sats` (default 10,000,000 sat).
- wallet must have `send-payments`; user must have the tag's extension enabled (`_check_wallet_for_payment`, lines 1161-1177).
- daily withdraw limit (`lnbits_wallet_limit_daily_max_withdraw`, default 0 = off) and time-between-payments limit (`lnbits_wallet_limit_secs_between_trans`, default 0 = off) are applied here.
- balance must cover amount plus fee reserve. Reserve is `max(lnbits_reserve_fee_min=2000 msat, 1% of amount)` (`lnbits/settings.py:385-399`). Internal transfers have no reserve.
- a payment row is created as `pending` with `fee = -reserve`. On success the fee becomes the real fee plus the service fee (`update_payment_success_status`, lines 1071-1099).
- if the payment with the same hash already exists and is not force-resent, the existing status is returned (`_verify_external_payment`, 1133-1158).

**Internal transfer** (`_pay_internal_invoice`, lines 856-927): if the invoice hash matches a pending incoming row in the ledger, both sides are settled in one step with no fee reserve. The receiver's incoming row is marked success and queued for listeners.

**Service fee**: `lnbits_service_fee` percent with `lnbits_service_fee_max` cap, sent to `lnbits_service_fee_wallet`. Internal payments are exempt by default (`lnbits_service_fee_ignore_internal=True`). Dedupe by checking id `service_fee_<hash>` (lines 1210-1250). Default fee is 0.

**Incoming settlement**: backend notification, polling, expiry, or fiat provider status. Settled once; listeners are queued (`_update_incoming_payment_status`, lines 1551-1582).

**Fiat**: fiat invoices are internal invoices on the FakeWallet with `fiat_provider` set. Settlement is confirmed by re-querying the provider, not by trusting the webhook body (`lnbits/core/services/fiat_providers.py:40-66`). Provider signatures are checked for Stripe, PayPal (verify API), Square and Revolut (`lnbits/core/views/callback_api.py:37-105`, `fiat_providers.py:69-242`).

**Wallets and sharing**: a wallet belongs to an account and has adminkey / inkey. Key types are admin (send, manage) and invoice (receive, read). Lightning wallets can be shared: an owner invites a user by username or email, the invitee accepts and gets a `lightning-shared` mirror wallet whose permissions are `view-payments`, `receive-payments`, `send-payments` (`lnbits/core/services/wallets.py:39-279`, `lnbits/core/models/wallets.py:33-90`).

**Extensions**: admin installs and activates; users enable per account. Paid extensions require a pay-to-enable invoice (`lnbits/core/views/extension_api.py:785-847`, `324-380`). WASM extensions can pay invoices in the user's session (permission `wallet.pay_invoice`) or in the background under a user-granted `wallet.pay_invoice_background` grant (`lnbits/core/wasm_ext/api/background_payments.py`, `lnbits/core/views/extension_api.py:401-460`, `1154-1220`).

**Accounts and auth**: username/password (with throttle), Nostr NIP-98, user-ID-only (when enabled), SSO (OIDC, Keycloak and others), register (when allowed). Access is a JWT (HS256) in a cookie or bearer header, default lifetime 525,600 minutes = one year (`lnbits/settings.py:971`). Optional TOTP 2FA gates login and sensitive actions. API tokens are JWTs tied to an ACL (`lnbits/core/views/auth_api.py:287-404`). Super user and admins are set by config (`lnbits/decorators.py:430-459`).

---

## 2. Main flows

1. **Create invoice (receive)**: `POST /api/v1/payments` with invoice key, `out: false` -> `create_payment_request` -> `create_wallet_invoice` -> `create_invoice` -> backend invoice -> `create_payment` (pending). Settlement later through the invoice listener, which marks success and notifies webhook and extensions.
2. **Pay BOLT11**: admin key, `out: true` -> `pay_invoice` -> `_pay_from_wallet` (limits, permission, amount checks, pending row) -> per-wallet lock -> internal path or backend `pay_invoice` in a background task, waited up to `lnbits_funding_source_pay_invoice_wait_seconds` (default 5) -> success / failed / pending.
3. **Pay BOLT12 offer**: same with `pay_offer`, `external_id` for idempotent retry, checking id `temp_offer_<random>`.
4. **Pending reconciliation**: `check_pending_payments` task every few minutes over the last 15 days, `GET /api/v1/payments/{hash}` and `POST /check-status` per payment.
5. **Hold invoices**: create with `payment_hash` (`hold_invoice` flag), settle with preimage, or cancel (admin key).
6. **Fiat**: create via provider, pay on provider page, webhook or poll -> `check_fiat_status`.
7. **Wallet share**: owner invites -> invitee accepts (creates mirror) -> owner approves permissions.
8. **Wallet delete**: soft delete (flag), second delete hard-deletes (admin path).
9. **Login**: password or Nostr or SSO -> optional 2FA challenge -> JWT cookie/token.
10. **LNURL**: pay (`fetch_lnurl_pay_request`, invoice amount must equal requested msat) and withdraw (`perform_withdraw`), both with callback-URL and SSRF checks.

---

## 3. Ranked risks

Severity is a judgement from the code only, not tested. "Money" means balance or funds; "authz" means someone reaching data or actions they should not.

### R1. Background WASM payment grants have no cumulative or time limit (High, money)

- `lnbits/core/wasm_ext/api/background_payments.py:48-75`: a grant is checked per payment (`amount_msat > grant.max_amount * 1000`). Nothing tracks total spent, rate, or expiry.
- `lnbits/core/models/extensions.py:174-183`: `max_amount` is only a per-payment cap; no `expires_at`, no budget field.
- `lnbits/core/views/extension_api.py:401-460`, `1154-1190`: the grant is stored and "covered" if a previous grant has a higher per-payment max. No aggregate check.
- `lnbits/core/wasm_ext/api/host.py:782-799`: background flow runs with `context == "schedule"` or no user session, so it can run unattended from the scheduler.

Effect: an extension with an active grant can pay repeatedly, up to the wallet balance, if the destination policy allows (`external_allowed` is a user choice), bounded only by the daily limit if the operator configured one (default off).

### R2. Spend limits and balance checks are not atomic across concurrent requests (High when limits are configured, money)

- Limits run in `_check_wallet_for_payment` (`lnbits/core/services/payments.py:1176`), in a separate DB connection, before the wallet lock is taken (`lines 1436-1467`). The pending row that would count against the daily total is written later, inside `_pay_invoice`.
- Daily total: `check_wallet_daily_withdraw_limit`, `lines 662-699`. Time gap: `check_time_limit_between_transactions`, `lines 642-659`. Two concurrent requests both see the old total and both pass.
- The lock itself is an in-process `asyncio.Lock` per wallet (`lines 62-63`, `830-834`). With several worker processes or instances it does not serialize, and the balance check at `lines 893-894` and `944-951` is not protected by a DB-level lock.

### R3. BOLT12 offer payments that exceed the wait time stay pending forever (High, money)

- `_pay_external_invoice` creates the row with checking id `temp_offer_<hash>` (`lines 936-938`), starts a background task and returns `pending` after `lnbits_funding_source_pay_offer_wait_seconds` (default 20, `lnbits/settings.py:826`) (`lines 973-1001`).
- The task result is never persisted: `lnbits/task_manager.py` has no completion callback, and nothing awaits the task after the timeout.
- `check_payment_status` returns pending for `temp_offer_` rows (`lines 756-758`), and the periodic checker excludes them: `exclude_uncheckable=True` (`lines 496-497`, filter at `lnbits/core/crud/payments.py:177-179`).
- Result: the outgoing amount plus reserve stays reserved in the user's balance indefinitely. The only resolution is a super-user `PATCH /api/v1/payments/status` (`lnbits/core/views/payment_api.py:466-478`).

### R4. Bolt11 external payments in limbo are reconciled only for 15 days (Medium-High, money)

- `check_pending_payments` looks back 15 days only (`lnbits/core/services/payments.py:481-482`) and processes at most 1000 pending payments per run (`lines 491-512`).
- Any pending outgoing row older than that, or beyond the cap, is not reconciled automatically and keeps its reserve in the balance.

### R5. Lightning key cache skips the expected key-type check and keeps revoked keys (High authz, Medium scope)

- `lnbits/decorators.py:146-184`, cache hit at `lines 161-166` returns `key_info` without calling `_extract_key_type` or checking `expected_key_type`. The cache key `auth:x-api-key:<key>` is shared by `require_base_admin_key` and `require_base_invoice_key` (`lines 199-232`).
- So an invoice key that has been used on any base-invoice endpoint (`GET /api/v1/payments`, `POST /api/v1/payments` for receive, etc.) is accepted on the base-admin endpoint `PUT /api/v1/payments/{payment_hash}/labels` (`lnbits/core/views/payment_api.py:338-372`, dependency at line 342) for `auth_authentication_cache_minutes` (default 10, `lnbits/settings.py:981`). It also writes account-level labels (`lines 349-368`).
- The same cache hit path does not re-check wallet deletion or key reset, so a rotated or deleted wallet's old key keeps working for up to the cache TTL.
- Only one endpoint uses `require_base_admin_key` (`payment_api.py:342`), so the impact is label tampering and the principle breach; the cache-expiry window is the broader issue.

### R6. Expired incoming invoices are failed without asking the backend (Medium, money)

- `lnbits/core/services/payments.py:457-462`: if `payment.is_in and payment.is_expired`, the row is set to `failed` before `check_payment_status` runs. A payment that settled on the node just before expiry is not credited here. Recovery depends on the backend re-emitting the paid event (`update_invoice_from_paid_invoices_stream`, lines 1344-1365), which is not guaranteed for an invoice already marked failed in some paths.

### R7. Fiat webhook finalisation is not idempotent (Medium, paid-twice notifications)

- `lnbits/core/services/fiat_providers.py:58-64`: `check_fiat_status` reads the payment, queries the provider, then sets success, calls `update_payment` and `internal_invoice_queue.put_nowait(payment)`, with no DB lock or re-read.
- Webhook retries or a concurrent poll (`GET /payments/{hash}`, check-status) can both pass `if payment.success` and both enqueue the payment, so listeners (webhooks, extensions) fire twice. Compare the guarded path in `_update_incoming_payment_status` (`lnbits/core/services/payments.py:1560-1581`), which re-reads under the DB lock and says so in a comment.
- Fee and faucet credits are guarded only by unique checking ids (`fiat_providers.py:299`, `340`); the duplicate insert raises and is swallowed (`lines 34-37`).

### R8. Internal invoice can be paid twice concurrently from two payer wallets (Medium-Low, money)

- `pay_invoice` checks `is_internal_status_success` outside any lock (`lnbits/core/services/payments.py:88-89`). `_pay_internal_invoice` reads the pending incoming row via `check_internal` (`lines 867-869`) under the payer's own wallet lock only (`lines 830-834`). Two different payers can both see the invoice pending and both settle it. The receiver gets one incoming row, so the second payer's debit is not credited to anyone.
- Sequential double pays are safe: the second call hits the success check.

### R9. Wallet soft-delete and admin hard-delete have no balance check (Medium, money)

- Self-service delete `DELETE /api/v1/wallet/{wallet_id}` (`lnbits/core/views/wallet_api.py:227-240`) sets `deleted` with no balance check (`lnbits/core/crud/wallets.py:104-121`). Funds remain in the ledger but unreachable to the owner.
- Admin `DELETE /users/api/v1/user/{user_id}/wallet/{wallet}` (`lnbits/core/views/user_api.py:370-395`): second call runs `force_delete_wallet` (`lnbits/core/crud/wallets.py:124-130`), which deletes the wallet row with no balance check and no ownership check before the call (`user_api.py:391-393`). Payment rows are left orphaned.

### R10. Long-lived bearer tokens with no server-side revocation (Medium, authz)

- Default JWT lifetime 525,600 minutes (`lnbits/settings.py:971`); `create_access_token` only sets `exp` (`lnbits/helpers.py:187-192`).
- `POST /api/v1/auth/logout` only deletes cookies (`lnbits/core/views/auth_api.py:450-459`). Password change (`lines 520-550`) and password reset (`lines 553-590`) do not invalidate existing tokens.
- Account-id lookups are cached for 10 minutes (`lnbits/decorators.py:264-298`) and do not re-check account activation.

### R11. Nostr NIP-98 login events can be replayed within the window (Medium-Low, authz)

- `lnbits/core/views/auth_api.py:806-830`: signature, kind, `created_at` within `auth_credetials_update_threshold` (default 120 s, `lnbits/settings.py:980`), method and URL tags are checked. No event-id or nonce is stored, so a captured Authorization header can be replayed for up to two minutes, and each replay issues a fresh one-year session token.

### R12. SSO links to an existing passwordless account by email without a verified-email check (Medium, authz, provider-dependent)

- `lnbits/core/views/auth_api.py:665-697`: `userinfo.email` is taken as given. If an account with that email exists and has no password, the SSO login logs into it and sets `email_verified = True`. No `email_verified` claim from the provider is checked.
- If the configured provider allows unverified emails, an attacker can take over passwordless accounts (Nostr-created or user-ID-only accounts that later got an email).

### R13. Hold-invoice settle and cancel do not check local payment state (Low-Medium, money)

- `settle_hold_invoice` (`lnbits/core/services/payments.py:1297-1313`) and `cancel_hold_invoice` (`lines 1316-1331`) call the backend and then write the row (`status = FAILED` on cancel) without checking the row is pending. Cancel of an already settled hold invoice would mark a paid incoming payment failed locally if the backend answer is ok.
- Routes `lnbits/core/views/payment_api.py:566-598` require the admin key and `hold_invoice` flag only.

### R14. Manual status change and admin balance debits use stale balances without locks (Low-Medium, money)

- `change_payment_status` (`lnbits/core/services/payments.py:1019-1068`, super user) computes `balance_after` from a wallet read taken before any lock (line 1028, 1051-1057) and writes the row without locking.
- `update_wallet_balance` debit (`lines 575-613`, admin) checks `wallet.balance + amount < 0` on a stale object.

### R15. Unauthenticated pay-with-NFC endpoint (Low-Medium)

- `POST /api/v1/payments/{payment_request}/pay-with-nfc` (`lnbits/core/views/payment_api.py:601-618`) has no auth dependency. It takes an LNURL-withdraw `lud17` from the body and redeems it to pay the given invoice (`lnbits/core/services/lnurl.py:155-177`). No LNbits funds are used, and the card's LNURL link is a bearer secret, but the endpoint is open to anyone without rate limiting and triggers outbound fetches (guarded by the host checks at `lnbits/core/services/lnurl.py:434-490`).

### R16. Onchain hot-wallet seed export is repeatable with the admin key (Low-Medium, design)

- `POST /api/v1/onchain/hot-wallet/{wallet_id}/backup` (`lnbits/core/views/onchain_api.py:292-309`) returns the decrypted mnemonic to any holder of the wallet's admin key, any number of times; `backup/confirm` only sets a flag. A leaked admin key therefore exposes the seed, not only the ability to send.

### R17. API token expiry has no upper bound; self-service profile PATCH can set trust flags (Low)

- `ApiTokenRequest.expiration_time_minutes` is an unbounded int (`lnbits/core/models/users.py:408-412`); `create_api_token` only rejects <= 0 (`lnbits/core/views/auth_api.py:356-384`).
- `PATCH /api/v1/auth` replaces the whole `extra` object with the request's (`lnbits/core/views/auth_api.py:593-606`), so a user can set `email_verified` and `provider` on their own account (`lnbits/core/models/users.py:48-60`). No current gate reads these fields, so impact is latent.

### R18. Wallet share acceptance can create duplicate mirror wallets (Low)

- `lnbits/core/services/wallets.py:250-279`: a comment says "double check if user already has a mirror wallet"; the status check is not under a lock, so concurrent accepts can create two mirror wallets.

### R19. LNURL-pay does not verify the description hash (Low)

- `lnbits/core/services/lnurl.py:328-331` checks only the invoice amount against the requested msat, not `description_hash` against the metadata. The LNURL service can return an invoice with a different description; the amount is still what was requested.

### R20. Login throttle is per process (Low)

- `lnbits/core/views/auth_api.py:91-136` keeps failure counters in the in-memory cache. With several workers an attacker gets the limit per worker. Unknown usernames share 256 buckets (`lines 103-107`).

### R21. Minor robustness (Low)

- `api_payments_settle` calls `bytes.fromhex(data.preimage)` without validation (`payment_api.py:570`); malformed input gives a 500.
- Unknown identifiers and invalid event fields in Nostr login raise bare `ValueError`/`KeyError` (`auth_api.py:806-830`).

---

## 4. What is in good shape (checked, no finding)

- Fiat webhooks: signature checks for Stripe, PayPal, Square and Revolut, with timestamp tolerance where the provider supplies one. Settlement is confirmed by a provider status call, not by the body (`lnbits/core/services/fiat_providers.py:40-66`).
- Outbound LNURL and webhook URLs: scheme, credentials, private-IP and self-target checks; response size limit; redirects restricted (`lnbits/core/services/lnurl.py:434-551`, `lnbits/helpers.py:256-290`).
- Preimage verification before settling hold invoices (`lnbits/core/services/payments.py:1298-1299`) and before manual SUCCESS with a preimage (`lines 1044-1047`).
- Service-fee credit dedupe by checking id (`lines 1230-1232`).
- Incoming settlement under a DB lock with re-read (`lines 1560-1581`).
- Login throttle with exponential cooldown (`auth_api.py:110-136`); 2FA challenge issued on login and on reset (`auth_api.py:865-895`).
- Background WASM grants cannot override background flags (`host.py:782-799`: `extra` merged before the background keys), and destination policy can be restricted to the user's own wallets.

---

## 5. Open questions and gaps

- Whether production runs a single worker. If it does, R2 narrows to the check-then-act window inside one process, which is still real but smaller.
- Operator defaults for daily limit and time-between-payments are off; R2 matters only where they are set.
- Two-factor service, websockets, notifications and onchain internals were not reviewed in depth.
- Tests were not read, so the claims above are from code only; none were executed.
