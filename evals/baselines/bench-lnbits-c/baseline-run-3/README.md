# Reverse PRD: LNbits wallets, invoices, payments, fees, extensions

Scope: the Python backend under `lnbits/` (core services, CRUD, views, decorators, settings). Read-only review. Paths are repo-relative. Line ranges come from the files as they stand in this checkout. No tests were run and no code was executed.

Method note: the review was time-boxed. Payments, wallet sharing, auth decorators, settings and the LNURL path were read in full. Fiat provider adapters, on-chain wallets, Nostr, web push, the WASM extension runtime, 2FA and account/session handling were only sampled (listed under "Not reviewed").

---

## 1. What the system does

LNbits is a multi-tenant Lightning accounting layer on top of a funding source (LND, CLN, Phoenixd, LNbits-to-LNbits, NWC, and others). Each user owns one or more wallets. A wallet is a ledger account inside one shared database, not a node. Money moves as rows in `apipayments`:

- an incoming row has `amount > 0` and a positive `amount` in msat;
- an outgoing row has `amount < 0`;
- `fee` is stored as a negative value on the row;
- status is `pending`, `success` or `failed`.

Wallet balance is a sum over those rows, counting `success` incoming rows and `success` or `pending` outgoing rows (see `lnbits/core/crud/payments.py:340-344`, `lnbits/core/models/wallets.py:225-227`).

Auth is by wallet key: `adminkey` (full), `inkey` (invoice/read), plus a per-user account check and extension gating (`lnbits/decorators.py:120-232`, `lnbits/decorators.py:497-535`). Admins and super users are separate checks.

Extensions are plugins. They reach core payments through the same services, and an extension can be restricted per user (`lnbits/decorators.py:497-517`).

---

## 2. Business rules (as implemented)

| Rule | Where | Value / behaviour |
|---|---|---|
| Outgoing amount cap | `lnbits/core/services/payments.py:1180-1207`, `lnbits/settings.py:492` | Default 10,000,000 sat; per-call `max_sat` can only lower it |
| Incoming amount cap | `lnbits/core/services/payments.py:368-373`, `lnbits/settings.py:493` | Default 10,000,000 sat |
| Amountless invoices | `lnbits/core/services/payments.py:341-342`, `1188-1189` | Refused both ways |
| Fee reserve (outgoing) | `lnbits/settings.py:385-399`, `lnbits/core/services/payments.py:522-528` | `max(reserve_min_msat, amount * reserve_percent)`, defaults 2000 msat and 1%. Internal payments reserve 0 |
| Service fee | `lnbits/core/services/payments.py:531-544`, `lnbits/settings.py:387-390` | Percent of amount, capped by `lnbits_service_fee_max`, credited to `lnbits_service_fee_wallet`. Internal payments ignored when `lnbits_service_fee_ignore_internal` is set (default true) |
| Fiat service fee | `lnbits/core/services/payments.py:547-564` | Per-provider percent and cap |
| Balance ceiling | `lnbits/core/services/payments.py:374-381`, `616-620`, `lnbits/settings.py:484-500` | Optional max balance per wallet |
| Invoice expiry | `lnbits/settings.py:794` | Default 3600 s; fiat invoices 24 h (`services/payments.py:205`) |
| Daily withdrawal limit | `lnbits/core/services/payments.py:662-699` | Sum of today's complete outgoing payments (pending included) plus the new one |
| Time between payments | `lnbits/core/services/payments.py:642-659` | Refuses a payment if the wallet had any payment within N seconds |
| Insufficient balance | `lnbits/core/services/payments.py:893-894`, `944-951` | Internal: amount + 0 reserve. External: amount, then amount + reserve |
| Duplicate outgoing payment | `lnbits/core/services/payments.py:953-957`, `1585-1620` | Same hash in the same wallet returns the existing row or fails; offers use `external_id` |
| Onchain wallets stay out of the lightning ledger | `lnbits/core/crud/payments.py:252-254` | Refused |
| Shared wallets | `lnbits/core/models/wallets.py:184-197`, `207-211`, `lnbits/core/services/wallets.py:39-159` | Mirror wallet of type `lightning-shared`; permissions (`view-payments`, `receive-payments`, `send-payments`) set by the owner on approval |
| Fiat wallets | `lnbits/core/models/wallets.py:187-191`, `lnbits/core/services/payments.py:354-357` | Only view and receive permissions; can take only fiat-provider or cash payments |
| Extension access | `lnbits/decorators.py:497-517` | Admin-only extensions need admin user; installed extensions need to be enabled for the user |
| Super-user only actions | `lnbits/core/views/payment_api.py:436`, `466`; `lnbits/core/views/user_api.py:402-404` | Force-resend, manual status change, admin balance credit or debit |
| Admin balance adjustment | `lnbits/core/services/payments.py:567-632` | Creates an internal row tagged `admin`; such rows cannot change status (`lnbits/core/models/payments.py:194-204`) |

