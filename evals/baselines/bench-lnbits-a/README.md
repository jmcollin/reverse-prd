# Reverse PRD: LNbits (wallet and accounts server)

Scope: the Python backend under `lnbits/` (core services, views, wallets, decorators, settings). Read-only analysis from code; nothing was executed. Line ranges are from the files as they stand in the repo. Focus: money, double payment, wrong computation, data corruption, and unauthorized access.

## 1. Product summary

LNbits is a self-hosted Lightning Network wallet and accounts server. A server operator runs one instance. Users get accounts (username/password or passwordless), hold one or more wallets, and create or pay invoices (BOLT11, BOLT12 offers, LNURL). Money is held by a configured funding source (`lnbits/wallets/*`, selected by `lnbits_backend_wallet_class`, default `VoidWallet` at `lnbits/settings.py:822`). LNbits keeps its own ledger in table `apipayments`: every balance is the sum of payment rows, not a stored number. Extensions (`lnbits/core/services/extensions.py`, WASM sandbox under `lnbits/core/wasm_ext/`) hook into invoice and payment events.

Roles:
- Super user: `settings.super_user`, must have a password (`lnbits/decorators.py:448-459`).
- Admin: `settings.super_user` or `lnbits_admin_users` (`lnbits/decorators.py:430-445`).
- Account user: owns wallets; can share wallets with permissions (`lnbits/core/views/wallet_api.py:112-141`).
- Anonymous: can read a payment's paid status by hash (`lnbits/core/views/payment_api.py:497-538`), can call fiat and LNURL callbacks.

## 2. Business rules (as coded)

Ledger and balances
- A wallet balance is the sum of `apipayments` rows. Incoming rows are positive amount, outgoing negative (`lnbits/core/services/payments.py:1486-1491`, `_payment_balance_contribution`).
- Pending outgoing payments reserve funds: they count against balance (same function, PENDING case).
- Balance cannot go negative: checked for internal payments (`:893-894`), external payments (`:944-951`), and manual status changes (`:1056-1057`).
- Admin credit (`update_wallet_balance`, `:567-632`) writes a SUCCESS invoice row. Admin debit writes a SUCCESS outgoing row. Positive credit is capped by `lnbits_wallet_limit_max_balance` (`:616-620`, default 0 = off).

Fees
- Outgoing fee reserve: `max(lnbits_reserve_fee_min = 2000 msat, amount * lnbits_reserve_fee_percent / 100)`, zero for internal payments (`lnbits/settings.py:385-399`). Must cover reserve plus service fee before a payment starts (`lnbits/core/services/payments.py:941-951`).
- Service fee: `lnbits_service_fee` percent, capped by `lnbits_service_fee_max`, credited to `lnbits_service_fee_wallet` (`:531-544`). Internal payments are exempt by default (`lnbits/settings.py:388`). Fiat providers have their own fee and limits (`:547-564`, `:1253-1295`).
- The service fee is credited once per payment hash, keyed `service_fee_{payment_hash}` (`:1226-1232`).

Limits (all default off)
- Max outgoing per payment: `lnbits_max_outgoing_payment_amount_sats` = 10,000,000 sats (`lnbits/settings.py:492`). Max incoming per invoice likewise (`:368-373`).
- Minimum time between a wallet's payments: `lnbits_wallet_limit_secs_between_trans` (`:642-659`).
- Daily withdrawal cap per wallet: `lnbits_wallet_limit_daily_max_withdraw`, since local midnight (`:662-699`). A negative value forbids all spending (`:668-669`).
- `lnbits_only_allow_incoming_payments` blocks all outgoing payments (`:80-81`, `:124-125`).

Payment lifecycle
- Incoming: created PENDING with the backend invoice. Becomes SUCCESS via the backend's paid-invoice stream or polling (`:1344-1365`, `:1368-1379`, `:1551-1582`). Expired ones become FAILED with label `expired` (`:459-462`).
- Outgoing: a row is written PENDING before the backend call (`:964-969`). The backend call runs as a task with a wait (`lnbits_funding_source_pay_invoice_wait_seconds`). If the wait times out, the call returns PENDING and the task keeps running (`:994-1001`). Final status comes from `_handle_external_payment_response` (`:1494-1548`) or the periodic checker (`:475-517`, 15-day window).
- Internal (same instance): the receiver's invoice row is flipped to SUCCESS and the payer's row is written SUCCESS in one step with no network hop (`:856-927`).
- Hold invoices: created with a caller-supplied payment hash, then settled or cancelled by the owner with the preimage or cancelled (`:1297-1331`).
- Webhooks: outgoing and incoming payments may carry a `webhook` URL. It is validated against `lnbits_callback_url_rules` and posted once the payment is SUCCESS (`lnbits/core/services/notifications.py:267-291`, `:503-518`).

