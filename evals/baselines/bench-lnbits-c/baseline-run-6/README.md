# LNbits: reverse PRD (money, ledger, access risks)

Scope: the Python/FastAPI core under `lnbits/` (wallets, invoices, payments, fees, auth, fiat webhooks, LNURL, wallet sharing, admin). Extensions and the WASM runtime were out of scope except where they touch the core ledger. Read-only pass; nothing in the application was modified. Line numbers are as read in this run.

## 1. What the product does

- Accounts (username/password by default) own one or more wallets. A wallet has an `adminkey` (send, full control) and an `inkey` (receive and read). Keys are the bearer credentials for the API (`lnbits/core/models/wallets.py:120-124`).
- The ledger is a single table, `apipayments`. A wallet's balance is derived from its rows: `SUM(amount - ABS(fee))` over rows that are `success`, or `pending` outgoing (`lnbits/core/crud/payments.py:421-456`, `lnbits/core/models/wallets.py:225-227`). Amounts are in msat. Incoming rows have `amount > 0`, outgoing `amount < 0` (`lnbits/core/models/payments.py:177-183`).
- Incoming: `create_wallet_invoice` / `create_invoice` ask the funding source for a BOLT11 invoice, then insert a `pending` row (`lnbits/core/services/payments.py:251-319`, `322-441`). Settlement comes from the backend stream (`fundingsource_invoice_producer`, `:1368-1381`) or polling (`check_pending_payments`, `:475-519`).
- Outgoing: `pay_invoice` / `pay_offer` validate the request, then `_pay_from_wallet` (`:1423-1469`) runs a limit check, then `_pay_invoice` under a per-wallet lock (`:824-853`). An internal invoice (same server) is settled directly (`_pay_internal_invoice`, `:856-927`). An external one reserves the balance and fee, inserts a `pending` row, and calls the backend in a task (`_pay_external_invoice`, `:930-1005`). The result is applied by `_handle_external_payment_response` (`:1494-1548`).
- Fiat: fiat invoices are internal rows with `fiat_provider` set, settled by Stripe, PayPal, Square or Revolut webhooks (`lnbits/core/views/callback_api.py:37+`) or by polling `check_fiat_status` (`lnbits/core/services/fiat_providers.py:40-66`).
- Sharing: an owner invites a user by username or email. On acceptance a `lightning_shared` "mirror" wallet is created for the invitee, which pays and receives against the source wallet (`lnbits/core/services/wallets.py:250-280`, `lnbits/core/models/wallets.py:157-223`). Permissions are VIEW, SEND, RECEIVE.
- Admin: an admin (account in `lnbits_admin_users` or the super user, with a password) manages users and wallets (`lnbits/core/views/user_api.py`, `lnbits/decorators.py:430-447`). The super user alone handles force-resend, manual payment status changes, key reset and settings deletion.

## 2. Business rules (as coded)

| Rule | Where |
|---|---|
| Reserve for outgoing external payments = `max(lnbits_reserve_fee_min = 2000 msat, lnbits_reserve_fee_percent = 1% of amount)`. Internal payments reserve 0. | `lnbits/settings.py:385-401` |
| Service fee = `lnbits_service_fee` % of amount, capped by `lnbits_service_fee_max`, only if `lnbits_service_fee_wallet` is set. Internal payments are exempt when `lnbits_service_fee_ignore_internal` is true (default). | `lnbits/core/services/payments.py:531-544`, `lnbits/settings.py:387-390` |
| Outgoing must fit balance + reserve + service fee, checked under the wallet lock. | `lnbits/core/services/payments.py:893-894` (internal), `:944-951` (external) |
| Max single invoice: 10,000,000 sat in each direction by default. Outgoing is also capped by the fiat/offer rules. | `lnbits/settings.py:492-493`, `lnbits/core/services/payments.py:1188-1198` |
| Optional wallet balance cap, daily withdraw cap, minimum time between transactions. The time limit counts any payment, incoming included. | `lnbits/settings.py:484-486`, `lnbits/core/services/payments.py:642-699` |
| A payment with the same checking id cannot be created twice. An external payment to the same hash from another wallet is rejected by the global check. | `lnbits/core/crud/payments.py:259-263`, `lnbits/core/services/payments.py:953-957` |
| Incoming invoices past their bolt11 expiry are marked failed. | `lnbits/core/services/payments.py:459-462`, `lnbits/core/models/payments.py:185-186` |
| Settled payments are never charged twice for service fee: the fee row uses checking id `service_fee_<hash>` and is skipped if it exists. | `lnbits/core/services/payments.py:1227-1232` |
| Only lightning wallets can be shared; a wallet can be invited by username or email; re-invite of the same pair is refused. | `lnbits/core/services/wallets.py:39-76` |
| Login: 5 failures block a bucket; per-account or per-unknown-identifier. | `lnbits/core/views/auth_api.py:91`, `:104-125` |
| Account creation: anonymous creation needs `new_accounts_allowed`, the `user-id-only` method, and no activation requirement. Both defaults are off. | `lnbits/settings.py:1414-1419`, `:57`, `:973-976` |

