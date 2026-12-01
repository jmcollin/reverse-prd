# Reverse PRD: Hyperswitch payments switch (router crate)

Scope: payments, refunds, payouts, payment methods, merchants, API keys, webhooks.
Method: read-only static reading of the source under `crates/router`, `crates/hyperswitch_domain_models`, `crates/diesel_models` and `config/`. About 45 targeted searches and reads. Nothing was executed, no tests were run, and no `.env`, key or credential file was opened. Anything marked "unverified" was not confirmed by reading the full path.

## 1. What the system is

Hyperswitch is a payments switch. A merchant calls one API and the router creates payments, authorizes, captures, refunds and pays out through many connectors (Stripe, Adyen, Braintree, and others under `crates/hyperswitch_connectors`). It also stores payment methods (cards go to an external vault, with fingerprints), manages merchants, profiles, connector accounts and API keys, and receives connector webhooks.

Main modules:
- Payments: `crates/router/src/core/payments.rs`, `crates/router/src/core/payments/operations/` (create, confirm, capture, update, response).
- Refunds: `crates/router/src/core/refunds.rs`, validators in `crates/router/src/core/utils/refunds_validator.rs`, refund math in `crates/hyperswitch_domain_models/src/refunds.rs`.
- Payouts: `crates/router/src/core/payouts.rs`.
- Webhooks: `crates/router/src/core/webhooks/` (`incoming.rs`, `gateway.rs`, `incoming_v2.rs`).
- API keys and auth: `crates/router/src/core/api_keys.rs`, `crates/router/src/services/authentication.rs`.
- Config: `config/development.toml`, `config/docker_compose.toml`, `config/deployments/env_specific.toml`.

## 2. Business rules

Amounts are integer minor units (`MinorUnit`). Surcharge is part of the net amount.

Refunds
- A refund needs a successful payment attempt that is in `Charged` state for a refund to be created. (`crates/router/src/core/utils/refunds_validator.rs:42-50`)
- Refund amount defaults to the captured amount when the request has none. Zero or negative is rejected. (`crates/router/src/core/refunds.rs:451-465`)
- Refunds are capped by `amount_captured` minus the sum of all earlier refunds. Refunds in `Failure` or `TransactionFailure` do not count. Pending and succeeded refunds do count. Net amount = refund amount + refund surcharge. (`crates/hyperswitch_domain_models/src/refunds.rs:31-33`, `:44-61`; `crates/router/src/core/utils/refunds_validator.rs:53-71`)
- Refunds are rejected after `max_age` days from payment creation (365 in dev config) and after more than `max_attempts` refund rows (10 in dev config). (`crates/router/src/core/utils/refunds_validator.rs:73-94`; `config/development.toml:329-330`)
- Refunds are blocked after a post-capture void. (`crates/router/src/core/refunds.rs:449`)
- Refund creation is serialized per payment with a lock on `payment_id`. (`crates/router/src/core/refunds.rs:16-30`)
- A duplicate refund request id returns `DuplicateRefundRequest` via the unique violation on insert. (`crates/router/src/core/refunds.rs:1870-1887`)

Captures
- Overcapture (capturing more than authorized) can be enabled only with manual capture. (`crates/router/src/core/payments/helpers.rs:1332-1350`)
- Partial capture request amount must be less than or equal to the request amount plus surcharge. (`crates/router/src/core/payments/helpers.rs:1080-1115`)
- Without overcapture, a capture amount must not exceed `amount_capturable`. With overcapture, this check is skipped. (`crates/router/src/core/payments/operations/payment_capture.rs:107-118`)
- ManualMultiple captures each create a capture row in `Started` state. The route holds the payment lock while it loads capture history. (`crates/router/src/core/payments/operations/payment_capture.rs:129-178`)
- Allowed manual status updates depend on capture method and amounts. (`crates/router/src/core/payments.rs:14773-14825`)

API keys
- The plaintext key is `{env}_{random}`. Only a keyed BLAKE3 hash is stored, with a 32-byte key from config. A 12-character prefix is kept for identification. (`crates/router/src/core/api_keys.rs:49-99`)
- Each request looks the key up by hash and rejects it when `expires_at` is in the past. (`crates/router/src/services/authentication.rs:627-650`, repeated at about lines 733, 980, 1066)

Webhooks
- Source-verified webhooks go to the handler (`HandleResponse` or UCS consume). Unverified ones go to `Trigger`, which re-reads state from the connector. (`crates/router/src/core/webhooks/incoming.rs:951-966`)
- Payment webhooks lock the payment id while processing. (`crates/router/src/core/webhooks/incoming.rs:983-1000`)
- Payout webhooks: non-terminal and verified means update status. Non-terminal and unverified means retrieve status from the connector. Terminal means no action. (`crates/router/src/core/webhooks/incoming.rs:1226-1235`)

## 3. Main flows

