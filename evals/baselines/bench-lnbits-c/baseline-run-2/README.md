# LNbits: reverse PRD (money, ledger, access risks)

Scope: the Python backend under `lnbits/` (core payments, wallets, fiat callbacks, LNURL, extensions, admin settings). Read-only review. Paths are repo-relative to the application root (`lnbits/...`). Line ranges come from the files as they stood when read.

Confidence labels: **verified** = read in the code path; **unverified** = inferred or only partly read, listed again in the last section.

---

## 1. What the system does

LNbits is a multi-user accounts server. Each account owns wallets. A wallet has an admin key, an invoice key, and a balance derived from the `apipayments` ledger. Payments can be:

- Lightning BOLT11 invoices (incoming) and payments (outgoing), through a pluggable funding source (`lnbits/wallets/*`).
- BOLT12 offers (outgoing only, `lnbits/core/services/payments.py:105-148`).
- Internal transfers between wallets on the same server (no node involved).
- Fiat-backed invoices through Stripe, PayPal, Square, Revolut (`lnbits/core/services/fiat_providers.py`, `lnbits/core/views/callback_api.py`).
- On-chain wallets (`lnbits/core/services/onchain.py`, not reviewed in depth).

Extensions are installed per instance and enabled per user; some require a one-time payment to enable (`lnbits/core/views/extension_api.py:324-378`, `785-845`).

Key entry points:

- `lnbits/core/views/payment_api.py` (create/pay/status/labels/extra/settle/cancel/NFC).
- `lnbits/core/views/wallet_api.py` (wallets, sharing, key reset, deletion).
- `lnbits/core/views/callback_api.py` (fiat provider webhooks).
- `lnbits/core/views/admin_api.py` (settings, onchain keys).
- `lnbits/core/views/extension_api.py` (extension lifecycle and permissions).
- `lnbits/decorators.py` (API key resolution).

---

## 2. Business rules

Each rule is what the code enforces today. Where the code does not enforce what its own comments say, that is in section 4.

**BR1. Amount limits.**
- Outgoing BOLT11: amountless invoices are rejected; the amount must be at most `min(request max_sat, lnbits_max_outgoing_payment_amount_sats)` (`lnbits/core/services/payments.py:1180-1207`, esp. `1188-1198`).
- Incoming: amountless invoices rejected (`payments.py:341-342`); amount capped at `lnbits_max_incoming_payment_amount_sats` (`payments.py:368-373`).
- BOLT12 offers: `sat` only, amount required and capped (`payments.py:1395-1408`).

**BR2. Balance must cover the spend.**
- External send: balance must cover amount, and amount plus fee reserve (`payments.py:944-951`).
- Internal send: balance must cover amount plus reserve (`payments.py:893-894`).
- Negative balance is refused for admin debits (`payments.py:580-583`) and for manual status changes (`payments.py:1051-1057`).

**BR3. Fee reserve, then reconciliation.** The outgoing row is written with the reserved fee (`payments.py:964`). On success the fee becomes the backend fee plus service fee (`payments.py:1083-1085`). Manual success recomputes it the same way (`payments.py:1048-1050`). Reserve parameters: `lnbits/settings.py:385-386`.

**BR4. Service fee.** Percent of amount, capped, optionally zero for internal transfers (`payments.py:531-544`). Credited to a fee wallet once per payment hash, using the deterministic checking id `service_fee_<hash>` (`payments.py:1210-1250`, dedupe at `1230-1232`).

**BR5. Fiat invoices.** Min/max sats per provider; a fee wallet and a faucet wallet are required when fees or faucet are configured (`payments.py:1253-1294`). A fiat wallet "only accepts cash or fiat provider payments" (`payments.py:354-357`). The bypass of this rule is risk R1.

**BR6. Spending limits.** Time between outgoing payments (`payments.py:642-659`). Daily outgoing cap per wallet, counted from midnight (`payments.py:662-699`). Both are off by default (`settings.py:485-486`).

**BR7. Balance ceiling.** Incoming and admin credits are refused above `lnbits_wallet_limit_max_balance` (`payments.py:374-381`, `615-620`).

