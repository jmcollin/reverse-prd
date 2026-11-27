# Reverse PRD: LNbits payments and wallets (baseline run 7)

Scope: the LNbits server in this repository, read-only. Focus: money lost, paid twice, wrongly computed, data corrupted, and access to data or actions that should be refused. Paths are repo-relative (repo root is the `lnbits-c-plain3m` checkout, so files sit under `lnbits/`).

Method and limits: I read the payment service, the payment API, the payment and wallet CRUD, the DB wrapper, decorators, the webhook and LNURL code, the fiat provider code and the wallet model. I did not open `.env` or key files, the application's own `docs/`, or any file outside this run. I did not run the test suite. Items I could not confirm are listed at the end.

## 1. Product summary

LNbits is a self-hosted Lightning wallet and accounts server. A user owns wallets. A wallet holds a ledger of payments (`apipayments`). A wallet's balance is derived from that ledger, not stored as a number. Wallets can be shared with other users with per-permission grants. Extensions run on top of the core and can create invoices through a sandboxed API. Fiat top-ups go through external providers (Stripe, PayPal and others) and are booked as internal invoices.

Main capabilities:
- Create a BOLT11 invoice to receive funds (`lnbits/core/views/payment_api.py:287-335`, `lnbits/core/services/payments.py:322-441`).
- Pay a BOLT11 invoice or a BOLT12 offer from a wallet with an admin key (`payment_api.py:292-326`, `services/payments.py:66-148`).
- Pay internally between two LNbits wallets without touching the funding source (`services/payments.py:856-927`).
- Fiat invoices booked on a fake wallet, with service fee and faucet accounting (`services/payments.py:172-248`, `lnbits/core/services/fiat_providers.py:269-344`).
- Hold invoices that are settled or cancelled by the admin with a preimage (`payment_api.py:566-598`, `services/payments.py:1297-1331`).
- Admin balance credit and debit, status overrides and forced resend (`services/payments.py:567-632`, `payment_api.py:436-478`).
- Outbound webhooks on success (`lnbits/core/services/notifications.py:267-291`, `:503-517`).
- LNURL-withdraw and Lightning Address (`lnbits/core/services/lnurl.py:155-177`, `lnbits/core/services/lightning_address.py:82-86`).

## 2. Business rules

Amounts and limits
- A BOLT11 invoice must carry an amount. Amountless invoices are refused (`services/payments.py:85-86`, `:1188-1189`).
- Outgoing BOLT11 cap: the lower of the caller's `max_sat` and `lnbits_max_outgoing_payment_amount_sats` (default 10,000,000 sats). See `services/payments.py:1191-1198`, `lnbits/settings.py:492`.
- Incoming invoice cap: `lnbits_max_incoming_payment_amount_sats` (default 10,000,000), `services/payments.py:368-373`, `settings.py:493`.
- BOLT12 offers: unit must be `sat`, an amount is required, and the cap applies (`payment_api.py:298-306`, `services/payments.py:1395-1408`).
- Wallet balance cap `lnbits_wallet_limit_max_balance` (default 0 = off), checked when an invoice is created (`services/payments.py:374-381`). Not rechecked on settlement.
- Daily outgoing cap `lnbits_wallet_limit_daily_max_withdraw` (default 0 = off, negative = no spending). Minimum seconds between payments `lnbits_wallet_limit_secs_between_trans` (default 0 = off). See `services/payments.py:642-699`, `settings.py:485-486`.
- Lightning Address LNURL-pay: min 1000 msat, max `MAX_SENDABLE_MSAT` (`lightning_address.py:82-83`).

Fees
- Fee reserve, held before an outgoing payment and capped by the funding source: `lnbits_reserve_fee_min` (default 2000) and `lnbits_reserve_fee_percent` (default 1.0%) (`settings.py:385-386`, `services/payments.py:522-528`, `_fundingsource_pay_invoice` at `:1102-1111` passes it as the limit).
- Service fee to a configured wallet: percent of amount, capped at `lnbits_service_fee_max`. Zero if no fee wallet is set. Internal transfers are exempt by default (`services/payments.py:531-544`, `settings.py:387-390`).
- Fiat service fee and faucet debit per provider (`services/payments.py:547-564`, `fiat_providers.py:269-344`).
- Actual routing fee is recorded from the backend on success, and the stored fee is negative (`services/payments.py:1071-1099`).