## 3. Main flows (short)

1. Receive: `POST /api/v1/payments` with an invoice key creates a pending invoice row (`lnbits/core/views/payment_api.py:287-334`). Backend settles it; `_update_incoming_payment_status` (`lnbits/core/services/payments.py:1551-1582`) takes a DB lock, sets success, and queues the invoice event and webhook (`lnbits/core/services/notifications.py:315-316`).
2. Send (external): admin key with `out: true` (`payment_api.py:287-334`) → `pay_invoice` → reserve → pending row → backend task → success/failed. A timeout returns the row as pending; the pending checker resolves it later.
3. Send (internal): same entry point; the receiver's row is flipped to success in the same call and the sender is charged immediately (`services/payments.py:856-927`).
4. Fiat: create fiat invoice (limits and fee wallet checked in `_check_fiat_invoice_limits`, `:1253-1294`), provider webhook (signature checked: Stripe `check_stripe_signature` `fiat_providers.py:69-107`, Revolut `:200-240`), then `check_fiat_status` credits the row.
5. Wallet share: invite (`services/wallets.py:39-76`) → accept creates mirror wallet (`:250-280`) → permissions checked per request via `has_permission` (`models/wallets.py:184-197`).
6. Delete: user soft-deletes own wallet (`wallet_api.py:227-238`); admin can soft-delete, undelete or hard-delete (`user_api.py:340-395`).

## 4. Ranked risks

Ranking uses: money lost or stuck, paid twice or wrong, data corrupted, unauthorised access. Confidence is how sure the code reading makes me; items marked "conditional" depend on deployment or on an external retry.

### R1. Wallets with balance can be soft-deleted and their keys stop working (high, money stuck)

- The user delete endpoint sets `deleted = true` with no balance check (`lnbits/core/views/wallet_api.py:227-238`).
- Soft-deleted wallets fail key lookup (`lnbits/core/crud/wallets.py:319-343` `deleted = false` at `:331`; base lookup `:346-362`, `:355`). Their balance drops out of the default wallet list (`lnbits/core/crud/wallets.py:217-243`).
- Recovery exists only for admins (`lnbits/core/views/user_api.py:340-343`, undelete).
- Admin delete-user (`lnbits/core/views/user_api.py:163-190`) soft-deletes every live wallet (`:183-185`) and then the account (`:187`), again with no balance check.
- Admin "second delete" hard-deletes the wallet row (`lnbits/core/views/user_api.py:392-394`, `lnbits/core/crud/wallets.py:124-131`). The `apipayments` rows of that wallet are not touched by that path, so the ledger is left orphaned.
- Impact: a user or an admin can make sats unreachable with one call. Fix direction: refuse delete when balance or pending outgoing is non-zero, and require explicit confirmation for admin hard delete.
- Confidence: high for the missing check (I read the full function bodies).

### R2. Long-lived bearer sessions with no revocation (high, unauthorised access)

- Access tokens default to 525,600 minutes, one year (`lnbits/settings.py:971`). Cookies get the same `max_age` (`lnbits/core/views/auth_api.py:238-251`, `:272-279`, `:724-741`).
- Password change (`lnbits/core/views/auth_api.py:520-551`) and password reset (`:553-591`) do not invalidate tokens already issued. I found no revocation list in these handlers. Logout only clears the cookie (`:257-285`).
- Credential changes are protected by a 120-second "fresh login" window (`lnbits/settings.py:980`, `_validate_auth_timeout` at `auth_api.py:855-857`), which helps against a stolen token changing the password, but not against the token being used for a year.
- Impact: a stolen token gives full wallet control (send, receive, key reveal) until expiry. Fix direction: shorter access tokens, refresh tokens, and a per-account token version bumped on password change.
- Confidence: high on the lifetime and the missing revocation in these handlers; I did not inspect the JWT helper for a hidden revocation check.