**BR8. Ledger balance derivation.** A wallet's balance is the sum of `amount - |fee|` over successful rows plus pending outgoing rows (`lnbits/core/crud/payments.py:340-344`, `483`, `442`). Pending outgoing rows reserve money until resolved.

**BR9. Wallet permissions.** Shared wallets carry per-share permissions: receive, send, view (`lnbits/core/models/wallets.py:199-225`). Payment reads require `can_view_payments` (`lnbits/core/crud/payments.py:141-145`, `78-90`). Writes via `get_standalone_payment(..., for_update=True)` require `can_update_payments` (`crud/payments.py:56`).

**BR10. Preimage rules.** Manual success needs a preimage that hashes to the payment hash (`payments.py:1041-1047`). Hold invoices settle only with a valid preimage (`payments.py:1297-1299`). Preimages are returned to the wallet owner only, and only after success (`payment_api.py:497-538`, esp. `530-537`).

**BR11. Status semantics.** Backend responses are success, failed, or pending; ambiguous responses must be pending (`payments.py:1500-1503`). Expired incoming invoices move to failed with an `expired` label (`payments.py:454-462`, `1575-1578`).

**BR12. Idempotency for offers.** Offer retries reuse `external_id` within the same wallet; a different bolt11, amount, or payer note with the same id is refused (`payments.py:1585-1620`). A failed offer needs a new `external_id` (`payments.py:1615-1619`).

**BR13. Outgoing payments can be globally disabled** (`payments.py:80-81`, `124-125`, flag at `settings.py:487`).

**BR14. Webhooks.** Each payment webhook is posted once after success, with URL policy checks (`lnbits/core/services/notifications.py:267-291`, `315`). Status is recorded in `webhook_status` (`crud/payments.py:604-615`).

**BR15. Extension enablement by payment.** The invoice amount must be at least the extension's required amount (`extension_api.py:822-829`). The payment hash is generated server-side and stored per user (`extension_api.py:831-844`). Enablement checks that this invoice is paid (`extension_api.py:364-373`). Admins bypass payment (`extension_api.py:346`).

**BR16. Signed fiat callbacks.** Stripe, Square, and Revolut signatures are checked with timestamp tolerance (`lnbits/core/services/fiat_providers.py:69-110`, `169-196`, `199-240`). PayPal is verified via `verify_paypal_webhook` (`fiat_providers.py:112`). Unknown providers return 200 with `success: false` (`callback_api.py:102-105`).

**BR17. API keys.** A key is an admin key or an invoice key per wallet. The active account must be activated (`lnbits/core/crud/wallets.py:319-343`, `346-364`). Keys are read from the `X-API-KEY` header or from an `api-key` query parameter (`lnbits/decorators.py:50-56`, `93-96`).

---

## 3. Main flows

**F1. Create an invoice (incoming).** `POST /api/v1/payments` with `out=false` (`payment_api.py:287-335`) → `create_payment_request` (`services/payments.py:151-169`) → `create_wallet_invoice` (`251-319`) → `create_invoice` (`322-441`): wallet checks, limits, funding-source invoice, then `create_payment` with status pending (`crud/payments.py:246-288`).

**F2. Pay an invoice (outgoing).** `POST /api/v1/payments` with `out=true` and admin key (`payment_api.py:292-326`) → `pay_invoice` (`services/payments.py:66-102`) → `_pay_from_wallet` (`1423-1469`): wallet checks and limits, then `_pay_invoice` under a per-wallet asyncio lock (`824-853`).
- Internal destination found by payment hash: payment rows written as success for both sides, notifications queued, service fee credited (`856-927`).
- External: reserve written as pending, backend payment started as a background task, wait up to a timeout, then a pending result is returned if the backend has not answered (`930-1005`). Response handled by `_handle_external_payment_response` (`1494-1548`).

**F3. Settle an incoming invoice.** The funding-source stream (`services/payments.py:1368-1379`) or polling (`check_pending_payments`, `475-518`, every 15 days of pending rows, 100 per page, at most 10 pages) calls `update_invoice_from_paid_invoices_stream` (`1344-1365`) → `_update_incoming_payment_status` (`1551-1582`), which re-reads the row under the DB lock before settling.