Authentication and access
- Wallet keys: admin key (full), invoice key (read and create-invoice). Request keys are matched to wallets (`lnbits/decorators.py:107-115`, `:130-143`, `:155-184`).
- Account access: JWT access tokens (HS256, secret `auth_secret_key`, `lnbits/settings.py:1233-1245`). Optional API tokens with per-endpoint read/write ACLs (`lnbits/core/views/auth_api.py:374-384`, `lnbits/decorators.py:402-427`). Optional two-factor (`lnbits/core/services/two_factor.py`).
- Login throttle on password failures (`lnbits/core/views/auth_api.py:110-163`).
- Accounts are created only when `lnbits_allow_new_accounts` is set (`lnbits/settings.py:57`, `:79`).
- Account list endpoints use `is_admin_id` to decide between all wallets and own wallets (`lnbits/core/views/payment_api.py:243-257`).
- Fiat webhooks: Stripe, Square and Revolut signatures are verified (`lnbits/core/services/fiat_providers.py:69-109`, `:169-196`, `:199-242`); PayPal is verified through its API.

## 3. Main flows

1. Create invoice (receive): `POST /api/v1/payments` with invoice or admin key, `out=false` -> `create_payment_request` -> `create_wallet_invoice` -> `create_invoice` (`lnbits/core/views/payment_api.py:287-335`, `lnbits/core/services/payments.py:251-441`). The backend creates a BOLT11, a PENDING row is written, and the invoice is returned. Fiat invoices go through a fiat provider first (`:172-248`).
2. Pay invoice (send): `POST /api/v1/payments` with `out=true` and admin key -> `pay_invoice` -> `_pay_from_wallet` (wallet checks and limits) -> `_pay_invoice` (per-wallet lock) -> internal or external path (`lnbits/core/services/payments.py:66-102`, `:1423-1469`, `:824-853`).
3. Status check: `GET /api/v1/payments/{hash}` (public) and `POST /api/v1/payments/check-status` (account) -> `update_pending_payment` -> backend status (`payment_api.py:407-433`, `:497-538`; `payments.py:454-472`, `:755-773`).
4. Pending reconciliation: scheduled task `check_pending_payments` every batch of 15 days of pending rows (`payments.py:475-517`).
5. Incoming settlement from backend stream: `fundingsource_invoice_producer` -> `update_invoice_from_paid_invoices_stream` -> `_update_incoming_payment_status` -> `invoice_queue` for extensions and webhook (`payments.py:1368-1379`, `:1344-1365`, `:1551-1582`).
6. Manual admin actions: super-user PATCH `/api/v1/payments/status` (`payment_api.py:466-478`), force-resend (`:436-463`), hold-invoice settle and cancel (`:566-599`).
7. Labels: `PUT /api/v1/payments/{hash}/labels` with admin key (`payment_api.py:338-372`).

## 4. Ranked risks

Ranked by likely impact on money first, then access control, then data integrity. Each is a code-reading finding, not reproduced at runtime. The race findings need concurrent requests to trigger.

1. **Internal invoice can be paid by two payers at once.** Two different wallets paying the same internal invoice can both pass the "already paid" check and both settle it. The receiver's invoice is queued twice, so extensions and webhooks fire twice.
   Evidence: `lnbits/core/services/payments.py:88-89` (pre-check outside any lock), `:830-834` (lock keyed per paying wallet, so payers do not serialize against each other), `:867-869` (`check_internal` reads pending rows), `:902-913` (payer row created, invoice flipped to SUCCESS after awaits), `:922` (second queue event); `lnbits/core/crud/payments.py:568-582` (plain SELECT, no `FOR UPDATE`, no uniqueness on pending rows).
   Impact: payer debited for an invoice already settled, receiver fulfilled twice. Likelihood: low to medium (needs concurrent payments of one invoice).

