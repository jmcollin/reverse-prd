# Reverse PRD: Hyperswitch payments switch (money-movement focus)

Scope: payments (capture), refunds, payouts, API keys, and the merchant/auth boundary, read from the code in this checkout. Read-only. No tests were run and no runtime behaviour was observed; every statement below is from reading the cited lines. Where a conclusion depends on an inference, it is marked "to verify".

Paths are repo-relative, under `crates/` unless noted.

## 1. Product summary

Hyperswitch is a payments switch. A merchant (or a platform acting for connected merchants) calls the router API to create payments, capture or void them, refund them, and pay out to recipients. The router selects a connector, holds connector credentials per merchant connector account, and records every state change in Postgres (Diesel models), optionally mirrored to Kafka and Redis.

Main entities: payment intent, payment attempt, capture, refund, payout (and payout attempt), API key, merchant account, business profile, merchant connector account, payment method.

## 2. Business rules

### 2.1 Refunds

- A refund is allowed only when the intent is `succeeded` or `partially_captured`. Otherwise `PaymentUnexpectedState`. `core/refunds.rs:428-440`.
- A refund is refused after a post-capture void has been issued. `core/refunds.rs:449`, `hyperswitch_domain_models/src/payments.rs:457-476`.
- Refund amount defaults to `amount_captured` when the request omits it. Amount must be > 0. `core/refunds.rs:452-465`.
- Refund amount may not exceed the remaining refundable amount. Remaining = amount captured minus the sum of net amounts (refund plus surcharge) of all refunds whose status is not `failure` or `transaction_failure`. Pending and succeeded refunds both count. `core/utils/refunds_validator.rs:53-71`, `hyperswitch_domain_models/src/refunds.rs:44-61`, `hyperswitch_domain_models/src/refunds.rs:31-33`.
- Intent-level check: blocked amount plus requested amount must not exceed captured amount. `hyperswitch_domain_models/src/payments.rs:479-517`.
- Maximum refund count per attempt: `state.conf.refund.max_attempts`. `core/utils/refunds_validator.rs:87-94`, `core/refunds.rs:1763-1767`.
- Order age: refunds are refused when the intent is older than `conf.refund.max_age` days. `core/utils/refunds_validator.rs:74-84`, `core/refunds.rs:1744-1751`.
- Scheduled refunds cannot carry `payment_method_data`. `core/refunds.rs:1698-1705`.
- The `merchant_id` in a refund request must equal the authenticated processor merchant. `core/refunds.rs:1711-1722`.
- Refund id: client-supplied or generated (`ref_` prefix). Unique on `(refund_id, merchant_id)`. `core/refunds.rs:1709`, `migrations/2022-09-29-084920_create_initial_tables/up.sql:516`.
- Surcharge refunds: the net refund amount is refund amount plus surcharge, and the surcharge is tracked on the row. `core/refunds.rs:1769-1842`.
- Multi-currency settlement metadata is validated per refund. `core/refunds.rs:1819-1825`.

### 2.2 Captures

- Automatic capture: `amount_to_capture` must not exceed total capturable amount. `core/payments/helpers.rs:1120-1145`.
- Manual multiple capture: each capture is checked against the remaining `amount_capturable`, and capture history is loaded under the payment lock. `core/payments/operations/payment_capture.rs:129-164`.
- Amount to capture must be > 0 and <= amount. `core/payments/helpers.rs:4356-4375`.
- Each partial capture is inserted as a capture row in status `started`. `core/payments/operations/payment_capture.rs:166-178`.

### 2.3 Payouts

- `payout_id` is required and must be unique per merchant. A duplicate returns `DuplicatePayout`. `core/payouts/validator.rs:245-248`, `core/payouts.rs:850`.
- Payout retries create a new attempt under the same payout. `core/payouts/retry.rs:370-389`.
- A connector success updates attempt and payout status from the connector response. If the connector status is absent, the stored status is kept. `core/payouts.rs:2433-2471`.
- A connector error marks the attempt and payout `failed` and maps the error through GSM. `core/payouts.rs:2473-2500`.

### 2.4 API keys and authentication

- API keys are generated with a random plaintext value, stored only as a keyed BLAKE3 hash, and the plaintext is returned once at creation. `core/api_keys.rs:122-132`, `core/api_keys.rs:187`, `services/authentication.rs:48-104` (hash decision comment and `keyed_hash`).
- Lookup is by hash. Expired keys (`expires_at < now`) are refused. `services/authentication.rs:614-646`, `services/authentication.rs:723-752`.
- Route merchant id must equal the processor merchant id for merchant-scoped routes. `services/authentication.rs:866-891`.
- Revocation deletes the DB row, then calls the decision service asynchronously. `core/api_keys.rs:436-464`, `db/api_keys.rs:117-131`.
- Expiry reminders are scheduled through the process tracker. `core/api_keys.rs:191-260`.

## 3. Main flows

### 3.1 Refund create

