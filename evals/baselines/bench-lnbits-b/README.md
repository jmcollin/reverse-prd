# Reverse PRD: LNbits (wallet and accounts server)

Scope: reverse-engineered from the code at the repo root. Focus: money, ledger integrity, and access control. Evidence is `path:Lx-Ly`, repo-relative. Read-only pass; tests, extensions (`lnbits/wasm_ext`), on-chain and LNURL flows were not read in depth, and no runtime behaviour was checked.

## 1. Purpose

LNbits is a self-hosted Lightning wallet and accounts server. Users hold accounts (username/password, optional SSO, optional pubkey), own one or more wallets, and each wallet has an admin key (send and receive) and an invoice key (receive and read). Money is tracked as a ledger of payment rows, not as a stored balance. The funding source (LND, CLN, Breez, Phoenixd, a fake/void backend, and others) actually moves sats. Fiat providers (Stripe, PayPal, Square, Revolut) can fund invoices.

## 2. Users and roles

- Wallet holder: reads and pays through the wallet's keys, or through the account JWT.
  Key extraction: `lnbits/decorators.py:L96`; key type (admin vs invoice): `lnbits/decorators.py:L114`.
- Admin (`settings.lnbits_admin_users` or super user): may list and soft/hard delete wallets, read audit logs, manage fiat providers.
  `lnbits/decorators.py:L430-L445`, `lnbits/core/views/audit_api.py:L15`, `lnbits/core/views/user_api.py:L370-L395`.
- Super user: credit/debit balances, force-resend, change payment status, reset keys.
  `lnbits/decorators.py:L448`, `lnbits/core/views/user_api.py:L398-L402`, `lnbits/core/views/payment_api.py:L436`, `lnbits/core/views/payment_api.py:L466`.
- Anonymous: login, register, password reset, first install, fiat webhooks (signature-checked).

## 3. Business rules

1. Ledger. Balance is a SQL view summing `amount - ABS(fee)` over payments. Incoming counts only when `success`; outgoing counts when `pending` or `success`; deleted wallets and on-chain wallets are excluded. `lnbits/core/migrations.py:L941-L960`.
2. Outgoing reserve. External payments must cover amount plus `fee_reserve_total` before sending: fee reserve = max(min, percent of amount), plus service fee. `lnbits/core/services/payments.py:L941-L951`, `lnbits/core/services/payments.py:L522-L523`, `lnbits/settings.py:L385-L399`. Defaults: min 2000, percent 1.0 (`lnbits/settings.py:L385-L386`).
3. Fee settlement. On success the reserve is replaced by actual routing fee plus service fee. `lnbits/core/services/payments.py:L1071-L1088`. Service fee is credited to a configured wallet with a deterministic `service_fee_<hash>` id. `lnbits/core/services/payments.py:L1210-L1250`.
4. Internal transfers (same instance) settle immediately, with no routing reserve (`fee_reserve(internal=True)` returns 0, `lnbits/settings.py:L395-L396`), and the service fee is ignored for internal payments by default (`lnbits/settings.py:L388`). `lnbits/core/services/payments.py:L856-L927`.
5. Idempotency. Re-paying an already-successful invoice is refused; an external_id for offers is unique per wallet. `lnbits/core/services/payments.py:L88-L89`, `lnbits/core/services/payments.py:L1585-L1620`.
6. Force resend. Super user may re-send a pending outgoing BOLT11 payment without a new debit. `lnbits/core/views/payment_api.py:L436-L463`, `lnbits/core/services/payments.py:L943`.
7. Limits. Optional max balance per wallet, daily withdraw limit, time between transactions, server-wide "incoming only" mode. `lnbits/core/services/payments.py:L574-L620`, `lnbits/core/services/payments.py:L635-L700`, `lnbits/core/services/payments.py:L80-L81`.
8. Pending reconciliation. A background task polls pending payments from the last 15 days; expired incoming invoices are marked failed. `lnbits/core/services/payments.py:L475-L520`.
9. Fiat funding. Stripe, PayPal, Square and Revolut webhooks are signature-checked before any state change. Stripe status checks verify amount for checkout sessions and payment intents. `lnbits/core/views/callback_api.py:L37-L105`, `lnbits/core/services/fiat_providers.py:L69-L81`, `lnbits/fiat/stripe.py:L288-L317`.
10. Auth. Passwords are bcrypt (`lnbits/core/models/users.py:L6`). Login issues an HS256 JWT in a cookie (`lnbits/decorators.py:L398`, `lnbits/core/views/auth_api.py:L226`). Sensitive changes (password, pubkey) require a fresh token within `auth_credetials_update_threshold` = 120 s (`lnbits/core/views/auth_api.py:L855-L857`, `lnbits/settings.py:L980`). TOTP codes are compared in constant time and replay-protected by step (`lnbits/core/services/two_factor.py:L83-L84`).