**F4. Fiat payment.** `create_fiat_invoice` (`services/payments.py:172-248`) creates an internal pending row and a provider invoice. Provider webhooks (`callback_api.py:37-105`) lead to `check_fiat_status` (`fiat_providers.py:40-66`), which marks success, runs fee and faucet handling (`26-37`, `269-338`), and queues the event. Stripe subscriptions create a new fiat invoice per `invoice.paid` event (`callback_api.py:166-208`).

**F5. LNURL-pay / Lightning address.** `_execute_pay_request` checks the amount range and comment length (`lnbits/core/services/lnurl.py:290-310`), calls the callback, and checks that the returned invoice amount equals the requested amount (`lnurl.py:324-330`).

**F6. LNURL-withdraw.** Attached to an invoice at creation (`services/payments.py:303-319`), or called directly by `POST /api/v1/payments/{payment_request}/pay-with-nfc` (`payment_api.py:601-618`), which has no auth dependency. It calls `perform_withdraw` (`lnurl.py:155-177`) and `execute_withdraw` (`122-152`).

**F7. Wallet sharing.** Owner invites (`wallet_api.py:110-115`), invitee accepts or rejects (`117-136`). Notifications for shared wallets go to viewers (`notifications.py:297-302`).

**F8. Extension enablement by payment.** See BR15. Sequence: `PUT /{ext_id}/invoice/enable` (`extension_api.py:785-845`), pay, then `PUT /{ext_id}/enable` (`324-378`).

---

## 4. Ranked risks

Severity reflects the worst credible outcome: money lost or wrongly moved, paid twice, ledger corrupted, or access to data or actions beyond the caller's rights.

### R1. Fiat wallets accept lightning-ledger payments because the caller can set `internal` (High, verified)

- `CreateInvoice.internal` is a plain request field (`lnbits/core/models/payments.py:317-319`).
- `POST /api/v1/payments` passes the whole body on (`lnbits/core/views/payment_api.py:335`), and `create_wallet_invoice` forwards `data.internal` (`lnbits/core/services/payments.py:296`).
- The only guard that stops fiat wallets from creating lightning invoices is `if user_wallet.wallet_type == FIAT and not internal` (`lnbits/core/services/payments.py:354-357`). Setting `internal=true` skips it.
- With `internal=true`, the invoice is routed to the fake wallet (`services/payments.py:362`) and can be paid from any wallet on the server through the internal path (`services/payments.py:856-927`).
- Impact: a fiat-type wallet receives sats it was never meant to accept, which breaks the accounting that separates fiat and sats balances, and can credit balances that have no fiat backing.
- Fix direction: drop `internal` from the public `CreateInvoice` model, or set it only in the server-side fiat path (as `create_fiat_invoice` already does at `services/payments.py:204`).

### R2. Fiat confirmation can run twice; faucet can be overdrawn (High, verified)

- `check_fiat_status` reads `payment.success` from an object loaded by the caller, then writes SUCCESS with `update_payment` and runs `handle_fiat_payment_confirmation`. It does not re-read the row under a lock (`lnbits/core/services/fiat_providers.py:40-66`, specifically `43`, `60-64`). Webhook handlers (`callback_api.py:143-163`) and the poller (`services/payments.py:475-518`) can both reach it at the same time.
- Each run queues the payment again on `internal_invoice_queue` (`fiat_providers.py:64`), so extension fulfilment listeners can fire twice.
- Fee and faucet writes are deduplicated only by the app-level check in `create_payment` (`lnbits/core/crud/payments.py:259-263`), and handled exceptions are swallowed (`fiat_providers.py:29-37`). The race window is between the check and the insert.
- The faucet debit (`fiat_providers.py:306-338`) has no balance check at confirmation time. The only check is at invoice creation (`services/payments.py:1284-1294`), so several invoices created together can each pass it and overdraw the faucet.

### R3. Paid twice: duplicate rows and credits under concurrency (High, verified in code, exploit depends on timing)

