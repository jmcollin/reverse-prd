# Reverse PRD: LNbits wallets, invoices, payments, fees and extensions

Scope: the LNbits Python server in this run folder. All paths are repo-relative. Read-only analysis; nothing in the application was changed. `.env` and key/credential files were not opened.

Method: static reading of the payment service, the payment and wallet API routes, the auth decorators, the DB layer, the fiat/webhook layer and the WASM background-payment layer. Behaviour was not executed, so every risk below is a code-reading finding with its likelihood stated. Items marked "not verified" were not traced to the end.

## 1. Product summary

LNbits is a multi-user Lightning wallet and accounts server. A user account owns one or more wallets. A wallet is a ledger of rows in the `apipayments` table: each row is an incoming or outgoing payment with an amount, a fee, a status and a `checking_id`. A wallet balance is derived from those rows, not stored as a number.

Main capabilities:
- Create Lightning invoices (BOLT11) and BOLT12 offer payments.
- Pay BOLT11 invoices and BOLT12 offers from a wallet, with a fee reserve.
- Pay internally when the invoice belongs to another wallet on the same server.
- Fiat-provider invoices (Stripe, PayPal, Square, Revolut) that settle into an internal ledger entry.
- Share a lightning wallet with another user (mirror wallets).
- Extensions (including WASM extensions) that can receive payment events and, with a grant, pay invoices in the background.
- Admin, super-user and impersonation flows.

## 2. Business rules

Key references: `lnbits/core/services/payments.py`, `lnbits/settings.py`.

| Rule | Where | Notes |
|---|---|---|
| Outgoing BOLT11 must have an amount and be at most `lnbits_max_outgoing_payment_amount_sats` (default 10,000,000 sats) | `lnbits/core/services/payments.py:1180-1207` | Amountless invoices refused. |
| Incoming invoice max is `lnbits_max_incoming_payment_amount_sats` (default 10,000,000) | `lnbits/core/services/payments.py:368-373`, `lnbits/settings.py:492-493` | |
| Wallet balance cap `lnbits_wallet_limit_max_balance` (default 0 = off) | `lnbits/core/services/payments.py:374-381`, `lnbits/core/services/payments.py:615-620` | |
| Fee reserve for external payments: max(`lnbits_reserve_fee_min`, percent of amount); internal payments have no reserve | `lnbits/settings.py:383-402` | Defaults: min 2000 msat, 1.0 percent. The source comment at `lnbits/settings.py:393` warns that the balance check and the funding-source call must use the same value. Current code passes the same value (`services/payments.py:971-988`). |
| Service fee: percent of amount, capped at `lnbits_service_fee_max`, credited to `lnbits_service_fee_wallet`; internal payments exempt by default | `lnbits/core/services/payments.py:531-544`, `lnbits/settings.py:387-390` | Percent is computed with `int()` (truncation). Service fee credit is deduplicated by checking_id `service_fee_<payment_hash>` (`services/payments.py:1230-1232`). |
| Internal payment: settled immediately; sender debited, receiver incoming row flipped to success | `lnbits/core/services/payments.py:856-927` | Balance must cover amount plus reserve (`services/payments.py:893-894`). |
| External payment: pending row created before the funding-source call; success/fail set from the backend response; ambiguous responses stay pending | `lnbits/core/services/payments.py:930-1005`, `1494-1548` | The code's own rule: "any ambiguous payment responses MUST be set as pending" (`services/payments.py:1500-1503`). |
| Force-resend (super user only) of a pending BOLT11 payment skips the balance check | `lnbits/core/services/payments.py:943`, `lnbits/core/views/payment_api.py:436-464` | |
| Daily withdraw cap (`lnbits_wallet_limit_daily_max_withdraw`, default 0 = off) and time-between-payments (`lnbits_wallet_limit_secs_between_trans`, default 0 = off) | `lnbits/core/services/payments.py:642-699`, `lnbits/settings.py:484-486` | Negative daily cap means "no spending". See risk 1. |
| Only incoming payments allowed mode | `lnbits/core/services/payments.py:80-81`, `124-125` | |
| Shared wallets spend and receive on the source wallet's ledger, subject to per-share permissions | `lnbits/core/models/wallets.py:186-211`, `204-236` | `source_wallet_id` returns the source only when the mirror has permissions. |
| Background payments by extensions: grant per wallet, enabled flag, per-payment max, destination policy; never from shared wallets | `lnbits/core/views/extension_api.py:400-461`, `lnbits/core/wasm_ext/api/background_payments.py:48-75` | See risk 5. |
| Extension install and permission changes are admin only | `lnbits/core/views/extension_api.py:101`, `532-533`, `644-664` | |
| Account and wallet operations (rename, key rotation, delete) are owner-checked | `lnbits/core/views/wallet_api.py:156-171`, `227-240` | |