### R3. Stripe subscription webhook credits a new payment on every delivery, no dedupe (high, paid twice, conditional on retries)

- `_handle_stripe_subscription_invoice_paid` (`lnbits/core/views/callback_api.py:166-210`) calls `create_fiat_invoice` for each `invoice.paid` event. Each call creates a new internal row with a new payment hash (`lnbits/core/services/payments.py:172-248`, `create_wallet_invoice` → `create_invoice`).
- The Stripe invoice id is stored only in `extra.subscription.checking_id` (`callback_api.py:182-188`). Nothing looks an existing payment up by it before creating; the only lookups of subscription ids are the Revolut cycle path (`callback_api.py:415-420`) and the Stripe provider code (`lnbits/fiat/stripe.py:260`).
- Stripe re-sends on non-2xx or timeout. A failure after `create_fiat_invoice` (for example in `check_fiat_status`, which calls the provider) makes the retry create a second credited row.
- Impact: double credit of a subscription period. Fix direction: unique index on (provider, subscription invoice id) and a lookup before create.
- Confidence: medium (depends on the retry path, which I did not run).

### R4. Unauthenticated endpoint performs an LNURL-withdraw side effect (medium-high)

- `POST /api/v1/payments/{payment_request}/pay-with-nfc` has no auth dependency (`lnbits/core/views/payment_api.py:601-615`). The body carries the LNURL-withdraw (`lud17`) and the handler calls `perform_withdraw` (`:612`).
- `perform_withdraw` fetches the LNURL with `handle(lnurl)` before any callback check. The callback check (`check_callback_url`) runs only on the callback URL (`lnbits/core/services/lnurl.py:155-171`). The LNURL fetch is therefore an outbound request the caller chooses, and it can be aimed at internal hosts unless the LNURL library guards it (not verified).
- No wallet and no ledger row is involved, so nothing is recorded and no rate limit applies.
- Impact: anonymous outbound requests from the server, and anonymous use of any bearer LNURL-withdraw voucher through this server. Fix direction: require a wallet key, run the LNURL URL through the same private-IP guard as webhooks (`lnbits/core/services/lnurl.py:462-469`), and log.
- Confidence: high that there is no auth; medium on the SSRF reach.

### R5. Limit checks run outside the lock, so concurrent sends can beat the daily and time caps (medium-high)

- `_pay_from_wallet` runs `_check_wallet_for_payment` (which calls `check_wallet_limits`, `lnbits/core/services/payments.py:1176`) in its own connection block (`:1436-1459`).
- `_pay_invoice` takes the per-wallet lock later, in a second connection block (`:1461-1467`, lock `:830-834`). The debit row is inserted only inside the lock.
- Two concurrent requests can both see "today's spend is below the cap" and both proceed. The balance check itself is inside the lock (`:944-951`), so the overdraft protection holds; the rate and daily caps do not.
- Impact: `lnbits_wallet_limit_daily_max_withdraw` and `lnbits_wallet_limit_secs_between_trans` can be exceeded. Fix direction: move the limit checks inside the lock and the same transaction as the insert.
- Confidence: high (code shape is clear).

### R6. Overdraft protection depends on one process (medium, conditional)

- The per-wallet and global locks are in-process `asyncio.Lock` objects (`lnbits/core/services/payments.py:62-63`, `:830-834`). Balance check and insert are protected only inside one process (`:944-951`).
- No worker or replica setting was found in `lnbits.sh`, `Dockerfile` or `Makefile`, so the code is single-process by evidence today. Nothing in the code enforces it.
- Impact if scaled out: two workers can both pass the balance check and spend the same sats (double spend of balance). Fix direction: a DB-level check (`UPDATE ... WHERE balance >= x` or row lock) or a documented single-worker rule.
- Confidence: medium.

### R7. Wallet permission and key changes take effect late, through the auth cache (medium)