## 4. Main flows

- Create invoice: `create_invoice` / `create_fiat_invoice` store a pending incoming row with bolt11 and hash; a funding-source listener or the pending poller flips it to success and queues notifications. `lnbits/core/services/payments.py:L251-L440`, `lnbits/core/services/payments.py:L1344-L1381`.
- Pay invoice: lock per wallet in process, load wallet, check internal first, else reserve, insert pending row, dispatch to funding source as a task, wait up to a timeout, otherwise return pending. `lnbits/core/services/payments.py:L824-L1005`.
- Response handling: failed sets FAILED, success settles, ambiguous stays pending. `lnbits/core/services/payments.py:L1494-L1548`.
- Manual status change (super user): only for outgoing lightning rows, balance re-checked. `lnbits/core/services/payments.py:L1019-L1068`.
- Auth: register (only if allowed), login, reset via encrypted reset key, first install, SSO. `lnbits/core/views/auth_api.py:L438-L500`, `lnbits/core/views/auth_api.py:L553-L590`, `lnbits/core/views/auth_api.py:L625-L662`.

## 5. Ranked risks

1. **Any admin can delete a wallet holding funds (money lost).** A non-super admin soft-deletes any wallet (only the super user's wallets are protected); a second call hard-deletes the row. No balance check. Deleted wallets drop out of the balances view, so the funds disappear from totals, and orphaned payment rows remain. Evidence: `lnbits/core/views/user_api.py:L370-L395`, `lnbits/core/crud/wallets.py:L104-L130`, `lnbits/core/migrations.py:L950`, `lnbits/decorators.py:L430-L439`.

2. **First install can be claimed by anyone who reaches the server.** When `first_install_token` is not configured, `/api/v1/auth/first_install` accepts any username and password and overwrites the super user's credentials. Only the `first_install` flag guards it. Evidence: `lnbits/core/views/auth_api.py:L625-L634`, `lnbits/core/views/auth_api.py:L645-L654`.

3. **Wallet admin keys can land in the audit log.** The key is accepted from the query string (`?api-key=`), and audit logging records query params by default. Default audit scope is 4xx/5xx responses, and only the super user id is redacted. Admins can read the audit API, so any admin can read a wallet admin key from a failed request and drain that wallet. Evidence: `lnbits/decorators.py:L96`, `lnbits/settings.py:L1048`, `lnbits/settings.py:L1063`, `lnbits/middleware.py:L190-L199`, `lnbits/core/views/audit_api.py:L15`.

4. **Pending payments older than 15 days are never reconciled (funds stuck).** Pending outgoing rows count as debits in the balance view, but the poller only looks back 15 days. Timed-out or ambiguous payments older than that stay pending forever, and the balance stays reduced. Evidence: `lnbits/core/services/payments.py:L490`, `lnbits/core/services/payments.py:L495-L505`, `lnbits/core/services/payments.py:L994-L1001`, `lnbits/core/migrations.py:L954`.

5. **Force resend pays again without a new debit.** With `force_resend`, `spent_amount_msat` is 0, so the amount is not checked against balance, and no new ledger row is reserved. The duplicate is prevented only by the node rejecting a repeated payment hash. Super-user only. Evidence: `lnbits/core/services/payments.py:L943-L951`, `lnbits/core/services/payments.py:L959-L962`, `lnbits/core/views/payment_api.py:L436-L463`.

6. **Overdraft under concurrency across processes.** The per-wallet lock is an in-process `asyncio.Lock`; with several worker processes it does not serialise payments. Balance is computed from rows, not a locked counter. The negative-path check in `update_wallet_balance` also reads a wallet object loaded earlier, with no lock. No `workers` setting was found in `lnbits.sh`, `Dockerfile`, `Makefile` or `lnbits/__main__.py`, so the risk depends on the deployment. Evidence: `lnbits/core/services/payments.py:L62-L63`, `lnbits/core/services/payments.py:L830-L836`, `lnbits/core/services/payments.py:L567-L583`, `lnbits/core/services/payments.py:L616-L620`, `lnbits/core/migrations.py:L941-L960`.

7. **Service fee dedupe is check-then-insert.** The guard is a read of `service_fee_<hash>` followed by a create, with no unique constraint on `checking_id` seen in the migrations (the only unique index is on lightning addresses). Racing successes (poller and explicit status lookup) can double-credit the fee wallet. Evidence: `lnbits/core/services/payments.py:L1226-L1250`, `lnbits/core/services/payments.py:L1089-L1090`, `lnbits/core/services/payments.py:L925`, `lnbits/core/migrations.py:L902-L903`.

8. **Manual status override takes caller-supplied fee and preimage.** The super-user PATCH sets an outgoing payment to success with `fee_msat` supplied by the caller. Only the negative-balance check bounds it. Errors here change the ledger permanently. Evidence: `lnbits/core/views/payment_api.py:L466-L478`, `lnbits/core/services/payments.py:L1048-L1057`, `lnbits/core/services/payments.py:L1060-L1065`.

9. **Password reset: replayable within 120 s, and sessions survive it.** The reset key is a stateless encrypted token with no single-use marker, valid within the 120 s window in both directions. Reset does not invalidate existing JWTs. Default JWT lifetime is 525600 minutes (one year). Evidence: `lnbits/core/views/auth_api.py:L553-L590`, `lnbits/core/views/auth_api.py:L855-L857`, `lnbits/settings.py:L971`, `lnbits/settings.py:L980`.

10. **No login rate limiting found.** Password checks at `lnbits/core/views/auth_api.py:L159`, `L318`, `L348`, `L363`, `L392` have no throttle or lockout in the code read; no limiter was found in `lnbits/decorators.py` or the auth views. Brute force on accounts is possible unless a reverse proxy throttles it. (Negative finding, from grep.)

11. **Stripe invoice (`in_`) amounts are not checked.** The amount check is skipped for `in_` ids (`verify_amount = False`). If such an id is ever used to credit an LNbits invoice, any paid amount is accepted. Evidence: `lnbits/fiat/stripe.py:L299-L305`, `lnbits/fiat/stripe.py:L311-L316`. Severity depends on whether `in_` ids reach crediting; not verified.

12. **Fee sign inconsistency between internal and external rows.** Internal payments store a positive fee (`abs(...)`), external rows store a negative fee. The ledger uses `ABS(fee)` so balances stay correct, but any code reading `fee` raw will get wrong numbers. Evidence: `lnbits/core/services/payments.py:L890-L891`, `lnbits/core/services/payments.py:L964`, `lnbits/core/migrations.py:L947`.

## 6. Controls observed (not risks)

- Webhook signatures verified before any state change (Stripe, PayPal via API, Square, Revolut). `lnbits/core/views/callback_api.py:L37-L105`.
- TOTP replay protection and constant-time compare. `lnbits/core/services/two_factor.py:L83-L84`.
- Internal payments are settled under a per-wallet lock with a re-check of invoice bolt11 and amount. `lnbits/core/services/payments.py:L874-L888`.
- Admin checks require credentials configured. `lnbits/decorators.py:L440-L443`.

## 7. Not covered

Tests, extensions, WASM runtime, on-chain wallets, LNURL withdraw/pay, SSO internals, and the `audit_http_request` method filter defaults (risk 3 assumes they admit a failed query-string request). No runtime verification was done.