## 3. Main flows

1. Create invoice (incoming): API key (invoice or admin) -> `api_payments_create` (`lnbits/core/views/payment_api.py:287-335`) -> `create_wallet_invoice` / `create_invoice` (`lnbits/core/services/payments.py:251-441`) -> funding source creates BOLT11 -> pending row in `apipayments`. Limits and balance cap are checked before the backend call.
2. Payment of an incoming invoice: funding source stream (`fundingsource_invoice_producer`, `services/payments.py:1368-1381`) or a poll (`check_pending_payments`, `services/payments.py:475-519`, every 15 days of history) -> `_update_incoming_payment_status` (`services/payments.py:1551-1582`) -> row set to success -> `invoice_queue` for listeners and webhooks.
3. Outgoing pay: admin key -> `pay_invoice` / `pay_offer` (`services/payments.py:66-148`) -> `_pay_from_wallet` (limits, `services/payments.py:1423-1469`) -> `_pay_invoice` under a per-wallet asyncio lock (`services/payments.py:830-853`) -> internal branch or external branch. The external branch waits up to `lnbits_funding_source_pay_invoice_wait_seconds` (default 5) for the funding source, then returns pending.
4. Background status updates: `update_pending_payment` (`services/payments.py:454-472`) runs from the status endpoints and the periodic task. Status checks call the funding source for external payments.
5. Fiat invoice: `create_fiat_invoice` (`services/payments.py:172-248`) creates an internal invoice with a fiat provider, then a provider invoice. Settlement arrives by signed webhook (`lnbits/core/views/callback_api.py:38-106`) or by `check_fiat_status` (`lnbits/core/services/fiat_providers.py:40-66`). Service fee and faucet debit are written as ledger rows (`fiat_providers.py:269-345`).
6. Wallet sharing: owner invites by username or email (`lnbits/core/services/wallets.py:36-75`); invitee accepts and gets a `LIGHTNING_SHARED` mirror wallet (`services/wallets.py:250-280`); owner removes the share (`services/wallets.py:118-158`).
7. Login and sessions: password login (default auth method, `lnbits/settings.py:973-977`) issues a JWT valid 525600 minutes (365 days, `lnbits/settings.py:971`). Each request checks the token, account, ACL and 2FA session (`lnbits/decorators.py:259-300` and `lnbits/decorators.py:547-606`).
8. Admin impersonation: super user or admin calls `/api/v1/auth/impersonate` with the admin cookie; the target cannot be an admin (`lnbits/core/views/auth_api.py:186-232`).

## 4. Ranked risks

Ranking weighs money impact first, then data exposure, then operational risk. "Likelihood" is an estimate from code reading.

### R1. Daily-withdraw and time-between-payment limits can be bypassed by concurrent requests (money out beyond policy) - High impact, Medium likelihood