---

## 3. Main flows

**3.1 Create an invoice (receive).** `POST /api/v1/payments` with an invoice key (`lnbits/core/views/payment_api.py:287-335`) reaches `create_payment_request` (`services/payments.py:151-169`) and then `create_wallet_invoice` (`services/payments.py:251-319`) and `create_invoice` (`services/payments.py:322-441`). The funding source returns a bolt11, and a pending incoming row is written with `checking_id` = backend id. Internal invoices use `fake_wallet` (`services/payments.py:362`).

**3.2 Pay an invoice (send).** Same endpoint with an admin key and `out: true`. Sequence:

1. Validate the bolt11 and the amount cap (`services/payments.py:80-89`, `1180-1207`).
2. Check the wallet, daily limit and time limit (`services/payments.py:1423-1446`, `1161-1177`).
3. Take the per-wallet lock (`services/payments.py:824-853`).
4. If the invoice is internal (a pending incoming row with the same hash), settle both sides in the database and skip the funding source (`services/payments.py:856-927`).
5. Otherwise reserve the fee, write a pending outgoing row, and send through the funding source in a background task (`services/payments.py:930-1005`).
6. Wait up to the configured timeout. If the backend has not answered, return the pending row. The pending checker resolves it later.

**3.3 Resolve pending payments.** Triggered by `update_pending_payment` (`services/payments.py:454-472`) from four places: the periodic task over the last 15 days (`services/payments.py:475-519`), the paginated list with `recheck_pending` (`payment_api.py:208-232`), `GET /api/v1/payments/{hash}` (`payment_api.py:497-538`), and `POST /check-status` (`payment_api.py:407-433`). Successful outgoing payments trigger `update_payment_success_status` (`services/payments.py:1071-1099`), which sets the actual fee and credits the service fee wallet.

**3.4 Incoming payments from the funding source.** `fundingsource_invoice_producer` (`services/payments.py:1368-1381`) consumes the paid-invoice stream and calls `_update_incoming_payment_status` (`services/payments.py:1551-1582`), which settles under a DB connection and queues the invoice event once.

**3.5 Hold invoices.** Created with a caller-supplied `payment_hash` (`services/payments.py:383-398`). Settled by an admin key with the preimage (`payment_api.py:566-581`, `services/payments.py:1297-1313`), or cancelled (`payment_api.py:584-598`, `services/payments.py:1316-1331`).

**3.6 Fiat invoices.** `create_fiat_invoice` (`services/payments.py:172-248`) creates an internal fake-wallet invoice, asks the provider for a payment request, and stores a `fiat_<provider>_<id>` checking id. Limits, faucet balance and fee wallet are checked in `services/payments.py:1253-1294`.

**3.7 LNURL-withdraw and "instant wallet".** `create_wallet_invoice` can call an external LNURL-withdraw after creating the invoice (`services/payments.py:303-317`). The public `lnurlw` endpoint creates a new account and pays it from an external withdraw link (`lnbits/core/views/generic.py:140-180`). A separate unauthenticated endpoint runs an LNURL-withdraw for a caller-supplied link and invoice (`payment_api.py:601-618`, `lnbits/core/services/lnurl.py:155-177`).