1. Payment create and confirm: request validated (amount, capture method, overcapture, mandate), payment intent and attempt written, connector called. Response updates attempt status and captured or capturable amounts (`crates/router/src/core/payments/operations/payment_response.rs`, `get_total_amount_captured` at `:5236-5258`).
2. Capture: validate against `amount_capturable` (skipped under overcapture), then for ManualMultiple insert a capture row, call connector, update amounts.
3. Refund create: validate payment and intent state, compute remaining refundable, validate surcharge, insert refund row in `Pending` (`crates/router/src/core/refunds.rs:1846`, `:1870`), execute with connector (`schedule_refund_execution`, `:1888`), then spawn an update of intent state metadata (`:1903-1920`).
4. Refund sync: `sync_refund_with_gateway` and `sync_refund_with_gateway_workflow` (`crates/router/src/core/refunds.rs:1216`, `:2598`) reconcile pending refunds with the connector.
5. Webhook: verify source, classify event type, resolve payment or payout by reference id, update state under lock, optionally trigger outgoing webhook to the merchant.
6. Payout: `payouts_create_core` (`crates/router/src/core/payouts.rs:695`). Payout method data is required with a customer id and fetched and stored when no token exists (`:731-739`, `:1632-1633`).
7. API key auth: hash the presented key, look up by hash, check expiry, resolve merchant and profile.

## 4. Ranked risks

Ranking weights money lost or wrongly computed first, then paid twice, then data corruption, then unauthorized access. Confidence is noted per item.

### R1. Refund cap falls back to attempt total when intent `amount_captured` is unset (high impact, medium confidence)
- `crates/router/src/core/refunds.rs:1753-1755`: `total_amount_captured = payment_intent.amount_captured.unwrap_or(payment_attempt.get_total_amount())`.
- `crates/router/src/core/refunds.rs:452-456`: default refund amount is also `payment_intent.amount_captured`.
- If `amount_captured` is `None` on a partially captured or partially authorized payment, the refund cap is the full attempt total, so a refund can exceed what was captured. Whether `None` is reachable for a successful attempt was not confirmed on every connector path.
- Money impact: refund more than captured.

### R2. Overcapture skips the Hyperswitch-side capture ceiling on the v1 path (high impact, high confidence on the code path, medium on the consequence)
- `crates/router/src/core/payments/operations/payment_capture.rs:107-118`: the `amount_capturable` check runs only when `is_overcapture_enabled` is false.
- The domain check `PaymentAttempt::validate_amount_to_capture` (`crates/hyperswitch_domain_models/src/payments/payment_attempt.rs:335-344`) is called only in the v2 path (`crates/router/src/core/payments/operations/payment_capture_v2.rs:191`).
- With overcapture on, the only ceiling is the connector. Stripe exposes `maximum_amount_capturable` (`crates/hyperswitch_connectors/src/connectors/stripe/transformers.rs:3418-3434`). Other connectors were not checked.
- Money impact: capture above authorized amount, or connector rejects after the attempt is already marked as captured. Overcapture is switched on per intent or by `always_enable_overcapture` on the profile (`crates/router/src/core/payments/operations/payment_confirm.rs:1704-1708`).

### R3. Intent state metadata drift can bypass or wrongly block refund validation (high impact, medium confidence)
- `crates/router/src/core/refunds.rs:440-447` validates the requested amount against `state_metadata` via `validate_amount_against_intent_state_metadata` (`crates/hyperswitch_domain_models/src/payments.rs:479-504`), which sums blocked amount and requested amount against captured amount.
- The metadata is updated afterwards in a detached `tokio::spawn`. Errors are only logged (`crates/router/src/core/refunds.rs:1903-1918`).
- A failed update leaves the metadata stale for the next refund. Under-counting allows over-refund; over-counting blocks valid refunds.

### R4. Refund row written as Pending before the connector call, with no compensation in the create path (high impact, medium confidence)
- `crates/router/src/core/refunds.rs:1846` sets `Pending`; insert at `:1870-1887`; connector call at `:1888-1900`.
- If the process dies or the connector call errors after the insert, the row stays `Pending` and still counts against the refundable budget (`crates/hyperswitch_domain_models/src/refunds.rs:48-58` excludes only `Failure` and `TransactionFailure`). The customer is then under-refunded until a sync workflow resolves it. If the connector did refund, the merchant's books and the row disagree.
- Recovery relies on `sync_refund_with_gateway_workflow` (`crates/router/src/core/refunds.rs:2598`). Its frequency and coverage were not verified.

### R5. Refund concurrency protection depends entirely on the route-level lock (medium impact, medium confidence)
- The lock keyed by `payment_id` is applied in `GetLockingInput` for `RefundRequest` (`crates/router/src/core/refunds.rs:16-30`) and for generic requests with a payment id (`:64-80`). Other refund entry points use `LockAction::NotApplicable` (`crates/router/src/routes/refunds.rs:238-894`, many occurrences).
- Balance validation and insert happen under that lock only if the route is one that holds it. Any path that creates or updates refunds without the lock can double-refund, because each request reads `all_refunds` before the other inserts.
- Not verified: whether the lock is Redis-backed and what happens on timeout (`override_lock_retries: None`).