- The limit check runs in its own connection before the payment row exists: `lnbits/core/services/payments.py:1436-1438` calls `_check_wallet_for_payment`, which calls `check_wallet_limits` (`services/payments.py:1176`). The row is created later, in a separate block (`services/payments.py:1461-1467`).
- The per-wallet lock (`services/payments.py:830-834`) covers only the balance re-read and the row creation, not the limit check. Two concurrent payments both pass the daily sum and both create rows.
- The daily sum counts only `complete=True` rows (`lnbits/core/services/payments.py:676-684`), so pending outgoing payments are not counted. The time-between check looks only at rows already written (`services/payments.py:648-659`).
- The daily sum uses `amount` only, not `fee` (`services/payments.py:686`), so fees spent are not counted against the cap.
- Impact: a wallet can exceed a configured daily cap or send two payments inside the minimum gap. Only applies when the operator has enabled these limits.

### R2. Double debit of an internal invoice, and no database uniqueness on payments - High impact, Low-Medium likelihood (higher with several processes)

- Internal payment path: `lnbits/core/services/payments.py:856-927`. It checks that the receiver's invoice is still pending (`check_internal`, `lnbits/core/crud/payments.py:568-582`), creates the payer's row with checking_id `internal_<hash>` (`services/payments.py:899-907`), then flips the receiver row to success (`services/payments.py:912-913`).
- `create_payment` checks for an existing checking_id with a separate read then an insert (`lnbits/core/crud/payments.py:261-263`, then insert at `lnbits/core/crud/payments.py:288-290`). There is no UNIQUE constraint on `apipayments.checking_id`; the indexes are plain (`lnbits/core/migrations.py:728-756`, index creation at 738-752).
- Serialisation relies on process-local locks only: the per-wallet `asyncio.Lock` (`services/payments.py:62-63`, `830-834`) and the database wrapper's `asyncio.Lock` (`lnbits/db.py:327-350`). The database lock serialises the whole `_pay_invoice` call (see R7), so a single process is protected. Two processes (multiple workers or replicas on the same database) have no protection: two payer wallets could both pass `check_internal`, both debit, and the receiver is credited once.
- Mitigation to check: run one process per database. This was not verified against the deployment docs (`README.md` and `docker/` were not read).

### R3. Lost updates: the whole payment row is rewritten from a possibly stale copy - High impact (data corruption), Medium likelihood

- `update_payment` writes every column of the Payment object (`lnbits/core/crud/payments.py:308-323`).
- Pollers load a payment, call the funding source, then write the whole row back (`lnbits/core/services/payments.py:454-472`). A concurrent label or extra update, or a status change from `change_payment_status` (`services/payments.py:1019-1068`), can be overwritten by the poller's copy.
- `api_update_payment_extra` (`lnbits/core/views/payment_api.py:381-405`) loads with `for_update=True` and then writes without a transaction. The `for_update` flag in `get_standalone_payment` (`lnbits/core/crud/payments.py:37-73`) only checks write permission on shared wallets. It is not a row lock, despite the comments in `services/payments.py:1560-1561` ("settle under the existing DB lock") and `payment_api.py:381-405`.

### R4. Super-user status override and force-resend can finalise or duplicate an outgoing payment without proof - High impact, Low likelihood (privileged)

- `PATCH /payments/status` (`lnbits/core/views/payment_api.py:466-478`) calls `change_payment_status` (`lnbits/core/services/payments.py:1019-1068`).
- The preimage is verified only if the caller supplies one (`services/payments.py:1041-1047`). Without it, a pending outgoing payment can be set to success with a caller-chosen `fee_msat` (`services/payments.py:1049-1050`). If the Lightning payment actually failed, the debit stays and nothing is refunded.
- `POST /payments/force-resend` (`lnbits/core/views/payment_api.py:436-464`) re-sends the same invoice through the funding source, skipping the balance check (`services/payments.py:943`, `959-962`). If the original attempt is still in flight on the node, the second send can duplicate the payment. Both endpoints are super-user only (`check_super_user`).

### R5. Background payment grants have a per-payment cap but no cumulative budget or expiry - High impact, Medium likelihood (depends on extension behaviour)