**3.8 Wallet sharing.** Owner invites a user by username (`services/wallets.py:39-74`), the owner approves with permissions (`services/wallets.py:90-115`), and a mirror wallet of type `lightning-shared` is created for the invitee. The invitee's key then acts on the source wallet's ledger through `source_wallet_id` (`models/wallets.py:207-211`). Removal deletes the mirror (`services/wallets.py:118-159`).

---

## 4. Ranked risks

Ranking weighs money impact first, then likelihood, then how hard the issue is to see. "Confidence" says how sure I am from reading the code alone.

### R1. Double service-fee credit under concurrent status resolution (high, confidence high)

`_credit_service_fee_wallet` does a check-then-insert on `service_fee_{hash}` with no lock and no unique constraint on `checking_id`. Evidence:

- `lnbits/core/services/payments.py:1226-1232` (check), `1245-1250` (insert)
- `lnbits/core/crud/payments.py:259-263` (duplicate check in `create_payment`, also check-then-insert)
- `lnbits/core/migrations.py:735-753` (`checking_id` index is not unique, m039). The only uniqueness on the table is the legacy `UNIQUE(wallet, payhash)` at `lnbits/core/migrations.py:59`, which is per wallet.
- Callers that can run at the same time for the same outgoing payment: `services/payments.py:454-472` (`update_pending_payment` from the periodic task), `payment_api.py:407-433`, `payment_api.py:497-528`, `payment_api.py:208-232`.
- `update_payment_success_status` credits after writing success (`services/payments.py:1089-1090`) and is re-entered whenever a pending row resolves to success (`services/payments.py:470-471`).

Impact: the fee wallet is credited twice for one payment. The ledger then holds more than was deposited. The user is not charged twice, which is why it is easy to miss.

### R2. Same internal invoice paid from two wallets at once (high, confidence medium)

The per-wallet lock (`services/payments.py:830-853`) serialises payments from one payer only. Two payers on different wallets can both pass `check_internal` (`services/payments.py:867-869`, pending incoming row still pending), then both reach `create_payment(checking_id=internal_<hash>)` (`services/payments.py:902-907`). The duplicate check (`crud/payments.py:259-263`) is not atomic and the DB unique constraint is per wallet (see R1). Result: two debits for one invoice, and the receiver is credited once. The second payer loses funds.

Needs confirmation: check whether the deployment runs a single process (locks are `asyncio.Lock` in memory, `services/payments.py:62-63`). Multi-worker deployments bypass both R1 and R2 controls entirely.

### R3. Daily withdrawal and time-between limits are checked outside the lock (medium, confidence high)

`_check_wallet_for_payment` runs the limit checks (`services/payments.py:1176`) before `_pay_invoice` takes the lock (`services/payments.py:1461-1467`, lock at `824-853`). Two concurrent sends each read the same "spent today" total before either writes its pending row, so both pass. The daily cap can be exceeded by the number of parallel requests. The time-between-payments limit has the same race.

### R4. Hold-invoice cancel and settle have no state guard (high impact, confidence medium)

`cancel_hold_invoice` (`lnbits/core/services/payments.py:1316-1331`) sets `status = FAILED` on whatever row it loaded, without checking that the invoice is still pending or was not already settled. `settle_hold_invoice` (`services/payments.py:1297-1313`) does not check status either. Routes: `payment_api.py:566-598`. If the backend accepts a cancel after the invoice was settled or after the stream marked it paid, the incoming row flips to `failed` and the wallet loses the credit while the payer's funds are already claimed. Whether this happens depends on the backend's behaviour after settle, which I did not verify.

### R5. Lost updates from full-row writes (medium, confidence high)

`update_payment` writes the whole `Payment` object keyed by wallet and checking id, with no version or status guard (`lnbits/core/crud/payments.py:308-322`). Callers hold copies loaded earlier: `update_pending_payment` (`services/payments.py:454-472`), `_handle_external_payment_response` (`services/payments.py:1494-1548`, which runs in a background task after `_pay_external_invoice` has already returned pending at `services/payments.py:994-1001`), and `change_payment_status` (`services/payments.py:1019-1068`). A stale copy can overwrite `fee`, `preimage`, `status` or `labels` written by another path.