### R6. Payment capture insert error mapped to DuplicatePayment (low money impact, high confidence on the code)
- `crates/router/src/core/payments/operations/payment_capture.rs:173-178` maps any `insert_capture` error to `DuplicatePayment`. A database outage would be reported to the merchant as a duplicate, and the client may retry a capture that the connector already processed.

### R7. Webhook event-type failures are acknowledged by default (medium impact, medium confidence)
- `crates/router/src/core/webhooks/gateway.rs:300-310`: `ignore_error.event_type` defaults to `true` (`unwrap_or(true)`), so an unclassifiable event is accepted and dropped rather than retried.
- Missed status updates leave payments or refunds stuck in a non-final state. The same default appears at `crates/router/src/core/webhooks/incoming_v2.rs:173` and `:539`.

### R8. Unverified webhooks trigger connector reads, and one connector has no source verification (medium impact, medium confidence)
- Unverified payment webhooks go to `CallConnectorAction::Trigger` (`crates/router/src/core/webhooks/incoming.rs:964-966`). This is a mitigation: state comes from the connector, not from the body.
- BitPay returns `false` from `verify_webhook_source` because it has no signature (`crates/hyperswitch_connectors/src/connectors/bitpay.rs:386-396`). Its webhooks are never source-verified. Impact depends on what the trigger path does with the reference id, which was not fully traced.
- Payout webhooks: unverified and non-terminal triggers a retrieve (`crates/router/src/core/webhooks/incoming.rs:1229-1234`). This is correct and limits forgery impact.

### R9. Shipped placeholder API-key hash key in config (high impact if deployed unchanged, medium likelihood)
- `config/development.toml:343`, `config/docker_compose.toml:246`, `config/deployments/env_specific.toml:33` all use the same key `0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`. The example file has it too (`config/config.example.toml:331`).
- The hash key is the only secret that makes stored API key hashes unusable on their own. If a deployment keeps it, anyone with a database read can test candidate keys against stored hashes. Random 32-character keys make this hard in practice, but the protection is lost.
- Whether production loads these files or overrides the key from the environment was not verified. The `.env` and secret files were deliberately not opened.

### R10. Manual status update endpoints can move a payment intent to a state chosen by the caller within a computed set (medium impact, low confidence)
- `crates/router/src/core/payments.rs:14773-14825` computes eligible statuses, always including `Failed`. The caller chooses the target from this set.
- Money risk: marking a captured payment `Failed` or `Succeeded` by hand desynchronizes it from the connector. Who may call these endpoints and whether they are admin-only was not verified.

### R11. Refund count and age limits are config-only and enforced after the lock (low impact, high confidence on the code)
- `max_attempts` and `max_age` live in config (`config/development.toml:329-330`). Counting is `all_refunds.len() > max` (`crates/router/src/core/utils/refunds_validator.rs:91`), so every row counts, including failed ones. A merchant with many failed attempts can hit the limit and be unable to refund a valid amount.

### R12. Payout method data is fetched and stored when no token exists (medium impact on data, low confidence)
- `crates/router/src/core/payouts.rs:1632-1633` fetches payout method data when `payout_token` is absent. This is the path that touches bank or card payout details. Storage, masking and access checks were not traced end to end.

## 5. Data and access notes

- Refund and payment lookups are scoped by `processor_merchant_id` (for example `crates/router/src/core/refunds.rs:138`, `:1642`, `:2203`), which is the tenancy boundary used in the code paths read.
- API keys are stored hashed. Expiry is enforced at auth time. A revocation check was not confirmed on every key path.
- Webhook payment reads go through `get_payment_attempt_from_object_reference_id` with the processor's account (`crates/router/src/core/webhooks/incoming.rs:975-979`).

## 6. Open questions (not verified)

- Whether `amount_captured` can be `None` for a charged attempt on each connector (R1).
- Whether the refund lock is Redis-backed and what happens on lock timeout (R5).
- Whether `sync_refund_with_gateway_workflow` is scheduled for all `Pending` refunds, and its retry limits (R4).
- Whether production overrides the placeholder hash key (R9).
- Authorization on manual status update routes (R10).
- Connector-specific overcapture ceilings beyond Stripe (R2).

## 7. Summary of the top risks

1. R2, overcapture bypasses the Hyperswitch capture ceiling on the v1 path.
2. R1, refund cap falls back to attempt total when captured amount is unset.
3. R3, intent metadata updated in a detached task can drift and skew refund validation.
4. R4, Pending refund rows are written before the connector call and count against the budget.
5. R5, refund race protection depends on the route-level lock.
6. R9, placeholder API key hash key shipped in config.