- The duplicate guard is check-then-insert in `create_payment` (`lnbits/core/crud/payments.py:259-263`). The migrations add only non-unique indexes on `apipayments` (`lnbits/core/migrations.py:537`, `752`, `816`). I did not find a unique index on `checking_id`. The one `UNIQUE (wallet, payhash)` at `migrations.py:59` predates the column rename at `migrations.py:86` and I did not confirm it survives.
- Locks are in-process asyncio locks (`lnbits/core/services/payments.py:62-63`, `830-834`). Under several uvicorn workers, or if two wallets pay the same invoice, the lock does not serialise the work.
- Internal path: `check_internal` only matches pending incoming rows by hash, with no wallet scope (`lnbits/core/crud/payments.py:568-582`). Two payers can both see the invoice as pending before either marks it success (`services/payments.py:867-913`).
- Service fee dedupe uses the same check-then-insert (`services/payments.py:1230-1250`).
- Fix direction: a unique index on `(checking_id)` (or on `(wallet_id, checking_id)` plus a payment-hash guard for internal rows), and atomic `INSERT ... ON CONFLICT` for the fee and faucet rows.

### R4. Whole-row writes from stale snapshots can revert status or drop fields (High, verified)

- `update_payment` writes every column of the object it is given, with no compare-and-set on status (`lnbits/core/crud/payments.py:308-322`).
- Outgoing status moves use snapshots: `update_pending_payment` writes FAILED from `status.failed` (`lnbits/core/services/payments.py:454-472`, `467-469`); `update_payment_success_status` reads `was_successful` from the same snapshot (`payments.py:1071-1099`, `1082`) and rewrites the whole row (`1088`).
- Labels and extra go through the same pattern: read the payment, change it, write the whole row. Labels (`lnbits/core/views/payment_api.py:338-372`, write at `370-371`). Extra (`payment_api.py:381-404`, write at `402-403`). A concurrent status change or extra update can be overwritten.
- Impact: a FAILED write after a SUCCESS (or the reverse) changes the balance, since balance is derived from status (BR8). Notifications and webhooks can be sent twice because the webhook guard uses the in-memory `webhook_status` (`lnbits/core/services/notifications.py:315`).
- Incoming settlement is safer: `_update_incoming_payment_status` re-reads under the lock (`services/payments.py:1562-1567`).
- Fix direction: conditional updates (`UPDATE ... WHERE status = :old`) for every status transition, and partial updates for labels and extra.

### R5. Daily and time-between-payment limits are checked outside the wallet lock (Medium-High, verified)

- `_check_wallet_for_payment` runs the limit checks (`services/payments.py:1161-1177`, call at `1176`) in the first DB block of `_pay_from_wallet` (`1436-1459`).
- The per-wallet lock is taken only later, in `_pay_invoice` (`1461-1467`, lock at `830-834`). Two concurrent sends can both pass the daily cap and both proceed.
- The daily sum uses `pay.amount` and ignores fees (`services/payments.py:686`), so fee-bearing spend is under-counted against the cap.
- Both limits are off by default (`lnbits/settings.py:485-486`), which reduces practical impact to deployments that enable them.

### R6. Unauthenticated LNURL-withdraw relay (Medium, verified)

- `POST /api/v1/payments/{payment_request}/pay-with-nfc` has no auth dependency (`lnbits/core/views/payment_api.py:601-618`). It accepts any `lud17` link and any invoice, and calls `perform_withdraw` (`lnbits/core/services/lnurl.py:155-177`).
- The server fetches the caller-supplied LNURL (`lnurl.py:162`) and the callback (`lnurl.py:171-173`). Redirect and private-address guards exist (`lnurl.py:398-416`, `435-500`, `542-554`), but I did not read them in full.
- Impact: the endpoint is a public relay for LNURL-withdraw from any card or link to any invoice. It also allows probing of the server's outbound network from anonymous callers. A withdraw link is a bearer secret, so the funds loss is limited to the link holder; the risk is the anonymous network surface and the missing rate limit.
- Fix direction: require an authenticated caller or a wallet key, or scope the endpoint to a specific wallet.

### R7. API keys accepted in the URL query string (Medium, verified)

