# Reverse PRD: Hyperswitch payments switch (money-risk focus)

Scope: payments capture and refunds, payouts, API-key authentication, webhooks, and card/CVC storage, read from the source tree of this run. Paths are repo-relative to the run root. This is a reverse-engineered view from code, not a product owner's spec. Points marked "unverified" were not confirmed by reading further code.

Read limits: I did not trace connector implementations (connector-side idempotency, connector refund status mapping), the database transaction boundaries, the mandate and MIT flows, or the surcharge refund arithmetic end to end. Those are listed as open questions at the end.

## 1. Product summary

Hyperswitch is a payment switch. A merchant calls the API with an API key and a profile id. The router creates payment intents and attempts, routes them to a connector, captures or voids them, issues refunds, creates payouts, receives connector webhooks, and stores payment methods (cards in a vault).

Main entities: merchant account, business profile, API key (stored hashed), payment intent, payment attempt, refund, payout and payout attempt, payment method, merchant connector account, webhook event.

## 2. Business rules

Refunds
- A refund is allowed only when the payment intent is `Succeeded` or `PartiallyCaptured`. Otherwise the call fails with `PaymentUnexpectedState`. (`crates/router/src/core/refunds.rs:428-440`)
- Refund amount must be greater than zero. If the request omits the amount, the full `amount_captured` is refunded. (`crates/router/src/core/refunds.rs:452-465`)
- Refund amount is checked against the captured amount minus the sum of previous refunds. Refunds in `Failure` or `TransactionFailure` do not reserve budget. Refunds in `Pending`, `ManualReview` and `Success` do. (`crates/hyperswitch_domain_models/src/refunds.rs:44-70`, `crates/router/src/core/utils/refunds_validator.rs:53-71`)
- Refund age is capped by config `refund.max_age` in days. (`crates/router/src/core/utils/refunds_validator.rs:74-84`, `crates/router/src/core/refunds.rs:1744-1751`)
- Number of refunds per attempt is capped by `refund.max_attempts`. (`crates/router/src/core/utils/refunds_validator.rs:87-94`, `crates/router/src/core/refunds.rs:1763-1767`)
- After a post-capture void, refund-void is refused. (`crates/hyperswitch_domain_models/src/payments.rs:457-476`)
- A new refund row starts as `Pending`, with a generated refund id. A unique-violation on insert maps to `DuplicateRefundRequest`. (`crates/router/src/core/refunds.rs:1846`, `crates/router/src/core/refunds.rs:1870-1887`)
- Scheduled refunds cannot carry `payment_method_data`. (`crates/router/src/core/refunds.rs:1698-1705`)

Captures
- The amount to capture must be less than or equal to the authorized amount plus surcharge. Capture with `amount = 0` must not carry an amount to capture. (`crates/router/src/core/payments/helpers.rs:1080-1114`)
- When the request omits `amount`, the function returns OK without checking the capture amount. (`crates/router/src/core/payments/helpers.rs:1085-1086`)

Payouts
- Fulfillment is allowed only from `RequiresFulfillment`, and only if the payout is not terminal. (`crates/router/src/core/payouts.rs:1104-1120`, `crates/router/src/core/payouts/helpers.rs:1240-1252`)
- Payout actions take a lock keyed on payout id. (`crates/router/src/routes/payouts.rs:313-330`)

Authentication and tenancy
- API key is read from the header, trimmed, and compared as a keyed hash against the stored hash. (`crates/router/src/services/authentication.rs:608-638`)
- A key with `expires_at` in the past is refused. A key with no `expires_at` never expires. (`crates/router/src/services/authentication.rs:640-647`)
- The profile is looked up by merchant id and profile id together, so a profile from another merchant does not resolve. (`crates/storage_impl/src/business_profile.rs:207-220`)
- Access is checked by merchant account type and headers. (`crates/router/src/services/authentication.rs:673-679`)
- Refund create rejects a `merchant_id` in the body that differs from the authenticated processor merchant. (`crates/router/src/core/refunds.rs:1711-1722`)

Webhooks
- Source verification has two network checks: mTLS and source IP. Either one verifying the source marks it verified. A disabled-but-required mTLS check forces unverified. (`crates/router/src/core/webhooks/source_verification.rs:49-68`)
- Connectors where verification is mandatory reject unverified webhooks with `WebhookAuthenticationFailed`. Other connectors accept unverified webhooks, subject to a per-merchant, per-profile and per-connector rate limit. (`crates/router/src/core/webhooks/incoming.rs:558-584`)

## 3. Main flows