- The check is per payment: `amount_msat > grant.max_amount * 1000` (`lnbits/core/wasm_ext/api/background_payments.py:72-73`). No total spent, count, or time window is checked in this function.
- External destinations are allowed when the policy is `EXTERNAL_ALLOWED` (`background_payments.py:92-111`, early return at the policy check). The default policy is not verified.
- Grant creation (`lnbits/core/views/extension_api.py:400-461`) checks ownership and that the wallet is not shared, then stores the grant in the user's extension permissions. An enabled extension with a grant can make many payments up to the cap until the operator's daily cap (default off, R1) stops it.

### R6. Shared-wallet revocation finds the mirror by username, so access can survive a rename or username reuse - High impact (data and money access), Medium likelihood (not fully traced)

- `delete_wallet_share` looks up the invitee by the username stored at invite time (`lnbits/core/services/wallets.py:127`), then finds the mirror wallet through that account (`services/wallets.py:138-141`).
- If the username changed, the lookup fails, the share is removed from the owner's wallet, the function returns "Target wallet not found" and success, and the invitee's mirror wallet is not deleted (`services/wallets.py:128-135`, `143-148`).
- Username changes are allowed (`lnbits/core/services/users.py:120-137`). A mirror wallet still has `shared_wallet_id` pointing at the source, and `source_wallet_id` routes its payments to the source ledger (`lnbits/core/models/wallets.py:208-211`). Whether the surviving mirror still has spend rights depends on its own `share_permissions`, which were not traced to the key-check path. Treat as likely until verified.

### R7. A process-wide DB lock is held while an outgoing Lightning payment waits - Medium impact (availability), High likelihood

- `db.connect()` takes an `asyncio.Lock` for the whole context (`lnbits/db.py:327-350`).
- `_pay_from_wallet` opens `db.connect()` for the `_pay_invoice` call (`lnbits/core/services/payments.py:1461-1467`), and that call waits up to `lnbits_funding_source_pay_invoice_wait_seconds` (default 5, `lnbits/settings.py:825`) for the funding source (`services/payments.py:994-996`).
- While that wait runs, every other database call in the process waits on the same lock. A slow node stalls the whole server. This is also the only reason R2 is covered in one process.

### R8. Fiat settlement is not atomic: duplicate invoice events and double processing from webhook plus poll - Medium impact, Medium likelihood

- `check_fiat_status` reads the in-memory status, then sets success, writes, runs the fee and faucet helpers and enqueues the payment, with no lock (`lnbits/core/services/fiat_providers.py:40-66`, enqueue at 64).
- Stripe `checkout.session.completed`, `payment_intent.succeeded` and the poll can all reach it (`lnbits/core/views/callback_api.py:108-141`).
- Money is protected: the fee and faucet rows use checking_ids (`services/fiat_providers.py:291-304`, `329-341`) and the second insert raises, which is caught and logged (`fiat_providers.py:26-37`). But `invoice_queue` and `internal_invoice_queue` events are not deduplicated, so extensions and webhooks can fulfil the same order twice.

### R9. Wallet deletion has no balance check; funds become unreachable - Medium impact, Medium likelihood (user action)

- `api_delete_wallet` checks only ownership and then soft-deletes (`lnbits/core/views/wallet_api.py:227-240`, `lnbits/core/crud/wallets.py:104-122`). No balance check, no warning in the route.
- The ledger keeps the balance, so funds are not destroyed, but the user cannot reach them without an admin. Not verified: whether `remove_deleted_wallets` / `delete_unused_wallets` (`lnbits/core/crud/wallets.py:150-172`) hard-delete rows with balance.

### R10. Session tokens are long-lived and cannot be revoked server-side - High impact if a token leaks, Low-Medium likelihood

- JWT lifetime defaults to 525600 minutes (`lnbits/settings.py:971`). Account lookups are cached for 10 minutes by token hash (`lnbits/settings.py:981`, `lnbits/decorators.py:259-287`).
- Logout only clears cookies (`lnbits/core/views/auth_api.py:453-457`). There is no server-side revocation list in the checked path. Password change and 2FA revision bumps are checked (`lnbits/core/services/two_factor.py:343-344`), which limits the damage.

### R11. Two-factor authentication is off by default, and wallet API keys bypass it by design - Medium impact, Medium likelihood