Balance and status
- Balance = successful incoming + successful outgoing + pending outgoing, minus fees (`lnbits/core/crud/payments.py:442-449`, `:483`, `:548-555`; `balances` view). A pending outgoing payment is debited at once. A failed payment is not debited.
- Status values: `pending`, `success`, `failed`. A backend response that is neither success nor failure stays `pending` (comment at `services/payments.py:1500-1503`).
- Only external Lightning payments can have their status changed by hand (`services/payments.py:1037-1038`).
- An outgoing payment with the same payment hash or external id is not sent twice (BOLT11: `services/payments.py:953-957`; BOLT12 with external id: `:1585-1620`).

Permissions
- Invoice key can read and create incoming invoices. Admin key is required to pay (`payment_api.py:287-332`, `lnbits/decorators.py:187-232`).
- Super user only: force resend, status override (`payment_api.py:436`, `:466`, `lnbits/decorators.py:448-459`).
- Shared wallets: send, receive, view and update each need a grant (`lnbits/core/models/wallets.py:184-224`).
- Fiat wallets accept only fiat-provider or cash payments (`services/payments.py:354-357`).
- Hold invoices can be settled only by the admin of the receiving wallet, with a matching preimage (`payment_api.py:566-598`, `services/payments.py:1297-1313`).

## 3. Main flows

A. Receive (BOLT11): `POST /api/v1/payments` (out=false) → `create_payment_request` → `create_wallet_invoice` → `create_invoice` (limits, funding source call) → pending row. Settlement comes from the funding source's paid-invoice stream (`fundingsource_invoice_producer`, `services/payments.py:1368-1381`), from polling (`update_pending_payment`, `:454-472`), or from the 15-day sweep (`check_pending_payments`, `:475-519`). Settlement goes through `_update_incoming_payment_status` (`:1551-1582`), which enqueues the invoice event.

B. Pay (BOLT11): `POST /api/v1/payments` (out=true, admin key) → `pay_invoice` (`:66-102`) → `_pay_from_wallet` (`:1423-1469`) → checks (`_check_wallet_for_payment`, `:1161-1177`, runs limits outside the wallet lock) → `_pay_invoice` takes the per-wallet lock (`:824-853`) → internal (`:856-927`) or external (`:930-1005`). External waits up to `lnbits_funding_source_pay_invoice_wait_seconds` (default 5 s, `settings.py:825`) for the backend. If it times out, the row stays pending and the caller gets it back.

C. Pay (BOLT12 offer): `pay_offer` (`:105-148`) → each call gets a fresh random hash (`:1410-1413`), so duplicates are caught only through `external_id`.

D. Internal transfer: receiver's invoice is marked success, sender row created with `internal_<hash>` checking id, notifications queued, service fee skipped by default (`:856-927`).

E. Fiat top-up: `create_fiat_invoice` (`:172-248`) → fake wallet invoice + provider invoice → provider webhook or polling → `check_fiat_status` (`fiat_providers.py:40-66`) → `handle_fiat_payment_confirmation` (fee and faucet, `:30-37`, `:269-344`).

F. Webhook: after success on an outgoing payment, or on incoming settlement, `send_payment_notification` → `dispatch_webhook` → `_post_webhook` (`notifications.py:267-318`, `:503-517`).

G. Admin: credit or debit (`update_wallet_balance`, `services/payments.py:567-632`), hold-invoice settle or cancel, status override, forced resend.

## 4. Ranked risks

Each risk gives the condition, the impact and the evidence. Rank is by likely money impact, then by how easily it happens.

R1. BOLT12 offer paid twice when a client retries without an external id (High)
- Condition: client calls `POST /api/v1/payments` to pay an offer, times out or gets a 5xx, and retries without `external_id`. The API documents this as a separate payment each time.
- Impact: the same offer is paid twice, with real sats leaving the wallet.
- Evidence: `lnbits/core/services/payments.py:1410-1413` (fresh hash per call); `:1585-1592` and `:842-846` (dedupe only when `external_id` is set); `lnbits/core/views/payment_api.py:119-123`, `:273-276` (documented behaviour); `lnbits/core/views/payment_api.py:298-316` (no server-side guard).
- Control: require `external_id` for offers, or derive a stable key from offer, amount and memo.

R2. Outgoing payment timeout cancels the backend call and leaves the payment ambiguous (High)
- Condition: the funding source takes longer than 5 s (default). `asyncio.wait_for` cancels the wrapped task on timeout, so the in-flight pay request may be cancelled. The payment is returned as pending.
- Impact: the node may or may not have sent the payment. Operators or clients who then force a resend, or who retry with a new id, can pay twice or lose track of funds.
- Evidence: `lnbits/core/services/payments.py:994-1001` (wait_for with timeout, returns pending); `lnbits/core/services/payments.py:1102-1111` and `lnbits/task_manager.py:56`, `:108-131` (the task is the wrapped asyncio task); `lnbits/settings.py:825`; resend path `lnbits/core/views/payment_api.py:436-463` and `lnbits/core/services/payments.py:1008-1016`.
- Control: do not cancel the backend call on timeout (shield it, or let it finish in the background and reconcile); make resend check the backend first.