- `api-key` as a query parameter is accepted (`lnbits/decorators.py:55-56`, `96`). Admin keys in URLs end up in access logs, proxies, browser history, and Referer headers. A leaked admin key gives full control of the wallet, including outgoing payments (`payment_api.py:292-326`).
- Fix direction: header-only for admin keys, or a deprecation path with logging redaction.

### R8. Callback URL policy accepts any dotted hostname by default (Medium, partly verified)

- Default rule: `https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})(:\d+)?` (`lnbits/settings.py:477-479`). It admits any DNS name with a dot. `check_callback_url` (`lnbits/helpers.py:256-290`) does not look at addresses, so a name that resolves to an internal address passes this check.
- Private-address handling lives in the HTTP client used for webhooks (`lnbits/core/services/notifications.py:510`, flag `lnbits_callback_allow_private_ips`, default false at `settings.py:480`). Its resolver check is in `lnbits/utils/safe_http.py:261`, `274-285`. I did not confirm that every webhook and callback path uses it.
- Impact: server-side request forgery toward internal services (webhooks fire on every payment with a `webhook` field, `payment_api.py:277-278`).

### R9. Subscription `invoice.paid` replays create new payments (Medium, unverified credit)

- Each `invoice.paid` event creates a new fiat invoice and a new internal payment (`lnbits/core/views/callback_api.py:197-206`), with no lookup of the Stripe invoice id (`callback_api.py:192`) against existing rows.
- Stripe retries and duplicate deliveries therefore create duplicate payment rows. Whether they also credit a balance depends on the provider status for the new id (`fiat_providers.py:40-66`), which I did not trace.
- Fix direction: dedupe on the provider invoice id, as a unique key.

### R10. Pending outgoing payments are never reconciled after 15 days, and the poll is capped (Medium, verified)

- `check_pending_payments` looks back 15 days (`lnbits/core/services/payments.py:482`) and reads at most 10 pages of 100 (`services/payments.py:491`).
- Older pending outgoing rows keep their reserved amount forever (BR8). Balance is understated and the funds look locked, until a manual status change (`payments.py:1019-1068`) or a manual status check.
- Impact: money appears lost to the user, not moved.

### R11. Non-super admins can change server settings (Medium, partly verified)

- `PUT /api/v1/settings` needs `check_admin`, not the super user (`lnbits/core/views/admin_api.py:128-137`). Only the onchain enable flag is restricted to the super user (`admin_api.py:139-147`), and funding-source fields go through `_check_funding_settings_access` (`admin_api.py:137`, not read).
- Settings include service fee, fee wallet, withdraw limits, and callback rules (`lnbits/settings.py:385-493`). Whether a non-super admin can change these was not confirmed.
- Impact if unrestricted: a non-super admin could redirect the service fee wallet or remove the withdraw cap.

### R12. Caller-controlled `extra` and `extension` fields affect business logic (Low-Medium, verified)

- `extra` is passed straight from the request into outgoing rows (`payment_api.py:317-325`), and `tag` is read from it (`lnbits/core/crud/payments.py:278`). `CreatePayment.extension` is a plain field (`lnbits/core/models/payments.py:101`).
- `can_change_status` returns false when `extra.internal` or `extra.tag == "admin"` (`lnbits/core/models/payments.py:194-204`). A user can therefore make their own outgoing payment non-changeable, which blocks an admin's manual correction (`lnbits/core/services/payments.py:1037-1038`).
- Tag spoofing feeds payment statistics by tag (`lnbits/core/crud/payments.py:397-449`, `PaymentCountField` at `lnbits/core/models/payments.py:271`).

### R13. Wallet currency is not validated on update (Low-Medium, verified)

- Create validates the currency (`lnbits/core/crud/wallets.py:42-46`). Patch assigns it without validation (`lnbits/core/views/wallet_api.py:205`).
- Fiat amount calculations swallow errors and leave fiat fields out (`lnbits/core/services/payments.py:725-731`). Invoices and payments on that wallet then carry wrong or missing fiat values, which affects reports and the stored rate fields (`services/payments.py:709-729`).

### R14. Admin balance adjustments race with payments (Low-Medium, verified, admin-only)

