# Reverse PRD: Hyperswitch payments switch (focus on money and access risks)

Scope: static reading of the Rust workspace under `crates/` (router, domain models, common_utils, connectors). Read-only. No runtime test was run, so every risk below is a code-reading finding. Items marked **verify** need a runtime or config check before they are treated as bugs.

## 1. Product summary

Hyperswitch is a payments switch. A merchant (through a processor account, optionally a provider account) creates payment intents, confirms and authorizes them through one of many connectors, captures them (automatic, manual, or manual multiple), refunds them, and pays out to recipients. It also manages merchants, business profiles, merchant connector accounts (MCAs), API keys and payment methods, and receives connector webhooks.

Main entities: payment intent (`payment_intent`), payment attempt (`payment_attempt`), capture (`capture`), refund (`refund`), payout and payout attempt, mandate, API key, merchant connector account.

## 2. Business rules

Amounts and limits
- Payment amounts are capped at `consts::MAX_ALLOWED_AMOUNT` on create, confirm and update: `crates/router/src/core/payments/helpers.rs:1612-1628`, called from `payments/operations/payment_create.rs:1254`, `payment_confirm.rs:3331`, `payment_update.rs:1021`.
- `amount_to_capture` must be positive and not greater than the capturable amount, except when overcapture is enabled (see R1): `crates/router/src/core/payments/helpers.rs:4356-4375`, `payments/operations/payment_capture.rs:107-118`.
- Overcapture is only allowed with manual capture: `payments/helpers.rs:1332-1350`.
- Single-use mandates reject any amount above `mandate_amount` (a missing amount rejects). Multi-use mandates compare `amount_captured + request` against `mandate_amount`, and a missing `mandate_amount` means no cap: `payments/helpers.rs:1466-1491`.

Refunds
- A refund needs the payment intent in `Succeeded` or `PartiallyCaptured`, and is refused after a post-capture void: `crates/router/src/core/refunds.rs:428-449`.
- Refund amount defaults to the captured amount when the request has none, and must be positive: `refunds.rs:452-465`.
- Refund net amount = refund amount + surcharge amount: `crates/hyperswitch_domain_models/src/refunds.rs:31-33`.
- Remaining refundable = amount captured minus the net amounts of all refunds except those in `Failure` or `TransactionFailure`. A `Pending` or `ManualReview` refund still reserves its amount: `crates/hyperswitch_domain_models/src/refunds.rs:44-70`, `crates/router/src/core/utils/refunds_validator.rs:53-71`.
- Refunds older than `conf.refund.max_age` days are refused: `refunds_validator.rs:74-84`, `refunds.rs:1744-1751`.
- Maximum number of refund rows per payment attempt is `conf.refund.max_attempts`. The count includes failed refunds: `refunds_validator.rs:87-94`, `refunds.rs:1763-1767`.
- The `merchant_id` in a refund request must equal the authenticated processor account: `refunds.rs:1711-1722`.

Payouts
- Fulfilment is allowed only from `RequiresFulfillment` and not from a terminal state: `crates/router/src/core/payouts.rs:1110-1120`.
- Payouts are loaded by merchant id and payout id, then checked against the profile of the caller: `payouts.rs:3919-3929`. A create request whose `merchant_id` differs from the authenticated merchant is refused: `payouts.rs:3931-3938`.

API keys
- Keys are stored only as a keyed hash (`api_keys.rs:78-`), the hash key must be non-empty (`configs/validations.rs:151`), and an expired key is refused (`services/authentication.rs:640-646`).

Webhooks
- If the connector marks source verification as mandatory and verification fails, the webhook is rejected: `crates/router/src/core/webhooks/incoming.rs:566-574`.
- If verification is not mandatory and fails, the webhook is accepted but the platform syncs the status with the connector instead of trusting the payload. Such webhooks are rate limited per merchant, profile and MCA: `incoming.rs:575-583`.

## 3. Main flows

1. Create and confirm a payment: intent created, then confirm picks the connector (routing), authorizes, and writes the attempt. Auto-retry may follow on failure (see R3).
2. Capture: manual or manual multiple. Each manual multiple capture is a `capture` row in state `Started`, inserted before the connector call: `payments/operations/payment_capture.rs:166-183`. The route holds a lock on the payment id while it reads capture history and validates (comment at `payment_capture.rs:153`).
3. Refund: `POST` refund. The route takes a Redis-backed lock on the payment id before the handler runs (`routes/refunds.rs:16-32`, `routes/refunds.rs:71-77`). Core creates a `Pending` refund row under that lock, then calls the connector (`core/refunds.rs:1677-1846`, `trigger_refund_to_gateway` at `refunds.rs:504-`). Status is updated from the response, and a scheduler task syncs pending refunds (`refunds.rs:2598-2698`).
4. Payout: create, then fulfil (`payouts.rs:1087-1181`), with GSM-driven retry (see R3).
5. Webhook intake: connector webhook, source verification (mTLS, source IP, connector check), then either a direct state update or a connector sync (`webhooks/incoming.rs`, `webhooks/source_verification.rs`).
6. Admin: merchants, profiles, MCAs, API keys, users. Routes use admin, org-admin or JWT auth, with a few intentional exceptions (see R9).