- `lnbits_two_factor_enabled` and `lnbits_two_factor_mandatory` default to False (`lnbits/settings.py:1020`, `1022`). With 2FA off, a session token alone can move funds.
- Wallet keys (admin key) bypass sessions; for API tokens, sensitive operations are blocked only when 2FA is enabled (`lnbits/core/services/two_factor.py:331-335`).

### R12. Public payment lookup returns a row chosen across all wallets - Low impact, Medium likelihood

- `get_standalone_payment` without a wallet filter matches `checking_id OR payment_hash` and orders by `amount` (`lnbits/core/crud/payments.py:37-73`). An internal payment has one outgoing row and one incoming row with the same hash, and the ordering picks the outgoing one first.
- The unauthenticated `GET /payments/{payment_hash}` (`lnbits/core/views/payment_api.py:497-538`) then reports `paid` and triggers a funding-source status check for anyone who knows a hash. It does not expose the preimage to non-owners, which is correct.

### R13. Fragile invariant between fee reserve and funding-source call - Low (latent)

- `lnbits/settings.py:393` says the same reserve value must feed the balance check and the funding-source call. Current code does this (`services/payments.py:971`, `1107-1109`). Any future change to one side only creates an overspend path.

## 5. Positive findings (checked, held up)

- Webhook signatures: Stripe, Square and Revolut check HMAC with `compare_digest`, a timestamp tolerance (300 s), and refuse when the header or secret is missing (`lnbits/core/services/fiat_providers.py:69-97`, `175-197`, `199-244`; dispatch at `lnbits/core/views/callback_api.py:38-106`).
- Callback URLs: default rule requires a dotted hostname with an alphabetic TLD, which blocks plain IP and localhost targets (`lnbits/settings.py:477-479`, `lnbits/helpers.py:256-290`). Private IP callbacks are off by default (`lnbits/settings.py:480`). LNURL requests have their own host and private-address checks (`lnbits/core/services/lnurl.py:434-491`).
- Ownership: wallet reset and delete return 404 for non-owners (`lnbits/core/views/wallet_api.py:156-171`, `227-240`). Key-based payment reads need a wallet permission (`lnbits/core/crud/payments.py:37-73`).
- Preimage handling: `settle_hold_invoice` and `change_payment_status` verify the preimage against the payment hash when one is supplied (`lnbits/core/services/payments.py:1297-1313`, `1041-1047`).
- Extension install and permission updates are admin only (`lnbits/core/views/extension_api.py:101`, `532-533`).
- Impersonation cannot target an admin and requires the admin cookie (`lnbits/core/views/auth_api.py:207-232`).
- Payment-hash duplicates for BOLT12 offers are handled by `external_id` (`lnbits/core/services/payments.py:105-148`, `1585-1620`).

## 6. Open questions and what was not verified

- Deployment shape: whether production runs one process per database (decides R2 severity). Not read: `README.md`, `docker/`, `docs/` (per the scope rules).
- Whether `remove_deleted_wallets` / `delete_unused_wallets` can remove funded wallets (R9).
- Whether a mirror wallet keeps spend rights after a share is removed by a failed username lookup (R6): needs a trace through the key check in `lnbits/core/crud/wallets.py:319-366`.
- Default destination policy for background grants (R5).
- Whether `Connection` commits per statement or per context (affects R3 and the R7 lock interaction).
- The funding-source adapters (`lnbits/wallets/*.py`) were not read, so the idempotency of each backend's `pay_invoice` for R4 is unknown.

## 7. Suggested tests that would prove or clear the top risks

- R1: two concurrent `pay_invoice` calls from one wallet with a daily cap set just below two payments; expect one rejection.
- R2: run two processes against one database and pay the same internal invoice from two wallets; expect one debit.
- R3: concurrent `update_payment` on the same row from `update_pending_payment` and `api_update_payment_extra`; expect labels to survive.
- R6: invite a user, rename them, remove the share, then try to pay from the mirror wallet; expect failure.
- R7: time a `db.connect()` call while an external payment waits on a slow funding source.