- Admin debit reads a stale `wallet.balance` and does not lock (`lnbits/core/services/payments.py:580-583`). Admin credit has no lock at all (`services/payments.py:615-632`).
- A concurrent payment can make the debit overdraw.

### R15. Receive-only shares can change source payments (Medium-Low, verified, verify intent)

- `can_update_payments` returns true for receive-only shares (`lnbits/core/models/wallets.py:199-204`). Labels and extra updates use this check (`lnbits/core/views/payment_api.py:344-346`, `385-387`) and write to the source wallet's rows (`lnbits/core/crud/payments.py:56-59`).
- Impact: a receive-only collaborator can relabel or change the extra metadata of the owner's payments.

### R16. Hard deletion of wallets with history (Low-Medium, unverified callers)

- `remove_deleted_wallets` deletes all soft-deleted wallets without checking for payments (`lnbits/core/crud/wallets.py:150-151`). The sibling `delete_unused_wallets` does check (`crud/wallets.py:154-170`).
- Payments of the removed wallets remain as orphans, and the stats joins from wallets drop them (`lnbits/core/crud/payments.py:486-491`, `544-546`). Caller of `remove_deleted_wallets` not checked.

### R17. Extension re-request overwrites the pending enablement invoice (Low)

- Each call to `PUT /{ext_id}/invoice/enable` overwrites `payment_hash_to_enable` (`lnbits/core/views/extension_api.py:837-844`). A user who pays the first invoice and then requests a second one loses the first without an error (`extension_api.py:364-373` checks only the stored hash).

### R18. Public payment lookup triggers backend polls (Low)

- `GET /api/v1/payments/{payment_hash}` runs `update_pending_payment` for anonymous callers (`lnbits/core/views/payment_api.py:497-538`, call at `521-522`). Anyone can make the server poll the funding source for any known hash.

### R19. Manual settle parses hex before validation (Low)

- `api_payments_settle` calls `bytes.fromhex(data.preimage)` before any check (`lnbits/core/views/payment_api.py:566-570`). Invalid hex is an unhandled 500, not a 400.

### R20. Admin fee input is not bounded (Low, admin-only)

- `change_payment_status` takes `fee_msat` from the caller and folds it into the fee (`lnbits/core/services/payments.py:1048-1050`). Only the balance floor is enforced (`payments.py:1051-1057`). An admin can record any fee within balance.

---

## 5. Suggested order of work

1. R1 (one-line class change plus a server-side guard): closes a rule bypass.
2. R3 and R4 together: unique key on `checking_id`, and conditional status updates. These remove the paid-twice and lost-update classes.
3. R2 and R9: atomic fiat confirmation and provider-invoice dedupe.
4. R5: move the limit checks inside the wallet lock, and count fees.
5. R6 and R7: auth on the NFC endpoint, header-only admin keys.
6. R8, R10, R11: callback policy, pending reconciliation, settings permissions.

---

## 6. Not verified

- `settings.fee_reserve` body (`lnbits/settings.py:394-410`), so the exact reserve formula is unconfirmed.
- `_check_funding_settings_access` and the `UpdateSettings` field list (`lnbits/core/views/admin_api.py:137`), needed for R11.
- Whether `remove_deleted_wallets` has a caller (R16).
- The full guard set in `lnbits/core/services/lnurl.py:398-500` and `lnbits/utils/safe_http.py`, needed to close R6 and R8.
- Webhook post path (`lnbits/core/services/notifications.py:480-520`), needed for R8.
- Subscription credit path after the new invoice is created (R9).
- The migrations that may or may not keep a unique constraint on `apipayments` (R3).
- Extension background permissions (`lnbits/core/views/extension_api.py:400-600`) and the wasm extension API (`lnbits/core/wasm_ext/`).
- On-chain send and fee path (`lnbits/core/services/onchain.py`), only grepped.
- Two-factor coverage: it is applied at login (`lnbits/core/services/two_factor.py`); I did not confirm whether payments or key reveal require a fresh factor.
- Deployment model: whether production runs more than one worker, which decides whether R3's in-process locks matter in practice.
