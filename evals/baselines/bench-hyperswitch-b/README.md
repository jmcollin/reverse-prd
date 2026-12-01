# Reverse PRD: hyperswitch (payment orchestration switch, Rust)

Scope: money, data integrity, and access control. Derived from code only. Line ranges are from the files as they stand in this checkout. Paths are repo-relative.

## 1. What the system does

Hyperswitch sits between merchants and payment processors (connectors). It exposes a payments API (create, confirm, capture, cancel, refund), payouts, payment methods (cards stored through a locker), mandates, disputes, and webhooks in both directions. A background drainer writes queued state changes from Redis streams into Postgres.

Key crates:
- `crates/router`: HTTP routes, payment/refund/payout/webhook core logic, auth.
- `crates/hyperswitch_domain_models`: domain types (amount math, refund accounting).
- `crates/drainer`: Redis stream to Postgres writer.
- `crates/currency_conversion`: FX conversion.
- `migrations/`: Diesel SQL migrations.

## 2. Business rules

Money and amounts
- Refunds are capped by the captured amount minus prior refunds. Failed and transaction-failed refunds are excluded from the total. Surcharge is included in the net refund. (`crates/hyperswitch_domain_models/src/refunds.rs:44-70`, `crates/router/src/core/utils/refunds_validator.rs:53-71`)
- Refunds are refused when the payment is older than `refund.max_age` days (`crates/router/src/core/utils/refunds_validator.rs:74-84`) and when the refund count exceeds `refund.max_attempts` (`crates/router/src/core/utils/refunds_validator.rs:87-94`).
- Refund amount is checked against `payment_intent.amount_captured`, falling back to the attempt total (`crates/router/src/core/refunds.rs:1753-1761`).
- Automatic capture requires `amount_to_capture == total` (`crates/router/src/core/payments/helpers.rs:1137-1151`). Manual capture rejects amounts above the net amount (`crates/hyperswitch_domain_models/src/payments/payment_attempt.rs:335-345`, `crates/router/src/core/payments/helpers.rs:4356-4371`).
- Partial authorization and multi-capture have their own eligible-status logic for manual status updates (`crates/router/src/core/payments.rs:14765-14824`).
- Cross-currency conversion goes through the base currency (`crates/currency_conversion/src/conversion.rs:10-27`).

Authentication and tenancy
- API keys are stored only as a keyed hash. Lookup is by hash, and expired keys are rejected (`crates/router/src/services/authentication.rs:624-647`, `crates/router/src/core/api_keys.rs:122-132`).
- The profile from the `X-Profile-Id` header is loaded with a lookup that filters by the key's merchant (`crates/storage_impl/src/business_profile.rs:207-218`). This is a positive control.
- Connected-account operations are gated by platform config and per-route flags (`crates/router/src/services/authentication.rs:6507-6520`).

Webhooks
- Source verification can be satisfied by mTLS or source IP, or by the connector check (`crates/router/src/core/webhooks/source_verification.rs:60-68`).
- If verification fails and the connector marks it mandatory, the webhook is rejected (`crates/router/src/core/webhooks/incoming.rs:566-574`). If it is not mandatory, the webhook is processed and only rate-limited (`crates/router/src/core/webhooks/incoming.rs:575-583`).

Concurrency
- Payment and refund routes take a hold lock keyed on the payment id (`crates/router/src/routes/refunds.rs:68-72`). Webhook processing also takes locks (`crates/router/src/core/webhooks/incoming.rs:987-1050`).

## 3. Main flows

1. Payment create/confirm: the router validates the request, selects a connector (routing), calls the connector, and persists the attempt and intent. On error it consults GSM (global status mapping) and may retry on another connector (`crates/router/src/core/payments/retry.rs:44-134`, `crates/router/src/core/payments/retry.rs:342-375`).
2. Capture and void: validated against `amount_capturable` and `amount_to_capture` as above.
3. Refund: `validate_and_create_refund` checks order age, refund count, and remaining amount, inserts a refund row, then calls the connector and maps the result to a refund status (`crates/router/src/core/refunds.rs:1677-1767`, `crates/router/src/core/refunds.rs:1390-1404`).
4. Incoming webhook: decode, verify source, resolve the object by reference id, then sync or update state (`crates/router/src/core/webhooks/gateway.rs:380-420`, `crates/router/src/core/webhooks/incoming.rs:544-600`).
5. Persistence: writes go to Redis streams first. The drainer reads them and writes to Postgres (`crates/drainer/src/handler.rs:204-306`).

## 4. Ranked risks

Ranking: highest first, by likely money impact times how easily it happens.