2. **Invoice key can pass an admin-level base check within the cache window.** `LightKeyChecker` caches the resolved key info under `auth:x-api-key:{key}`. On a cache hit it returns the stored key type without running the expected-type check. The same cache key serves both `require_base_invoice_key` and `require_base_admin_key`. So an invoice key that was cached through the invoice route can then call a route guarded by `require_base_admin_key`. Only the label-update route uses that dependency today.
   Evidence: `lnbits/decorators.py:157-166` (cache hit returns without `_extract_key_type`), `:178-183` (cache set), `:107-115` (`expected_key_type` check exists only on the miss path); `lnbits/core/views/payment_api.py:342-343` (guarded by `require_base_admin_key`); cache TTL `lnbits/settings.py:981` (default 10 minutes).
   Impact: label writes by an invoice key; any future route on this dependency inherits the bypass. Access-control break, low immediate harm.

3. **Wallet limits (time between payments, daily cap) are checked outside the lock that serialises payments.** Two concurrent sends can both pass the daily-cap or time-gap check, then both debit. The cap is exceeded.
   Evidence: `lnbits/core/services/payments.py:1436-1438` (`_check_wallet_for_payment` -> `check_wallet_limits` before any lock), `:1461-1467` (lock taken only in `_pay_invoice`, which does not re-check limits), `:662-699` (daily sum), `:642-659` (time gap). Limits default to off: `lnbits/settings.py:484-485`.
   Impact: wrongly computed policy; spend above the configured cap. Only matters where operators set limits.

4. **A late write can flip a successful outgoing payment to FAILED and refund the balance.** Callers hold a Payment snapshot, await a backend call, then write the whole row back. If the backend answer is "failed" while the row is already SUCCESS (or another path settled it meanwhile), the write overwrites SUCCESS with FAILED. Balance then rises by the amount although funds left the node.
   Evidence: `lnbits/core/crud/payments.py:308-322` (`update_payment` writes every column from the snapshot, keyed only by wallet and checking_id); `lnbits/core/services/payments.py:454-472` (`update_pending_payment`: network await, then `status.failed` -> FAILED write), `:1513-1514` (`_handle_external_payment_response` failure write), `:475-517` (checker holds stale objects across awaits), `:1486-1491` (FAILED contributes 0, so the balance is restored).
   Impact: money lost to the operator or double spend if the user retries. Likelihood low (requires backend and DB disagreement or concurrent resolution), impact high.

5. **Outgoing payments that stay PENDING are not always reconciled, and force-resend spends nothing.** A timed-out payment returns PENDING while its backend task continues; if the result is lost, the row stays PENDING. The checker only looks back 15 days (`since = now - 15 days`). Retries are blocked ("still pending"), so the user cannot recover. Force-resend (super user) sets `spent_amount = 0`, skipping the balance check for the amount, and re-sends the same invoice.
   Evidence: `lnbits/core/services/payments.py:994-1001` (timeout returns pending), `:975-990` (background task, result not written back), `:482` (15-day window), `:475-517`; `:956-957` (retry verifies, raises pending), `:943` (`spent_amount = 0 if force_resend`), `:959-962`, `:1508-1511`; `lnbits/core/views/payment_api.py:436-463`.
   Impact: funds stuck in limbo beyond 15 days; double send if the first attempt is actually in flight on the node. Relies on node-side duplicate rejection, which is not checked here.

6. **Incoming settlement is check-then-act with no row lock.** The code comment claims the check and settle run under a DB lock, but the read uses no `FOR UPDATE`. Polling and the stream can both see PENDING, both write SUCCESS, and both queue the event. Other routes do use `for_update=True` (`payment_api.py:345`, `:386`, `:572`, `:589`), so the pattern exists but is not applied here.
   Evidence: `lnbits/core/services/payments.py:1560-1581` (comment and logic), `:1563-1565` (`get_standalone_payment` without `for_update`), `:1580-1581` (queue put); `lnbits/core/crud/payments.py:42`, `:56` (the `for_update` parameter).
   Impact: duplicate fulfilment or webhook for one incoming payment; double crediting if an extension credits on each event.

7. **Super user can force payment status with no proof of payment.** `PATCH /api/v1/payments/status` accepts SUCCESS with a caller-supplied `fee_msat` and no preimage when the stored payment has none. Balance is checked, but the recorded fee and status are whatever the operator chooses.
   Evidence: `lnbits/core/views/payment_api.py:466-478` (super user only); `lnbits/core/services/payments.py:1019-1068` (`change_payment_status`), `:1041-1047` (preimage verified only if supplied), `:1025` and `:1050` (caller `fee_msat`), `:1056-1057` (balance guard), `:1061-1065` (status written with the supplied fee).
   Impact: ledger edited by a privileged user. Trust risk rather than an attack; audit is limited to the `status-changed` label (`:1058-1059`).