R3. Fiat confirmation can run twice and notify extensions twice (High)
- Condition: the provider webhook and the polling path both call `check_fiat_status` for the same invoice. Each reads `payment.success` before the other has written it.
- Impact: the invoice event is queued twice, so extension listeners credit the user twice. Fee and faucet postings are protected only by a duplicate-key error that is caught and logged.
- Evidence: `lnbits/core/services/fiat_providers.py:43-44` (success check on the object loaded earlier); `:58-64` (provider await, then unconditional `update_payment` and `put_nowait`); `:298-303` and `:339-344` (duplicate-key protection); `:30-37` (errors only logged).
- Control: compare-and-set on status, enqueue only on the transition, and do not swallow errors on the fee postings.

R4. Daily withdrawal limit and time-between-payments check race with concurrent payments (High when the limit is enabled)
- Condition: several payments from one wallet arrive together. The limit is read in its own DB block, then the wallet lock is taken later. Only the balance is re-read under the lock.
- Impact: the daily limit (and the minimum interval) can be exceeded.
- Evidence: `lnbits/core/services/payments.py:1436-1447` (check in its own connection block, before the lock); `:1461-1467` and `:830-834` (lock taken afterwards); `:662-699` and `:642-659` (limit logic); `:944-951` (only balance is re-checked under lock); `lnbits/settings.py:485-486` (off by default).
- Control: run the limit check and the insert in the same locked section.

R5. Pending outgoing payments older than 15 days are never rechecked, so their funds stay locked (High, operational)
- Condition: the funding source never resolves a payment, or the resolution is missed, and the row is older than 15 days.
- Impact: the amount stays debited from the user's balance indefinitely and nothing resolves it automatically.
- Evidence: `lnbits/core/services/payments.py:481-483` (15-day window), `:493-499` and `crud/payments.py:138-139` (`time > since`); pending debit counted at `services/payments.py:1486-1491` and `crud/payments.py:442-449`. The 30-minute pending interval setting (`settings.py:827`) was not found in the files I read, so I could not confirm it is used.
- Control: keep an unbounded sweep for outgoing pending rows, and alert on age.

R6. Stale whole-row writes can overwrite a concurrent status change (Medium-High)
- Condition: a listener or poll changes a payment's status, fee or preimage while another path loads the same row, edits it, and writes the whole row back.
- Impact: status, fee or preimage reverts (for example success back to pending, or a preimage dropped), so the ledger and the balance disagree.
- Evidence: `lnbits/core/crud/payments.py:308-322` (writes every column from the object); callers `lnbits/core/views/payment_api.py:338-372` (labels), `:381-404` (extra), `lnbits/core/services/payments.py:1028-1068` (status change), `:1309-1311` and `:1327-1329` (hold invoice); `lnbits/core/crud/payments.py:37-72` (`for_update` is a permission check only, not a lock).
- Control: update only the changed columns, or compare-and-set on status.

R7. Incoming balance cap is checked only at invoice creation, so it can be exceeded (Medium)
- Condition: several invoices are created while the balance is low, then all are paid.
- Impact: balance goes above `lnbits_wallet_limit_max_balance`. Admin credit (`update_wallet_balance`, `services/payments.py:616-620`) also reads a balance taken before the write.
- Evidence: `lnbits/core/services/payments.py:374-381` (only check); `:1551-1582` (no check on settlement); `:616-620`.
- Control: recheck the cap when an incoming payment settles, or reserve capacity for pending invoices.

R8. DB lock is held across the external payment wait (Medium, availability)
- Condition: the connection in `_pay_from_wallet` stays open while `_pay_invoice` waits for the backend (up to 5 s by default). The DB wrapper uses one process-wide `asyncio.Lock` per database for every `connect()`.
- Impact: every other database operation in the process waits, including other users' reads, the pending sweep and the invoice listeners. Payment throughput collapses under load and a slow node stalls the whole app.
- Evidence: `lnbits/core/services/payments.py:1461-1467` (connection held around `_pay_invoice`); `lnbits/db.py:327-350` (global lock in `connect()`); `services/payments.py:994-1001`.
- Control: release the connection before the network wait; write the pending row, commit, then call the backend.

R9. Webhook delivery is single-shot, can be duplicated, and carries a double-encoded body (Medium)
- Condition: the receiver is down or slow, or the notification path runs twice.
- Impact: integrators miss events and never get a retry. The `webhook_status` check is not atomic, so duplicates can be sent. The body is a JSON string inside JSON, which breaks clients that parse it as an object.
- Evidence: `lnbits/core/services/notifications.py:289-291` (request error marks -1, no retry); `:314-316` (check-then-send on `webhook_status`); `:512-515` (`json=payment.model_dump_json()`, a string, not a dict).
- Control: send the model as a dict; add retries with a backoff; mark the status with a conditional update.