- Authenticated requests on invoice and base keys are cached per API key for `auth_authentication_cache_minutes`, default 10 (`lnbits/settings.py:981`, `lnbits/decorators.py:146-183`, `:162`, `:182-183`). The cached object includes the wallet (with `share_permissions`) and the key type.
- Key reset clears the cache (`lnbits/core/views/wallet_api.py:156-170`, `lnbits/core/crud/wallets.py:641-642`). Share removal clears the mirror through `force_delete_wallet` (`lnbits/core/services/wallets.py:118-160`, `lnbits/core/crud/wallets.py:124-131`).
- A permission downgrade does not clear the mirror's cache: `update_wallet_share_permissions` only calls `update_wallet` (`lnbits/core/services/wallets.py:90-116`, `lnbits/core/crud/wallets.py:71`).
- Impact: a member whose SEND or RECEIVE permission was reduced keeps it for up to 10 minutes on cached keys. Fix direction: clear the cache of all mirror wallets on permission change.
- Confidence: medium-high.

### R8. Fiat settlement has no lock, so webhook and poll can both settle one invoice (medium)

- `check_fiat_status` reads the in-memory row, checks `payment.success`, calls the provider, then writes with `update_payment` and queues the invoice event (`lnbits/core/services/fiat_providers.py:40-66`). No lock, no conditional update.
- The Lightning path avoids this with a DB-locked check (`lnbits/core/services/payments.py:1562-1567`). The fiat path does not.
- Two callers can both queue `internal_invoice_queue` for one invoice (`fiat_providers.py:60-66`). Extensions that act on that event can act twice. The balance stays single because the row is the same and the fee row is protected by its checking id (`fiat_providers.py:299-306`, errors swallowed at `:24-31`).
- Confidence: medium.

### R9. Expired incoming invoices are failed without asking the backend (medium)

- In `update_pending_payment`, an incoming payment past `expiry` is marked failed before any backend check (`lnbits/core/services/payments.py:459-462`). `check_pending_payments` uses the same path.
- A payer who paid just before expiry can end up failed locally. Recovery depends on the paid-invoice stream still reporting it (`update_invoice_from_paid_invoices_stream`, `:1344-1365`), which will flip the row back to success only if the backend emits the event.
- Impact: funds received but not credited, until a stream event. Fix direction: query the backend status first for expired incoming rows, fail only on backend "unpaid".
- Confidence: medium.

### R10. Full-row writes can revert newer state (medium, data corruption)

- `update_payment` writes the whole `Payment` object, keyed by wallet and checking id (`lnbits/core/crud/payments.py:308-322`).
- The label handler loads the payment, then writes it back (`lnbits/core/views/payment_api.py:339-378`, write near the end). A settlement that lands between load and write is overwritten with the old status and fee. Same pattern in `change_payment_status` and in the fiat path.
- Impact: an incoming credit can revert to pending (balance drops until a re-check, which then re-queues the event), or a fee can be reset. Fix direction: column-level updates (`SET labels = ...`) or optimistic version checks.
- Confidence: medium.

### R11. Internal invoice can be settled from two payers (medium-low, paid twice)

- `_pay_internal_invoice` checks the invoice (`check_internal`, `lnbits/core/services/payments.py:867-869`), inserts the payer's row (`:902-907`), and marks the receiver's row success (`:912-913`). The check and the mark are not atomic.
- The uniqueness of `internal_<hash>` is enforced by an application read before insert (`lnbits/core/crud/payments.py:259-263`), not by a DB constraint. The original table constraint is per wallet (`lnbits/core/migrations.py:51-59`).
- Two payers in two wallets can both pass the check. The receiver is credited once, the second payer is debited for nothing.
- Impact: paid twice (sender side loss). Fix direction: unique index on `checking_id` plus an insert that fails on conflict.
- Confidence: medium-low (needs interleaving); the missing DB constraint is high-confidence.

### R12. Fee reserved at send, service fee recomputed at settlement, no balance guard (medium-low)

- At send, the reserve includes the service fee computed from the current settings (`lnbits/core/services/payments.py:941-964`). At settlement the fee is recomputed from settings and added to the actual routing fee (`:1083-1085`), with no check that the total fits the reserve or that the balance stays non-negative (`update_payment_success_status`, `:1071-1099`).
- The code comment on the reserve (`lnbits/settings.py:392-393`) says the same value must be used for balance check and funding source. The service fee is not covered by that.
- Impact: if the operator raises the service fee while payments are pending, balances can go negative silently. Fix direction: store the reserved service fee on the row and reuse it.
- Confidence: medium-low.

### R13. Payment timeout may cancel an in-flight backend call (medium-low)