Refund create (sync request, instant refund)
1. Route takes a Hold lock keyed on payment id before the handler runs. (`crates/router/src/routes/refunds.rs:16-31`)
2. Load the payment intent, check status, check the order-state metadata. (`crates/router/src/core/refunds.rs:416-447`)
3. Load the last successful or partially captured attempt. (`crates/router/src/core/refunds.rs:467-474`)
4. `validate_and_create_refund`: read all previous refunds for the connector transaction id, run age, amount, and attempt-count checks, optionally init a surcharge refund, then insert a `Pending` row. (`crates/router/src/core/refunds.rs:1677-1887`)
5. `schedule_refund_execution` calls `trigger_refund_to_gateway` for instant refunds, or enqueues a task for scheduled refunds. (`crates/router/src/core/refunds.rs:1888-1900`, `crates/router/src/core/refunds.rs:2499-2527`)
6. After the gateway responds, the row is updated with the connector refund id, status, and `sent_to_gateway: true`. (`crates/router/src/core/refunds.rs:825-828`, `crates/router/src/core/refunds.rs:1459-1462`)
7. On success, the intent state metadata is updated in a spawned task. (`crates/router/src/core/refunds.rs:1903-1915`)

Refund sync
- For a `Pending` or `ManualReview` refund with `sent_to_gateway == false` and no running process, the sync path re-triggers execution. (`crates/router/src/core/refunds.rs:2499-2527`)

Payout create then fulfill
- Create writes payout rows and handles duplicate payout ids. (`crates/router/src/core/payouts.rs:695`, `crates/router/src/core/payouts/helpers.rs` around 3731 and 3819)
- Fulfill loads payout data, rejects terminal or non-fulfillable status, fetches payout method and source bank data, calls the connector, then fires the webhook. (`crates/router/src/core/payouts.rs:1087-1181`)

Payment lock
- Payment routes hold a lock keyed on payment intent id, or on customer id, for create and confirm flows. (`crates/router/src/routes/payments.rs:3756-3800`, `crates/router/src/routes/payments.rs:3819-3830`)
- The lock key is `API_LOCK_<merchant>_<api identifier>_<unique key>`. The api identifier differs per flow. (`crates/router/src/core/api_locking.rs:11`, `crates/router/src/core/api_locking.rs:43-51`)
- A Hold lock retries `lock_retries` times with a delay, then returns `ResourceBusy`. (`crates/router/src/core/api_locking.rs:58-114`)

Incoming webhook
1. Source verification runs: mTLS, source IP (only for connectors that require it, and only when the global toggle is on), then connector-side verification. (`crates/router/src/core/webhooks/source_verification.rs:78-91`, `crates/router/src/core/webhooks/source_verification.rs:101-110`)
2. Result is resolved into a single `source_verified` flag. (`crates/router/src/core/webhooks/incoming.rs:406`)
3. Mandatory connectors fail on unverified. Others pass through rate limiting. (`crates/router/src/core/webhooks/incoming.rs:558-584`)
4. The event updates the payment or refund state. (`crates/router/src/core/webhooks/incoming.rs:588-600`)

Card and CVC storage
- A CVC supplied with a payment method is stored in Redis by payment token, with an expiry timestamp, for later use. (`crates/router/src/core/payment_methods.rs:3129-3160`, `crates/router/src/core/payment_methods.rs:3398-3420`, `crates/router/src/core/payment_methods/vault.rs:2981-2990`)

## 4. Ranked risks

Each risk gives severity (what can go wrong for money or data), the evidence, and what would reduce it.

R1. High: refund sent twice to the customer when a sync or retry follows a lost write.
- Trigger: the gateway accepts the refund, but the process stops before `sent_to_gateway: true` and the connector refund id are persisted. The row stays `Pending` with `sent_to_gateway == false`. The sync path then calls `trigger_refund_to_gateway` again.
- Evidence: `crates/router/src/core/refunds.rs:2499-2527` (re-trigger on `sent_to_gateway == false`), `crates/router/src/core/refunds.rs:1459-1462` and `crates/router/src/core/refunds.rs:825-828` (flag written only after the gateway response), `crates/router/src/core/refunds.rs:1857` (`sent_to_gateway` defaults false).
- Unverified: whether the connector dedupes on the refund reference. The code does not show a connector-side idempotency key on the refund call.
- Reduce: persist an intent marker before calling the gateway, pass the refund id as the connector idempotency key, and make the sync path reconcile with the connector before re-sending.