1. Route takes a Hold lock keyed on `payment_id` and the refund flow identifier. `routes/refunds.rs:18-30`.
2. `refund_create_core` loads the intent, validates profile, status, amount, order age, and the successful attempt. `core/refunds.rs:405-474`.
3. `validate_and_create_refund` loads all refunds for the connector transaction id, runs the remaining-amount and count checks, runs the surcharge and multi-currency checks, and builds a `Pending` row. `core/refunds.rs:1677-1868`.
4. The row is inserted. A unique violation returns `DuplicateRefundRequest`. `core/refunds.rs:1870-1887`.
5. `schedule_refund_execution` either enqueues an `EXECUTE_REFUND` task (scheduled type) or calls `trigger_refund_to_gateway` immediately (instant type), then enqueues a sync task. `core/refunds.rs:2472-2560`.
6. `trigger_refund_to_gateway` builds router data, runs the UCS or direct path, maps the response to a `RefundUpdate`, and writes it. `core/refunds.rs:504-853`.

### 3.2 Refund sync and retry

- `sync_refund_with_gateway` calls the connector RSync and maps the response. `core/refunds.rs:1216-1420`.
- When a refund is `pending` and `sent_to_gateway` is false, the retrieve/sync path calls the connector execute again. `core/refunds.rs:2791-2792`. The same condition re-dispatches in `schedule_refund_execution`. `core/refunds.rs:2499-2502`.

### 3.3 Capture

Route lock on the intent id and customer id (`HoldMultiple`), then capture validation and insert, then connector call. `routes/payments.rs:3761-3784`, `core/api_locking.rs:58-114`, `core/payments/operations/payment_capture.rs:112-178`.

### 3.4 Payout create

Validate request and check duplicate `payout_id`, create DB entries, call connector (with access token and quote steps if needed), write status. `core/payouts.rs:695-724`, `core/payouts/validator.rs:161-250`, `core/payouts.rs:2366-2500`.

### 3.5 API key lifecycle

Create (hash and store, expiry task) at `core/api_keys.rs:112-190`; auth at `services/authentication.rs:600-690`; revoke at `core/api_keys.rs:436-480`.

## 4. Ranked risks

Ranking weighs money impact first, then likelihood from the code path, then detectability.

### R1. Refund can be sent to the connector twice after a gateway timeout (money paid twice)

- A connector timeout is reported as status 504 with code `TIMEOUT`. `crates/hyperswitch_interfaces/src/api_client.rs:447-452`, `crates/hyperswitch_interfaces/src/consts.rs:15-16`.
- In the trigger path, a 5xx error keeps the refund status unchanged (`None`). `core/refunds.rs:748-753`. The error update carries no `sent_to_gateway` value, so the flag stays `false`. `core/refunds.rs:764-776`.
- Nothing in the error branch records that the connector might have processed the request. The row stays `pending`, `sent_to_gateway = false`.
- A later retrieve or sync of that refund re-runs the connector execute. `core/refunds.rs:2791-2792`, and `schedule_refund_execution` does the same for `(false, None)`. `core/refunds.rs:2499-2502`.
- If the connector had in fact refunded before the timeout, this second call sends a second refund. The refund-amount check does not catch it, because the first row still counts as pending and the second call uses the same row.
- Also, a Rust-level `Err` from the direct execute call is propagated with `?` and skips the update. `core/refunds.rs:673-681`. The row stays `pending` with `sent_to_gateway = false`, the same as above.
- Detectability: low. There is no idempotency key sent to the connector in this path (see R6) and no reconciliation step between the timeout and the re-send. Confidence: medium-high from reading; to verify with a connector stub that times out after processing.

### R2. Refund marked `failure` while the connector may have refunded, which frees the refundable amount (over-refund)

- In the trigger path, a connector error with a 2xx `status_code` is stored as `failure`. `core/refunds.rs:748-753` (any status other than 5xx is `failure`, including 4xx and 2xx), and the sync path does the same for 2xx. `core/refunds.rs:1392-1395`.
- `failure` and `transaction_failure` are excluded from the remaining-refundable calculation. `hyperswitch_domain_models/src/refunds.rs:50-56`.
- So a refund wrongly marked `failure` (for example a connector that answers 200 with an error body after moving money) releases its amount. The merchant can then issue a new refund for the same money. `core/utils/refunds_validator.rs:53-71`.
- Confidence: medium. Depends on connector behaviour, which varies per connector; the code applies one rule to all.

### R3. Refund over-refund under concurrency (check-then-insert with no DB lock)

- `validate_and_create_refund` reads all refunds for the transaction (`core/refunds.rs:1732-1739`), runs the remaining-amount check (`core/refunds.rs:1753-1761`), then inserts (`core/refunds.rs:1870-1875`). No `FOR UPDATE` or DB lock is taken in `core/refunds.rs` (grep found none).
- The only serialization is the route-level Redis Hold on `payment_id` (`routes/refunds.rs:18-30`). It uses a fixed TTL, `redis_lock_expiry_seconds`, with no renewal (`core/api_locking.rs:75-76`, `core/api_locking.rs:126-127`). If the refund request runs past that TTL, a second refund for the same payment can pass the check while the first is still in flight.
- The lock key includes the flow identifier, so a refund and a capture on the same intent do not contend with each other (`routes/lock_utils.rs:167-211`, `routes/payments.rs:3764-3768`). To verify whether capture-then-refund can race on `amount_captured`.
- Confidence: medium. Needs a load test to confirm.