8. **Service fee credit can be applied twice under concurrency.** The duplicate check for `service_fee_{hash}` is a read then a write with no uniqueness guarantee. The comment says the check and creation share a lock, but `db.connect()` is a separate connection, not a lock. Two concurrent SUCCESS updates for one payment can both credit the fee wallet. The fee wallet then holds money with no matching debit.
   Evidence: `lnbits/core/services/payments.py:1226-1250` (comment at `:1226-1229`, check at `:1230-1232`, create at `:1245-1250`), called from `:925` and `:1090`.
   Impact: operator fee ledger inflated.

9. **Per-wallet payment lock is in-process only.** `payment_lock` and `wallets_payments_lock` are `asyncio.Lock` objects in one process. With several worker processes or replicas, the balance check and debit are not serialised across them. Whether the deployment runs multiple workers was not verified in this read.
   Evidence: `lnbits/core/services/payments.py:62-63`, `:830-834`; `lnbits/core/crud/payments.py:246-288` (no DB-level guard on balance).
   Impact: overspend across processes. Conditional on deployment shape.

10. **Duplicate check and checking-id rename are not atomic or scoped.** `create_payment` dedupes by a read that the code notes could be removed with DB constraints. `update_payment_checking_id` updates every row with the old checking_id, regardless of wallet.
    Evidence: `lnbits/core/crud/payments.py:259-263` (check-then-insert; comment at `:260`), `:291-305` (`WHERE checking_id = :old_id`, no wallet filter), `:319-320` (rename is triggered from `update_payment`).
    Impact: a rename can touch another wallet's row if checking ids collide across wallets; duplicates possible under concurrency.

11. **Outgoing webhooks are unsigned and double-encoded.** The POST carries only a User-Agent. Receivers cannot tell a genuine "paid" notice from a forged one. The body is `json=payment.model_dump_json()`, which serialises a JSON string, not an object, so receivers get a quoted string.
    Evidence: `lnbits/core/services/notifications.py:503-518` (headers at `:514`, body at `:515`), `:267-291` (dispatch, status marking).
    Impact: integrators that trust the POST can be spoofed; payload shape likely breaks consumers.

12. **JWT signing secret is persisted in plaintext in the data folder.** If the data directory leaks, any access token can be forged. Keys are not rotated.
    Evidence: `lnbits/settings.py:1233-1245` (random key written to `.lnbits_auth_key_v1`), `lnbits/decorators.py:398` (HS256 decode with that secret).
    Impact: full account takeover from a data-directory leak.

13. **Callback URL policy is permissive by default.** Default rules accept any public-looking hostname with a dotted, alphabetic TLD. Private addresses are blocked only by the SafeHttpClient layer, and only when `lnbits_callback_allow_private_ips` is false (default). If an operator empties the rules list, every URL passes the rule check.
    Evidence: `lnbits/settings.py:477-480` (default rule, private IPs off), `lnbits/helpers.py:277-279` (no rules = allow all), `lnbits/core/services/notifications.py:507-511`, `lnbits/utils/safe_http.py:256-267`.
    Impact: server-side request forgery toward internal hosts if the operator misconfigures; mitigated by default.

14. **Fee reserve used for the balance check differs from the value passed to the backend.** The settings comment requires one value for both. Balance check uses reserve plus service fee (`payments.py:941`); the backend gets reserve only (`:971`, `:986-988`). The mismatch is conservative (the balance check is stricter), so no loss was found, but the invariant in the comment is not met literally.
    Evidence: `lnbits/settings.py:392-399`, `lnbits/core/services/payments.py:941-951`, `:971`.
    Impact: low; documentation or invariant drift.

## 5. Open questions

- Does the deployment run more than one worker process (risk 9)? Check the Dockerfile and `lnbits.sh`, which were not read.
- Does the funding source enforce the fee limit passed in (risk 5 and 14)?
- Is there a test for concurrent internal payments (risk 1)?
- Are wallet keys cached beyond reset (`lnbits/core/crud/wallets.py:635-644` pops the cache on change, which looks correct)?