## 4. Ranked risks

Ranking reflects potential money loss or data exposure first, then likelihood from the code. Each risk lists evidence.

### R1. Overcapture disables the capturable-amount check, and the router sets no upper bound (High)

Evidence
- `crates/router/src/core/payments/operations/payment_capture.rs:107-118`: when `is_overcapture_enabled` is true, `validate_amount_to_capture` is skipped entirely. That function is the only place that compares `amount_to_capture` with `amount_capturable`.
- `crates/router/src/core/payments/helpers.rs:4356-4375`: the same function also holds the `amount_to_capture > 0` check. So with overcapture on, a zero or negative capture amount is not refused here. **verify**: I found no other positive-amount check in `payment_capture.rs` lines 85-185, but did not trace the connector capture flow.
- The only upper bound found is connector-specific, in the Stripe transformer (`crates/hyperswitch_connectors/src/connectors/stripe/transformers.rs`). A connector that does not enforce its own limit would let a merchant capture more than was authorized.
- Overcapture is switched on by the request, or by `always_enable_overcapture` at profile level, when the connector supports it: `payments/operations/payment_confirm.rs:1704-1708`, `payment_create.rs:1311-1312`.

Impact: customer charged above the authorized amount, or a negative capture recorded.

### R2. Connector-amount integrity can be relaxed per merchant by runtime config (High if enabled, default off)

Evidence
- `crates/router/src/core/configs/dimension_config.rs:1473-1483`: `accept_payment_amount_mismatch` is a superposition/DB-backed bool, default `false`, scoped by processor merchant id and payment method type.
- `crates/router/src/core/utils.rs:661-675`: resolved per payment; without a payment method type, the check stays strict.
- Used in `payments/transformers.rs:2332` and `payments/flows/authorize_flow.rs:257-274`, `capture_flow.rs:107-129`, `psync_flow.rs:121-167`.

Impact: when true, a connector reporting a different amount from the order is accepted. Turning it on is a financial control change made outside the code, and nothing in the code audits who changed it. **verify**: who can write this config, and whether changes are logged.

### R3. Automatic retry can send a second charge or payout to another connector (High, double-charge risk)

Evidence
- `crates/router/src/core/payments/retry.rs:147-263`: the loop retries while the GSM decision (from the gateway status map of the last error code) is `Retry`, and picks the next connector from the routing list. Off-session (MIT) payments reuse the mandate on the next connector (`retry.rs:191-213`).
- `crates/router/src/core/payouts/retry.rs:30-98` (multi connector) and `retry.rs:102-166` (single connector): the same pattern for payouts. The single-connector loop stops when the GSM value repeats (`retry.rs:122-125`).
- The code does not distinguish "connector declined" from "connector timed out but charged". The decision depends only on the error-code mapping, which is external data.

Impact: an error mapped to `Retry` while the first attempt actually settled gives a second charge (payments) or a second payout. **verify**: the GSM mappings for timeout and unknown codes in the shipped configuration.

### R4. Unchecked i64 arithmetic on MinorUnit (Medium)

Evidence
- `crates/common_utils/src/types.rs:542-575`: `Add`, `Sub` and `Sum` for `MinorUnit` use plain `self.0 + a2.0`, `self.0 - a2.0`, `fold(Self(0), |a, b| a + b)`.
- `Cargo.toml:49-61`: release profiles do not set `overflow-checks`, so Rust's default for release (wrap silently) applies.
- Used by refund net amounts (`hyperswitch_domain_models/src/refunds.rs:31-33`, `57-58`) and the remaining refundable calculation (`refunds.rs:60`).

Impact: an overflow would wrap and could make `exceeds_remaining_refundable_amount` return false. Payment amounts are capped by `MAX_ALLOWED_AMOUNT` (helpers.rs:1612-1628), and refund amounts must be at or below the captured amount, so the practical reach is small. The surcharge amount on a refund comes from surcharge calculation, and its bounds were not traced. **verify**: surcharge inputs for partial refunds.