### R4. Duplicate or lost payouts: duplicate check is check-then-insert, and connector errors can leave the payout unmarked

- The duplicate `payout_id` check is a read (`core/payouts/validator.rs:245-248`). The insert path maps errors with `to_duplicate_response` (`core/payouts/retry.rs:383`), which suggests a unique index backs it, but the index was not located in this pass. To verify in `migrations/`.
- In `create_payout`, the connector call is wrapped with `.to_payout_failed_response()?` (`core/payouts.rs:2416-2426`). Errors in the `?` path return before the status update block (`core/payouts.rs:2433-2500`), so the attempt may stay in its prior status.
- Confidence: medium. Money-out is the highest-impact flow here; a stuck `initiated` payout could be retried by a client or by a retry path.

### R5. Capture errors reported as `DuplicatePayment`, hiding real failures

- Any error from `insert_capture` is mapped to `DuplicatePayment` (`core/payments/operations/payment_capture.rs:173-178`). A transient DB failure looks like a duplicate to the caller, which can make the merchant believe a capture exists or does not exist when neither is true.
- Confidence: high that the mapping is broad; impact is wrong reporting, not a money movement by itself.

### R6. No general idempotency key: double creation depends on client-supplied ids

- A search for "idempotency" in `crates/router/src` returned only unrelated files (`lib.rs`, `telephone_order`, a Stripe compatibility error file). There is no `Idempotency-Key` handling in the payments, refunds or payouts create paths.
- Deduplication relies on ids: refund id (`core/refunds.rs:1709`, unique index), payout id (`core/payouts/validator.rs:245`), and payment id (`DuplicatePayment` in `compatibility/stripe/errors.rs:221-222`). When the client omits the id, a retried request creates a new object. Refund ids are generated when absent (`core/refunds.rs:1709`), so a timed-out create retried without an id creates a second refund row.
- Confidence: medium-high. This is the systemic cause behind R1 and R4.

### R7. Connector credentials in a refund request are stored in Redis and used for money movement

- A refund request can carry `merchant_connector_details` with `encoded_data` (`core/refunds.rs:476-487`). These are written to Redis under a merchant-scoped key with a TTL (`core/payments/helpers.rs:5185-5218`), and the refund then uses that `creds_identifier` to pick the connector account (`core/refunds.rs:551-559` region, `helpers::get_merchant_connector_account`).
- Risk: an API-key holder can point a refund at credentials of their choosing within the merchant scope, and secrets sit in Redis until the TTL expires. The key is merchant-scoped, so cross-merchant access is not shown. Confidence: medium. Data exposure more than money loss.

### R8. API key scope: connected-scope operations are allowed across merchant boundaries (to verify)

- The merchant-route check compares the route merchant id with the processor merchant id (`services/authentication.rs:883-888`), but the API-key auth is built with `allow_connected_scope_operation: true` (`services/authentication.rs:875-878`). A key in a platform or connected scope may therefore reach operations on connected merchants. Whether that is intended was not verified against the platform design. Confidence: low-medium.

### R9. API key revocation is not synchronous with the decision service

- Revocation deletes the DB row first (`core/api_keys.rs:448-451`), so DB-backed auth refuses the key at once. The decision-service revoke is spawned and not awaited (`core/api_keys.rs:457-463`), and its errors are only logged (`services/authentication/decision.rs:163-179`, error branch at `services/authentication/decision.rs:152-155`). If the decision service holds a cached rule, the key may keep working there after a failure. To verify whether the decision service is in the auth decision path. Confidence: low-medium.

### R10. Duplicated v1/v2 refund logic may drift

- `core/refunds_v2.rs:44` and `core/refunds_v2.rs:1437` repeat the sent-to-gateway branching of `core/refunds.rs`. Any fix to R1 or R2 must be made in both files. Confidence: high that duplication exists; drift not yet observed.

## 5. Data integrity notes

- Refund rows record `refund_amount`, `refund_surcharge_amount` and `net_refund_amount` (`core/refunds.rs:1826-1841`). The net is what the refund check sums (`hyperswitch_domain_models/src/refunds.rs:31-33`).
- Refund status is stored in Postgres and mirrored to Kafka (`services/kafka/refund.rs`). A Kafka-side consumer that trusts the mirror over Postgres would see the same R1/R2 states.
- Capture and refund amounts use `MinorUnit` (integer minor units). No float arithmetic was found in the refund path.

## 6. Limits of this review

- No tests were run, and no runtime or connector behaviour was observed.
- The payment confirm/authorize path, the v2 API, webhooks (`core/webhooks/incoming.rs`), and the DB transaction boundaries were not read in depth.
- The accounts-cache invalidation for API keys (`db/api_keys.rs:128-131`, `db/api_keys.rs:172-186`) was not checked.
- Each risk above lists the claim that needs verification where it is not established by the cited lines alone.