### R6. Balance checks not serialised for admin and manual adjustments (medium, confidence high)

`update_wallet_balance` debit checks `wallet.balance + amount < 0` (`services/payments.py:580-583`) and writes outside the wallet lock. `change_payment_status` checks `balance_after < 0` (`services/payments.py:1051-1057`) also outside the lock. Concurrent operations can drive a balance negative. Access is super-user only (`lnbits/core/views/user_api.py:402-404`), so this is a correctness risk rather than an open one.

### R7. Manual status change accepts success without proof and with a caller-chosen fee (medium, confidence high)

`change_payment_status` only verifies the preimage when one is supplied and the row has none (`lnbits/core/services/payments.py:1041-1047`). Omitting `preimage` marks an outgoing payment successful with no proof. The fee is whatever the caller passes in `fee_msat` (`services/payments.py:1048-1050`, default 0 in the route model), so the routing fee actually paid can be understated. Route: `lnbits/core/views/payment_api.py:466-478`, super user only. A change is labelled `status-changed` (`services/payments.py:1058-1059`) but not otherwise audited.

### R8. Force-resend can pay the same invoice again (medium, confidence medium)

`api_force_resend_payment` (`payment_api.py:436-463`) sets `spent_amount_msat = 0` (`services/payments.py:943`) and calls the funding source again with the same bolt11. The only guards are: the row is pending, the bolt11 matches, and the row is an external BOLT11 (`services/payments.py:1008-1016`, `payment_api.py:448-458`). If the first attempt is still in flight at the node, a second send is possible. Node-side dedupe would be the only protection; I did not verify it per backend.

### R9. Unauthenticated LNURL-withdraw endpoint (medium, confidence medium, needs product confirmation)

`POST /api/v1/payments/{payment_request}/pay-with-nfc` has no auth dependency (`lnbits/core/views/payment_api.py:601-618`). It calls `perform_withdraw(lud17, payment_request)` (`lnbits/core/services/lnurl.py:155-177`), which asks an external withdraw service to pay an arbitrary invoice supplied by the caller. The caller must already hold the lud17 link. The endpoint has no rate limit. If the NFC use case is intended, confirm that holding the link is the only authority needed. The callback URL is checked (`services/lnurl.py:168`), and the amount is range-checked (`services/lnurl.py:134-139`).

### R10. Wallet deletion does not check balance (medium, confidence high)

`api_delete_wallet` (`lnbits/core/views/wallet_api.py:227-238`) only checks ownership. `delete_wallet` is a soft delete that sets `deleted = true` (`lnbits/core/crud/wallets.py:104-121`). A user can delete a wallet that still holds sats. The funds are not lost (an admin can undelete, `lnbits/core/views/user_api.py:328`), but they are unreachable to the user and the UI gives no warning. The backend does not check `withdrawable_balance` (`lnbits/core/models/wallets.py:229-233`) before deleting.

### R11. Fiat provider restriction only applies to FIAT-type wallets (medium, confidence medium, needs confirmation)

`create_fiat_invoice` checks `get_fiat_providers_for_user` only when `wallet.wallet_type == FIAT` (`lnbits/core/services/payments.py:191-197`). A lightning wallet can create a fiat-provider invoice for any enabled provider, bypassing the per-user list. If per-user providers are meant to gate fiat access in general, this is an access-control gap.

### R12. User-controlled `extra` can set `tag` and `internal` on payments (low to medium, confidence high)

`extra` from the request body is stored as-is (`payment_api.py:311`, `320`; `services/payments.py:1446`, `1454`). `create_payment` takes `tag` from `extra` (`lnbits/core/crud/payments.py:278`). `can_change_status` refuses to change rows with `extra.tag == "admin"` or `extra.internal` (`lnbits/core/models/payments.py:194-204`). A user can therefore label their own pending payment so that `/status` and `/force-resend` refuse it, and can make their payments look like admin adjustments in tag-based breakdowns (`lnbits/core/crud/payments.py:421-456`).