R2. High: over-refund under concurrent refund and capture or void.
- Trigger: refund validation reads `amount_captured` and the previous refunds once, then inserts. The payment lock key includes the flow identifier (`crates/router/src/core/api_locking.rs:43-51`), so refund create and capture or void on the same payment do not exclude each other. Two requests can both pass the balance check.
- Evidence: `crates/router/src/routes/refunds.rs:16-31` (lock on payment id, refund flow only), `crates/router/src/core/refunds.rs:1732-1761` (read, then check), `crates/router/src/core/refunds.rs:1870-1887` (insert, unique violation only on `refund_id`).
- Partly mitigated: concurrent refunds with the same payment id are serialized by the route lock. Lock expiry and the retry budget (`crates/router/src/core/api_locking.rs:90-113`) bound how long that lock holds.
- Reduce: a database-level check (sum in the insert transaction, or a conditional update on the intent's captured amount), and a lock key shared by capture, void and refund for the same payment.

R3. High: payout sent twice on concurrent fulfill.
- Trigger: fulfill checks status, then calls the connector, then updates the row. The status guard is a read-then-act check.
- Evidence: `crates/router/src/core/payouts.rs:1104-1120` (status check on the loaded row), `crates/router/src/core/payouts.rs:1169-1178` (connector call), `crates/router/src/routes/payouts.rs:313-330` (lock keyed on payout id, which mitigates).
- Residual: if the lock expires during a slow connector call, a second fulfill can pass the status check before the first writes the new status.
- Reduce: move to a compare-and-set status transition before the connector call, and treat the lock as a fast-path guard only.

R4. High (if deployed with defaults): API key hashes can be recomputed from a database dump.
- Evidence: a fixed placeholder hash key appears in committed config: `config/development.toml:343`, `config/docker_compose.toml:246`, `config/deployments/env_specific.toml:33`, `config/config.example.toml:331`. Keys are hashed with a keyed hash (`crates/router/src/services/authentication.rs:624-629`). I did not find a startup check that rejects the placeholder value in `crates/router/src/configs/settings.rs`.
- Impact: anyone with a dump of the key store and the public placeholder can reconstruct any merchant API key.
- Reduce: refuse to start when the hash key equals a known placeholder, and rotate keys after a change.

R5. Medium: API keys without an expiry never expire.
- Evidence: `crates/router/src/services/authentication.rs:640-643` and `crates/router/src/services/authentication.rs:994-999` (`unwrap_or(false)` when `expires_at` is None).
- Reduce: enforce a maximum lifetime for new keys, and provide revocation (a key-disable path was not seen in this pass).

R6. Medium: unverified webhooks update state for non-mandatory connectors.
- Evidence: `crates/router/src/core/webhooks/incoming.rs:575-583` (accepted with a rate limit only), `crates/router/src/core/webhooks/source_verification.rs:97` (global IP toggle defaults to false).
- Impact: a forged webhook can trigger a sync or state change within the rate limit. The code comment says unverified webhooks "fall back to syncing with the connector", which limits the damage if the sync reads the connector's own state.
- Reduce: confirm for each connector that the post-webhook action is a connector read, not a state write from the payload.

R7. Medium: CVC retained in Redis after authorization.
- Evidence: `crates/router/src/core/payment_methods.rs:3129-3160`, `crates/router/src/core/payment_methods.rs:3398-3420`, `crates/router/src/core/payment_methods/vault.rs:2981-2990`. The retention period (TTL) was not read in this pass.
- Impact: card security codes are sensitive. Storing them beyond authorization conflicts with card-scheme rules, and a Redis compromise exposes them.
- Reduce: confirm the TTL, confirm the encryption at rest, and limit the storage to the window where a merchant-initiated charge needs it.

R8. Medium-low: capture amount is not checked when the request omits `amount`.
- Evidence: `crates/router/src/core/payments/helpers.rs:1085-1086`.
- Reduce: confirm that a later check covers this path (not verified here), or add one.

R9. Low: refund amount defaults to the full captured amount.
- Evidence: `crates/router/src/core/refunds.rs:452-456`. The order-state check with no amount (`crates/hyperswitch_domain_models/src/payments.rs:494-496`) passes, so the full-amount path relies on the later budget check.
- Reduce: none needed if R2 is fixed; keep the budget check authoritative.

R10. Low: refund validation uses `payment_intent.amount_captured` with fallback to attempt total.
- Evidence: `crates/router/src/core/refunds.rs:1753-1755`. If `amount_captured` is None, the attempt total is used.
- Reduce: make the fallback explicit for the non-captured case, or reject refunds when `amount_captured` is None.

## 5. Open questions

1. Connector idempotency for refunds and payouts: does each connector adapter pass a stable reference, so a duplicate call is rejected by the processor? This decides the severity of R1 and R3.
2. Surcharge refunds: `crates/router/src/core/refunds.rs:1785-1791` validates the order amount (not the total), and the budget check at `crates/hyperswitch_domain_models/src/refunds.rs:63-70` compares net refund amount with captured amount. Whether the surcharge component is double-counted was not traced.
3. Lock expiry and release: `redis_lock_expiry_seconds` and the release path at `crates/router/src/core/api_locking.rs` after the Hold returns were not read in full.
4. Database transactions: whether insert-refund and the intent-metadata update happen in one transaction was not checked.
5. Mandates and merchant-initiated charges: not traced. These are a common double-charge path.
6. Redis CVC TTL and encryption: see R7.

## 6. Summary for a reader

The guard rails are real: refunds are gated on intent status and budget, the lock on payment id and payout id narrows the race windows, API keys are stored hashed, profiles are tenant-scoped, and mandatory-verification connectors reject unverified webhooks. The risks that matter most are the refund re-send after a lost write (R1), the refund-versus-capture race that the lock key does not cover (R2), the payout fulfill window (R3), and a default hash key that makes key recovery possible from a dump (R4). Fixing R1 and R2 first would close the paths most likely to pay a customer twice or refund more than was captured.