- `_pay_external_invoice` wraps the backend task in `asyncio.wait_for(task.task, timeout=wait_time)` (`lnbits/core/services/payments.py:994-1001`). In asyncio, a timeout cancels the awaited task, so the funding-source call can be cancelled mid-flight. The row stays pending with the reserve held (`:1000-1001`), and only the later pending check (`check_pending_payments`, `:475-519`, 15-day window and 1000-row cap at `:482` and `:491`) resolves it.
- Confidence: medium-low (depends on how `task_manager` wraps the task; I did not read it).

### R14. Any admin can impersonate any non-admin user (medium-low, by design, but wide)

- `impersonate_user` requires only `check_admin` (`lnbits/core/views/auth_api.py:203-207`). It blocks self and admin targets (`:213-217`). It returns a cookie-based session as the target with the same 1-year lifetime (`:238-251`). The impersonated session then reads that user's wallets with keys (`copy_with_keys`, `lnbits/core/models/wallets.py:149-155`).
- Impact: any admin account can act as any user. Fix direction: super user only, audit logging, shorter lifetime.
- Confidence: high on the code; whether it is intended is a product call.

### R15. Super user can mark an external payment as paid with an operator-given fee (low)

- `change_payment_status` (`lnbits/core/services/payments.py:1019-1068`) trusts `fee_msat` and `preimage` from the super user. It checks the preimage hash (`:1041-1047`) and that the balance stays non-negative (`:1056-1057`). Fee is operator-provided with no ceiling.
- Impact: ledger edits by the super user only. Low risk, but it is a manual override of the fee rule.

### R16. Other low items

- User-id-only auth (off by default, `lnbits/settings.py:973-976`): if enabled, the user UUID is a bearer credential for passwordless accounts (`lnbits/decorators.py`, `_check_account_exists` `usr` branch, and `check_passwordless_account`). Anonymous creation depends on it (`lnbits/core/views/api.py:82-101`, `lnbits/settings.py:1414-1419`).
- Reset key is valid for the 120-second window and is not single-use (`lnbits/core/views/auth_api.py:553-591`, `lnbits/settings.py:980`).
- Admin credit/debit (`update_wallet_balance`, `lnbits/core/services/payments.py:567-632`) works on a caller-supplied wallet object, outside the payment lock.
- Webhook dispatch to merchant URLs is protected by a private-IP switch that is off by default (`lnbits/settings.py:480`, `lnbits/core/services/notifications.py:508-510`) and by the URL check at create time (`lnbits/core/services/payments.py:259-260`, `lnbits/helpers.py:256`, body not read).

## 5. What is working well (evidence)

- Balance and fee checks run under a lock for each paying wallet (`lnbits/core/services/payments.py:830-834`, `:944-951`).
- Fee rows are idempotent by checking id (`:1227-1232`, `fiat_providers.py:299-306`).
- Pending payments are resolved from the backend, not trusted from the caller (`check_payment_status`, `:755-773`).
- Webhook signatures are checked with timestamp tolerance and constant-time compare for Stripe and Revolut (`lnbits/core/services/fiat_providers.py:69-107`, `:200-240`).
- Login throttle (`lnbits/core/views/auth_api.py:91`, `:104-125`).
- Keys are masked in list responses unless the caller has write access (`lnbits/core/models/wallets.py:149-155`, `lnbits/core/views/api.py:101-106`).
- Preimage is exposed only to the wallet owner and only after success (`lnbits/core/views/payment_api.py` `api_payment`, the `paid` branch).
- Super-user-only routes for force-resend, manual status change, and key reset (`lnbits/core/views/payment_api.py:436`, `:466`).

## 6. Gaps and what I did not check

- The JWT helper and the token creation code (`_login_response`, `_auth_success_response`) for hidden revocation or token-version checks.
- `task_manager` wrapping and whether `wait_for` cancels the backend call (R13).
- The LNURL library's private-IP guard (R4).
- The `check_callback_url` body (`lnbits/helpers.py:256`).
- Multi-worker deployment docs were not read (the application's own docs folder was out of scope for this run).
- Fiat provider classes under `lnbits/fiat/`, and the WASM extension runtime.
- Whether `remove_deleted_wallets` (`lnbits/core/crud/wallets.py:150-151`) is scheduled; if it is, it hard-deletes soft-deleted wallets and leaves their rows (same orphan as R1).
- Migrations after `m002` were not checked for a constraint on `checking_id`.