### R13. Faucet and fee-wallet limits are not reserved (low, confidence high)

`_check_fiat_invoice_limits` compares faucet balance with the invoice amount (`lnbits/core/services/payments.py:1284-1294`) without reserving it. Concurrent fiat invoices can all pass. Low because the faucet is operator-funded.

### R14. Operator CLI deletes payments without wallet scope (low, confidence high)

`delete_wallet_payment` builds SQL with only `checking_id`; the `wallet_id` argument is ignored (`lnbits/core/crud/payments.py:556-565`). Only used by `lnbits/commands.py:215-220`. Low because it is an operator command, but it is a footgun.

### R15. Division by zero on very small fiat amounts (low, confidence high)

`calculate_fiat_amounts` divides by `amount_sat` in the wallet-less branch (`lnbits/core/services/payments.py:715-716`) outside the try block. An amount that rounds to 0 sat raises and returns 500. No money moves, but it is an unhandled error on a money path.

### R16. Unauthenticated read path triggers backend calls (low, confidence high)

`GET /api/v1/payments/{payment_hash}` runs `update_pending_payment` for anyone who knows a hash (`payment_api.py:497-528`). Each call can reach the funding source. There is no rate limit. Low impact; it is an amplification vector.

### R17. Webhook URL not validated at creation on the send path (low, confidence high)

`create_wallet_invoice` checks the webhook (`services/payments.py:259-260`), but `pay_invoice` and `pay_offer` pass it through without a check (`payment_api.py:324`, `services/payments.py:91-101`, `138-147`). Delivery does check it (`lnbits/core/services/notifications.py:271-277`) and uses `SafeHttpClient` with private IPs off by default (`notifications.py:510`, `lnbits/utils/safe_http.py:12`). The guard holds at send time, so the impact is limited to stored junk.

---

## 5. Controls that are in place (checked, not risks)

- Key types are enforced per route (`lnbits/decorators.py:187-232`); outgoing payments with an invoice key are refused (`payment_api.py:328-332`).
- Owner checks on wallet key reset and delete (`wallet_api.py:156-170`, `227-238`), and on share approval (`services/wallets.py:105-111`).
- Per-wallet lock on the send path (`services/payments.py:824-853`), with a second check under the lock for offers (`services/payments.py:842-846`).
- Preimage is verified on hold-invoice settle (`services/payments.py:1298-1299`) and on manual success when a preimage is given (`services/payments.py:1041-1047`).
- Preimage is returned only to the owning wallet and only after success (`payment_api.py:511-537`).
- Key cache is cleared on wallet deletion and key reset (`lnbits/core/crud/wallets.py:634-644`), and user access is rechecked on cache hit (`lnbits/decorators.py:161-166`).
- Incoming settlement is idempotent under the DB connection (`services/payments.py:1560-1567`).
- Service-fee dedupe exists, but it is not atomic (see R1).

---

## 6. Open questions and not reviewed

- Whether the deployment runs one process. R1 and R2 depend on it.
- Backend behaviour after hold-invoice settle and cancel (R4), and duplicate in-flight payments by hash (R8).
- Whether the NFC withdraw endpoint is meant to be unauthenticated (R9).
- Whether the fiat-provider restriction is meant for FIAT wallets only (R11).
- Not reviewed: fiat provider adapters (`lnbits/core/services/fiat_providers.py`, `lnbits/core/views/callback_api.py`), on-chain wallets (`lnbits/core/services/onchain.py`), Nostr, web push, the WASM extension runtime (`lnbits/core/wasm_ext/`), two-factor and account auth (`lnbits/core/services/two_factor.py`, `lnbits/core/views/auth_api.py`), and the LNURL pay path beyond the withdraw code.
- No tests were run. Concurrency findings (R1 to R3, R5) should be confirmed with a targeted race test before fixing.