### R5. A connector 2xx error response marks the refund Failure, which releases its reserved amount (Medium)

Evidence
- `crates/router/src/core/refunds.rs:1390-1396`: for an error response with a 2xx status, the refund becomes `Failure`. Other status codes leave the status unchanged. Timeouts are kept (`refunds.rs:1398-1401`).
- `hyperswitch_domain_models/src/refunds.rs:50-56`: `Failure` and `TransactionFailure` are excluded from the refundable total, so the merchant can refund that amount again.

Positive control: exhausted sync retries with no connector refund id move the refund to `ManualReview` (`refunds.rs:2655-2693`), and `ManualReview` still reserves its amount.

Impact: if a connector returns a 2xx error for a refund that actually settled, the reserved amount is released and a second refund is possible. **verify**: connector behaviour for 2xx error bodies.

### R6. Multi-use mandate cap has no upper bound when `mandate_amount` is missing, and the balance check is not locked across payments (Medium)

Evidence
- `crates/router/src/core/payments/helpers.rs:1477-1490`: `mandate_amount.map(...).unwrap_or(false)`, so a multi-use mandate without an amount is unlimited. The single-use branch at `helpers.rs:1466-1476` uses `unwrap_or(true)`, so it fails closed. The asymmetry may be intended.
- `amount_captured` is read here and updated later. The payment route lock is keyed on the payment id (`routes/payments.rs`), so two different payments on the same mandate can pass the check at the same time. **verify**: whether mandate updates take a separate lock.

### R7. Webhook source verification falls back to connector sync, and mTLS or IP checks can be configured away (Medium-low)

Evidence
- `crates/router/src/core/webhooks/source_verification.rs:60-68`: a disabled but required mTLS check forces "unverified" even if the source IP matched. A verified IP or mTLS check makes the source verified.
- `incoming.rs:575-583`: unverified webhooks for non-mandatory connectors are only rate limited before the connector sync path runs. The rate limit is the only brake on unverified traffic.

Impact: an attacker can trigger connector syncs for known references, bounded by the rate limit. Direct state changes from unverified payloads were not found.

### R8. Profile scoping is skipped when the caller has no profile (Medium-low, by design)

Evidence
- `crates/router/src/core/utils.rs:2889-2911`: `validate_profile_id_from_auth_layer` returns `Ok` when the auth layer has no profile id (`(None, _)`). A profile-scoped caller is refused when the object has no profile (`(Some, None)`).
- Payouts (`payouts.rs:3919-3929`) and refunds (`refunds.rs:426`, `1112`) use the same check.

Impact: a merchant-level key sees every profile of its merchant. This is probably intended. **verify** that this matches the product's expectation of profile isolation.

### R9. Unauthenticated endpoints (Low to medium)

Evidence
- `crates/router/src/routes/user.rs:1268-1285`: `authorize_token` uses `InternalMerchantIdProfileIdAuth(NoAuth)`. It takes a JWT in the body and returns success or failure for a permission. Blacklisted tokens are refused (`core/user.rs:4337-4346`). It works as an oracle for token validity and permissions for anyone who holds a token.
- `routes/dummy_connector.rs` routes use `NoAuth`, but the module is only registered under the `dummy_connector` feature (`routes/app.rs:846-865`). **verify** that release images do not enable that feature.
- Other `NoAuth` routes are health, feature matrix, OIDC, and some user flows (`routes/user.rs`, `routes/user/theme.rs`, `routes/webhooks.rs:190`), which are expected to be public.

### R10. Controls that held in reading (no action, for the record)

- API keys: keyed hash, non-empty hash key, expiry check (`core/api_keys.rs:78-`, `configs/validations.rs:151`, `services/authentication.rs:629-646`).
- Refund creation is serialized per payment id before balance validation (`routes/refunds.rs:16-32`).
- Multiple-capture rows are inserted before the connector call, and an insert failure is mapped to `DuplicatePayment` (`payment_capture.rs:173-178`).
- Payout merchant and profile checks (`payouts.rs:3919-3938`).
- Refund `merchant_id` must match the processor (`refunds.rs:1711-1722`).

## 5. Open questions for the team

1. Is overcapture bounded anywhere other than the Stripe transformer? If not, what caps it per connector?
2. Who can change `accept_payment_amount_mismatch`, and is each change audited?
3. Which GSM entries map timeout or unknown codes to `Retry`? Could a first attempt have settled?
4. Is a 2xx error from a connector on a refund ever a settled refund?
5. Does a multi-use mandate need a lock across payments?
6. Is merchant-level key access across profiles intended?
7. Is the `dummy_connector` feature excluded from production builds?