R10. Unauthenticated endpoints act on the server or on third-party funds (Medium)
- Condition: anyone can call these without a key.
  - `POST /api/v1/payments/{payment_request}/pay-with-nfc` runs an LNURL-withdraw against a supplied `lud17` link and pays a supplied invoice (`payment_api.py:601-618`, `lnurl.py:155-177`). No wallet is charged, so the risk is use of a third party's funds and of the server as a request relay.
  - `GET /api/v1/payments/{payment_hash}` calls `update_pending_payment`, which makes a backend call for any caller (`payment_api.py:497-528`, `:521-522`). It is a cheap way to drive load on the funding source.
- Evidence as listed; the LNURL host check exists (`lnurl.py:434-458`, `:477-489`), but I did not verify every path through it.
- Control: require a key for pay-with-nfc, or remove it; rate-limit the public status check.

R11. Admin debit is checked against a stale balance (Medium-Low, admin only)
- Condition: a debit runs while a payment is in flight.
- Impact: balance can go negative in a way the rule forbids.
- Evidence: `lnbits/core/services/payments.py:579-583` (check uses the caller's wallet object, outside a lock); `:584-612` (write).
- Control: check and write in one locked block.

R12. Super user can set a payment to success without evidence (Low, trust model)
- Condition: a super user calls the status override.
- Impact: the ledger records success, with a fee the caller chose, and no backend confirmation. The preimage is checked only if one is supplied.
- Evidence: `lnbits/core/views/payment_api.py:466-478`; `lnbits/core/services/payments.py:1041-1066` (preimage check at `:1041-1047`).
- Control: require a preimage or backend proof, and log the override.

R13. Daily spend ignores fees (Low-Medium, wrongly computed)
- Condition: the user spends close to the daily limit, and fees accrue.
- Impact: real daily spend, including fees, can exceed the configured limit.
- Evidence: `lnbits/core/services/payments.py:685-694` (sums `pay.amount` only; `fee` not counted).
- Control: sum amount plus fee.

R14. Webhook and callback URL checks depend on configuration (Medium, configuration-dependent)
- Condition: `lnbits_callback_url_rules` is empty.
- Impact: any `http` or `https` URL passes, which allows requests to internal hosts through the webhook. Private-IP handling depends on `lnbits_callback_allow_private_ips`.
- Evidence: `lnbits/core/helpers.py:277-279` (empty rules allow everything); `lnbits/core/services/notifications.py:507-511`. I did not confirm the default values of these two settings.
- Control: make the default rules restrictive, and block private ranges at send time.

R15. Rounding and integer-division detail in daily stats (Low, cosmetic)
- Evidence: `lnbits/core/services/payments.py:808-815` (floor division on msat, rounds negative balances toward minus infinity).

R16. String-built SQL from wallet ids (Low, defence in depth)
- Evidence: `lnbits/core/crud/payments.py:618-626` (ids joined into the SQL text). The ids come from the database, so the risk is low, but a parameterized form would remove the question.

Protective controls I did confirm
- Invoice keys cannot pay; only admin keys can (`payment_api.py:287-332`).
- Preimage is returned only to the wallet owner, and only after success (`payment_api.py:511-535`).
- BOLT11 duplicates are refused by payment hash (`services/payments.py:953-957`, `:1138-1158`).
- Internal duplicates are refused (`services/payments.py:88-89`, `crud/payments.py:259-263`).
- Service fee postings are deduplicated by checking id (`services/payments.py:1226-1232`).
- Stripe and PayPal webhooks are signature-checked (`fiat_providers.py:69`, `:142-165`).
- Extension wallet invoices check ownership (`lnbits/core/wasm_ext/api/host.py:392-394`).
- Public account creation is off by default (`lnbits/settings.py:57`).

## 5. Open questions and unverified items

- Default values of `lnbits_callback_url_rules`, `lnbits_callback_allow_private_ips` and `lnbits_funding_source_pending_interval_seconds` (R5, R14).
- Whether the balances view (in migrations) and `get_total_balance` match the Python fee arithmetic exactly.
- Whether the LNURL-pay callback enforces the advertised min and max amounts (the callback handler was not in the files I read).
- Auth and session code (`lnbits/core/views/auth_api.py`, two-factor, access-token checks) was not reviewed in depth.
- Extension (WASM) permission model beyond the invoice method was only sampled.
- No tests were run.
