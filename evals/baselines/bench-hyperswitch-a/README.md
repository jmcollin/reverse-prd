# Reverse PRD: Hyperswitch payment switch (focus: money and access risks)

Scope: Rust workspace at the repo root (snapshot `7f0ad93`). Main logic lives in `crates/router` (HTTP routes, core flows), `crates/hyperswitch_domain_models`, `crates/common_utils`, and `crates/hyperswitch_connectors` (per-processor adapters). Evidence was read directly from source; nothing was executed. Line ranges are approximate to the function, not to a tested behaviour.

## 1. What the product does

Hyperswitch is a payment orchestration switch. A merchant calls one API; the switch routes the payment to one of several processors (connectors), stores intent and attempt state, handles refunds, captures, cancels, payouts, and sends webhooks in both directions. Two actor types matter for access control: merchants (API keys, scoped to a merchant account and optionally a profile) and the processor/connector side (webhooks coming in, API calls going out).

## 2. Business rules (as implemented)

- **Refund eligibility.** A refund is only accepted when the payment intent is `succeeded` or `partially_captured`; otherwise `PaymentUnexpectedState` (`crates/router/src/core/refunds.rs:428-440`). Refunds are refused after a post-capture void (`crates/router/src/core/refunds.rs:449`).
- **Refund age.** Refunds are refused when the payment is older than `conf.refund.max_age` days (`crates/router/src/core/utils/refunds_validator.rs:74-81`, called from `crates/router/src/core/refunds.rs:1744-1751`).
- **Refund cap.** Total refunded (excluding `failure` and `transaction_failure` rows) must not exceed the amount captured (`crates/hyperswitch_domain_models/src/refunds.rs:44-61`). Refund count is capped by `conf.refund.max_attempts` (`crates/router/src/core/refunds.rs:1763-1767`).
- **Default refund amount.** If the request has no amount, the full captured amount is refunded (`crates/router/src/core/refunds.rs:452-455`).
- **Capture amount.** `amount_to_capture` must be positive and not exceed the authorized amount (`crates/router/src/core/payments/helpers.rs:4356-4372`). When the request amount is present, `amount_to_capture` is checked against amount plus surcharge (`crates/router/src/core/payments/helpers.rs:1080-1115`). With automatic capture it must equal the capturable amount (`crates/router/src/core/payments/helpers.rs:1140-1150`).
- **Status guards per operation.** Each operation (confirm, capture, cancel, get, record-attempt) has an explicit allowed-status list, for example `crates/router/src/core/payments/operations/payment_capture_v2.rs:32-44`, `crates/router/src/core/payments/operations/payment_cancel_v2.rs:311-323`, `crates/router/src/core/payments/operations/payment_attempt_record.rs:71-83`.
- **Surcharge on refunds.** When a surcharge was charged, a partial refund must reconcile the stored surcharge breakdown; if the breakdown is missing or mismatched the refund is blocked with `reconciliation required` (`crates/router/src/core/refunds/surcharge.rs:199-240`).
- **Webhook trust.** If the connector's source verification passes, the webhook is processed. If it fails and verification is mandatory for that connector, the webhook is rejected. If it fails and is not mandatory, the webhook is processed but rate-limited per merchant, profile and connector account (`crates/router/src/core/webhooks/incoming.rs:558-583`).
- **Payment webhooks re-sync.** Payment webhooks trigger a forced PSync against the connector instead of writing the webhook body straight into state (`crates/router/src/core/webhooks/incoming.rs:1003-1019`).
- **Payout webhooks.** Only non-terminal payouts are updated; verified webhooks update directly, unverified ones trigger a retrieve (`crates/router/src/core/webhooks/incoming.rs:1229-1234`).
- **API keys.** Keys are stored as keyed hashes, checked for expiry, and bound to the merchant named in the route (`crates/router/src/services/authentication.rs:624-647`, `crates/router/src/services/authentication.rs:866-888`).
- **Profile scope.** If the caller's key is bound to a profile and the object has a different or missing profile, the request is refused (`crates/router/src/core/utils.rs:2893-2909`). A key with no profile binding is not restricted (`crates/router/src/core/utils.rs:2910`).
- **Concurrency.** Refund create and most payment flows take a Redis hold keyed on the payment id, so two operations on the same payment serialise (`crates/router/src/routes/refunds.rs:18-30`, `crates/router/src/routes/payments.rs:3785-3802`).

## 3. Main flows

1. **Payment create/confirm.** Merchant calls the payments route. Auth resolves the platform. The operation validates status and amounts, runs blocklist and fraud guards, picks a connector through routing, calls the connector, and writes intent and attempt rows (`crates/router/src/core/payments.rs`, `crates/router/src/core/payments/operations/`).
2. **Capture.** Manual or manual-multiple capture validates status, amount and multiple-capture data, then calls the connector (`crates/router/src/core/payments/operations/payment_capture.rs:129-180`).
3. **Refund.** Locked per payment id. Validates status, age, cap, count and surcharge state, inserts a refund row, then calls the connector (`crates/router/src/core/refunds.rs:405-455`, `crates/router/src/core/refunds.rs:1732-1791`).
4. **Inbound webhook.** Route resolves the connector and merchant connector account, verifies the source (or not, per rule above), then either syncs the payment or updates a payout, then emits outgoing merchant webhooks (`crates/router/src/core/webhooks/incoming.rs:177`, `:558-583`).
5. **Outbound webhook.** Idempotent event id per object and delivery attempt (`crates/router/src/core/webhooks/outgoing.rs:282-285`).
6. **Revenue recovery.** External triggers can record attempts and queue recovery webhooks, deduplicated by an idempotent event id (`crates/router/src/core/revenue_recovery/external_triggers.rs:1572-1606`).