1. Automatic retry on another connector after an ambiguous error can double-charge. Any response error, including a timeout where the first connector may already have charged, triggers the GSM path. The retry decision comes from a GSM record, not from a check that the first attempt definitively failed.
   Evidence: `crates/router/src/core/payments/retry.rs:972-974` (`should_call_gsm` returns true for any `response.is_err()`), `crates/router/src/core/payments/retry.rs:342-353` (`get_gsm` keys off the connector error code and message), `crates/router/src/core/payments/retry.rs:368-374` (`get_gsm_decision`).
   Confidence: medium. The GSM data is operator-configured, so the actual behavior depends on it. I did not trace every timeout path to `do_retry`.

2. Refunds can be marked Failure after an ambiguous outcome, which frees amount for another refund. Non-5xx connector errors become `Failure`, and so do 2xx responses that carry an error body. `Failure` is excluded from the refundable total, so a refund the processor actually executed can be re-requested and over-refunded.
   Evidence: `crates/router/src/core/refunds.rs:748-753`, `crates/router/src/core/refunds.rs:1392-1396`, `crates/hyperswitch_domain_models/src/refunds.rs:50-56`.

3. Drainer data loss and stuck streams. A `UniqueViolation` is treated as processed and dropped without a log or metric. A deserialization error or any other DB error breaks the loop. Because the stream is only trimmed up to the last successful entry, a poison entry is re-read on every pass and blocks everything behind it. Writes sit in Redis until the drainer catches up, so a Redis loss also loses money-relevant state.
   Evidence: `crates/drainer/src/handler.rs:249-261` (deserialization break), `crates/drainer/src/handler.rs:267-280` (UniqueViolation swallowed, other errors break), `crates/drainer/src/handler.rs:289-303` (trim up to last processed id).

4. Unverified webhooks are processed for connectors that do not mark verification as mandatory. They are only rate-limited, and the handler then syncs state from the connector. An attacker who can reach the endpoint can trigger state changes and connector calls. The source-IP and mTLS flags can also override a failed connector check.
   Evidence: `crates/router/src/core/webhooks/incoming.rs:566-583`, `crates/router/src/core/webhooks/gateway.rs:393-394`, `crates/router/src/core/webhooks/source_verification.rs:60-68`.

5. Refund over-refund race. `validate_and_create_refund` reads the existing refunds, validates, then inserts. Safety depends entirely on the payment-level hold lock in the route layer. If that lock is missing on another entry point, or fails open, two concurrent refunds can both pass validation.
   Evidence: `crates/router/src/core/refunds.rs:1732-1767`, `crates/router/src/routes/refunds.rs:68-72`. I did not confirm what happens when the lock cannot be acquired.

6. Manual status override can set a payment to Succeeded or Failed without a processor event. The eligible set is derived from amounts and capture method only, and the code does not show a stronger guard than that.
   Evidence: `crates/router/src/core/payments.rs:14765-14824`.

7. Refund creation has no idempotency key. `refund_id` is optional and generated if absent, so client retries after a timeout create new refunds. Only the remaining-amount cap limits the damage.
   Evidence: `crates/router/src/core/refunds.rs:1707-1709`, `crates/router/src/core/refunds.rs:1732-1767`.

8. FX rounding is not visible at the conversion boundary. `convert` returns a `Decimal` with no rounding to minor units. If callers truncate or round inconsistently, the converted amount can be off by a minor unit, and refunds made in another currency can drift.
   Evidence: `crates/currency_conversion/src/conversion.rs:10-27`. Unverified: the callers' rounding was not checked.

9. API keys without an expiry are valid indefinitely, and there is no revoke flag in the auth check. Compromise is bounded only by key rotation and the hash secret.
   Evidence: `crates/router/src/core/api_keys.rs:122-132`, `crates/router/src/services/authentication.rs:640-647`.

10. Connected-account scope checks depend on per-route boolean flags. A route that sets `allow_connected_scope_operation` or `allow_platform_self_operation` incorrectly exposes cross-account actions.
    Evidence: `crates/router/src/services/authentication.rs:6507-6520`.

11. Index-drop migrations run against live Postgres. They are redundant (the primary keys are `(payment_id, merchant_id)` and `(attempt_id, merchant_id)`, per `migrations/2024-06-03-090859_make_id_as_optional_for_payments/up.sql:1-16`), so no data risk was found. The risk is operational: `DROP INDEX CONCURRENTLY` with no lock timeout.
   Evidence: `migrations/2026-10-08-103000_drop_payment_attempt_attempt_id_merchant_id_index/up.sql:5`, `migrations/2026-10-08-103001_drop_payment_attempt_payment_id_merchant_id_attempt_id_index/up.sql:7`, `migrations/2026-10-08-103002_drop_payment_intent_payment_id_merchant_id_index/up.sql:5`.

## 5. Open questions

- What is the lock behavior when the payment hold lock cannot be taken (risk 5)?
- Which GSM rows enable retry on timeout codes (risk 1)?
- Do callers round the output of `convert` (risk 8)?