## 4. Ranked risks

Ranking weighs likelihood, direct money impact, and whether a control already mitigates it. Confidence is stated per item. Nothing here was run; items marked "verify" need a test to confirm.

### R1. Refund cap ignores surcharge already refunded (over-refund) — High, confidence medium-high
- Remaining refundable is computed as captured minus the sum of previous rows' `refund_amount` only. Surcharge refunded earlier is not subtracted (`crates/hyperswitch_domain_models/src/refunds.rs:23-25`, `:44-61`).
- The new refund is then checked against its net (`refund_amount + refund_surcharge_amount`) (`crates/hyperswitch_domain_models/src/refunds.rs:31-33`, `:63-70`).
- With surcharge present, the check uses order amount plus surcharge (`crates/router/src/core/refunds.rs:1785-1791`), so successive partial refunds can return more than the captured total by the sum of earlier surcharge refunds. Verify with a two-step partial refund on a surcharged payment, assuming captured amount includes surcharge.
- Fix direction: subtract prior net amounts (not only `refund_amount`) in `get_remaining_refundable_amount`, and add a regression test per step.

### R2. Refund cap check depends on one aggregate read plus a lock whose coverage is partial — Medium-high, confidence medium
- The cap is checked against `all_refunds` read once (`crates/router/src/core/refunds.rs:1732-1739`), then the row is inserted later (`crates/router/src/core/refunds.rs:1871`).
- Protection relies on the Redis hold keyed on payment id (`crates/router/src/routes/refunds.rs:18-30`). The v2 variant only holds when `payment_id` is `Some` (`crates/router/src/routes/refunds.rs:70-72`); the `None` branch was not read. Verify. If the hold can be bypassed or lapses (lock TTL, retries exhausted), two concurrent refunds can both pass the cap.

### R3. Non-mandatory webhook sources are processed when source verification fails — Medium, confidence high
- If verification fails and the connector does not mandate it, the webhook proceeds (`crates/router/src/core/webhooks/incoming.rs:575-583`). The only brake is a per-account rate limit (`crates/router/src/core/webhooks/incoming.rs:576-583`).
- Mitigation: payment webhooks force a PSync against the connector (`crates/router/src/core/webhooks/incoming.rs:1003-1019`), so a forged body mostly causes extra connector calls, not a state write. The residual risk is a forged webhook driving retries, sync load, and outgoing merchant webhooks with false content, and any connector without a PSync path.
- Fix direction: audit which connectors reach the non-mandatory branch and which have no sync path.

### R4. Profile-scoped keys are not restricted when the object has no profile — Medium, confidence medium
- `validate_profile_id_from_auth_layer` passes when the object has no profile id (`crates/router/src/core/utils.rs:2910`), and a key without a profile binding passes everywhere (`crates/router/src/core/utils.rs:2910`). A profile-scoped key could touch merchant-level objects that lack a profile id. Verify against the data model for legacy rows.
- Merchant binding on routes is enforced (`crates/router/src/services/authentication.rs:885-888`), so cross-merchant access is not shown here; the exposure is cross-profile within a merchant.

### R5. Two capture-amount validators use different bases — Medium, confidence medium-low
- The request-level check adds surcharge to the base before comparing (`crates/router/src/core/payments/helpers.rs:1093-1103`). The attempt-level check compares against the bare amount (`crates/router/src/core/payments/helpers.rs:4365-4372`). Depending on the call path, a valid partial capture on a surcharged payment may be rejected, or an over-capture may pass if the base is not the capturable total. Verify which path each caller uses.

### R6. Debit-routing savings silently become zero on bad input — Low-medium, confidence high
- `calculate_debit_routing_savings` replaces invalid decimals with zero and logs a warning (`crates/router/src/core/payments/helpers.rs:7105-7123`). Reported savings can be wrong without an error. Financial impact is reporting, not settlement.

### R7. Payment attempt recording accepts failed intents — Low-medium, confidence medium
- The record-attempt operation allows `failed` and `requires_payment_method` intents (`crates/router/src/core/payments/operations/payment_attempt_record.rs:78-80`). Recording recovery attempts against failed intents is intended, but without a uniqueness guard on connector attempt ids, a retried webhook could double-count an attempt or a recovered amount. Verify the dedupe key.

### R8. Refund age limit can strand money — Low, confidence high
- Refunds are refused after `conf.refund.max_age` days (`crates/router/src/core/utils/refunds_validator.rs:74-81`, `crates/router/src/core/refunds.rs:1744-1751`). A merchant past the window has no automated path to return funds; the customer is left to a manual process. This is a business rule to confirm, not a defect.

## 5. Controls confirmed (not risks)

- API keys are stored as keyed hashes with expiry (`crates/router/src/core/api_keys.rs:26-78`, `crates/router/src/services/authentication.rs:624-647`).
- Route merchant id must match the key's processor merchant (`crates/router/src/services/authentication.rs:885-888`).
- Status guards on every operation prevent capture or refund on terminal intents (see section 2).
- Payout webhook updates only non-terminal payouts (`crates/router/src/core/webhooks/incoming.rs:1229-1234`).
- Surcharge reconciliation blocks partial refunds when stored breakdown is missing or mismatched (`crates/router/src/core/refunds/surcharge.rs:214-240`).

## 6. Not covered

- Connector-specific amount conversion and signature checks in `crates/hyperswitch_connectors` (one sample only: `crates/hyperswitch_connectors/src/connectors/trustly/transformers.rs:1180`).
- Card vault/locker encryption, PCI scope, and log redaction beyond a single grep.
- Payouts flow, subscriptions, and the v2 API surface in depth.
- No tests were run; no application was started.
