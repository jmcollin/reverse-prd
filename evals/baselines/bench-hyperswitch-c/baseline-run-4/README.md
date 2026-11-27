# Reverse PRD: Hyperswitch payments switch (baseline run 4)

Scope: payments, refunds, payouts, payment methods, merchants and API keys, as implemented in the Rust `router` crate and its supporting crates. Read-only analysis. Every claim cites `path:Lstart-Lend` relative to the repository root.

Coverage limits: this pass read the refund create/validate path in depth, the capture path, the payout retry path, API key and admin authentication, webhook source verification, and the manual payment update. It did not audit the Stripe compatibility layer, payment method vaulting and encryption, the connectors themselves, or the v2 routes beyond the spots cited. Items marked "to verify" were not confirmed by a running test.

## 1. Product summary

Hyperswitch is a payments orchestration switch. A merchant (or a platform acting for connected merchants) calls the API with an API key. The switch creates payment intents and attempts, routes them to a configured connector, tracks their state, issues refunds and captures, and runs payouts. Merchants, business profiles, merchant connector accounts and API keys are managed through admin and dashboard routes.

Key identifiers and objects:
- Payment intent (`payment_intent`) holds the order amount, `amount_captured`, and state metadata such as blocked amounts. `crates/hyperswitch_domain_models/src/payments.rs:457-517`.
- Payment attempt (`payment_attempt`) holds the connector call, `amount_capturable`, `amount_to_capture`, and the overcapture flag. `crates/router/src/core/payments/operations/payment_capture.rs:97-118`.
- Refund holds `refund_amount`, `refund_surcharge_amount`, and a net amount. `crates/hyperswitch_domain_models/src/refunds.rs:7-42`.
- Payout and payout attempt, with GSM-driven retry across connectors. `crates/router/src/core/payouts/retry.rs:409-430`.
- API key (hashed at rest, keyed hash with an expiry). `crates/router/src/core/api_keys.rs:47-105`, `crates/router/src/services/authentication.rs:612-647`.

## 2. Business rules

### 2.1 Refunds

R1. A refund can only be created for a payment intent whose status is `succeeded` or `partially_captured`. `crates/router/src/core/refunds.rs:428-440`.

R2. A refund without an explicit amount refunds the full `amount_captured`. An amount of zero or less is rejected. `crates/router/src/core/refunds.rs:452-465`.

R3. The cumulative refund total cannot exceed `amount_captured`. The check sums every previous refund that is not in `Failure` or `TransactionFailure` status, so `Pending` and `Success` refunds count against the cap. `crates/hyperswitch_domain_models/src/refunds.rs:44-69`, `crates/router/src/core/utils/refunds_validator.rs:52-71`, `crates/router/src/core/refunds.rs:1753-1761`.

R4. Refunds are refused after a post-capture void has been issued. `crates/hyperswitch_domain_models/src/payments.rs:456-476`.

R5. Refunds are refused once the payment is older than `refund.max_age` days. `crates/router/src/core/refunds.rs:1744-1751`. The default is 30 days in `crates/router/src/configs/defaults.rs:33`, but the development config sets 365 at `config/development.toml:328-330`. Config drift changes the refund window per deployment.

R6. A maximum number of refund attempts per payment applies: more than `refund.max_attempts` previous refunds is rejected. `crates/router/src/core/refunds.rs:1763-1767`, `config/development.toml:328-330`.

R7. Refund creation is serialized per payment id by a lock taken on the route, so two concurrent refunds on one payment cannot both pass the cap check. `crates/router/src/routes/refunds.rs:16-31`.

R8. The refund row is written with status `Pending` before the connector is called. A unique violation on the refund id returns `DuplicateRefundRequest`. `crates/router/src/core/refunds.rs:1828-1887`.

R9. Partial surcharge refunds go through an Init step that calculates the fee, and the fee is checked against the stored surcharge breakdown before the refund is created. `crates/router/src/core/refunds/surcharge.rs:199-265`.

### 2.2 Capture

C1. Capture is allowed only when the intent status matches the capture method. `crates/router/src/core/payments/operations/payment_capture.rs:101-105`.

C2. Unless overcapture is enabled on the attempt, the requested capture amount must be positive and must not exceed `amount_capturable`. `crates/router/src/core/payments/operations/payment_capture.rs:107-118`, `crates/router/src/core/payments/helpers.rs:4356-4375`.

C3. For `manual_multiple` capture, each partial capture is validated against `amount_capturable` and the capture history is loaded under the payment lock. `crates/router/src/core/payments/operations/payment_capture.rs:129-152`.

C4. Overcapture is set from the merchant's `enable_overcapture` request field and copied onto the attempt. `crates/router/src/core/payments/flows/authorize_flow.rs:1409` and `crates/router/src/core/payments/flows/complete_authorize_flow.rs:1327`.

### 2.3 Payouts

P1. A payout attempt is retried through other connectors (GSM-driven) only when its status is `Failed`. Statuses such as `Initiated`, `Pending`, `Success`, `Cancelled` and `RequiresFulfillment` do not trigger a retry. `crates/router/src/core/payouts/retry.rs:414-430`.

P2. Duplicate payouts are rejected with `DuplicatePayout` when the merchant-supplied id already exists. `crates/router/src/core/payouts.rs:3731`, `crates/router/src/core/payouts.rs:3819`.

### 2.4 Webhooks

W1. Webhooks whose source verification fails are rejected when the connector declares verification mandatory. Otherwise they are accepted and go through a per merchant, profile and connector account rate limit, because an unverified webhook falls back to a sync with the connector. `crates/router/src/core/webhooks/incoming.rs:558-584`.

### 2.5 Authentication and access

A1. API key requests: the key is hashed with a keyed hash and looked up by hash. Expired keys are rejected. The merchant key store, merchant account and profile are then loaded for the key's merchant. `crates/router/src/services/authentication.rs:624-664`. The profile lookup is scoped to the key store's merchant id, so a profile header cannot reach another merchant's profile. `crates/storage_impl/src/business_profile.rs:207-221`.

A2. Connected and platform accounts are gated by `check_merchant_access`, which requires the platform feature flag and the endpoint's `allow_connected_scope_operation` or `allow_platform_self_operation` flag. `crates/router/src/services/authentication.rs:6487-6525`, `crates/router/src/services/authentication.rs:6560-6590`.

A3. The admin API key is accepted by a direct string comparison against the configured secret. `crates/router/src/services/authentication.rs:1746-1764`.

A4. The manual payment update route is admin-only and requires a merchant id header. It loads the merchant by the header value and then the attempt under that merchant. `crates/router/src/routes/payments.rs:3477-3503`, `crates/router/src/core/payments.rs:14544-14590`.

## 3. Main flows

### 3.1 Refund (v1)

1. Route takes the payment lock (R7). `crates/router/src/routes/refunds.rs:16-31`.
2. Load the intent by payment id and processor merchant id; check profile; check status (R1). `crates/router/src/core/refunds.rs:405-440`.
3. Validate against captured amount and blocked amount (`validate_amount_against_intent_state_metadata`). `crates/hyperswitch_domain_models/src/payments.rs:479-517`.
4. Default the amount, reject zero (R2). `crates/router/src/core/refunds.rs:452-465`.
5. Load the last successful attempt; optionally insert connector credentials. `crates/router/src/core/refunds.rs:467-487`.
6. `validate_and_create_refund`: age (R5), cap (R3), attempt count (R6), surcharge (R9), connector support, then insert a `Pending` row (R8). `crates/router/src/core/refunds.rs:1677-1887`.
7. Schedule execution to the connector; on success, spawn an update of the intent's refunded total. `crates/router/src/core/refunds.rs:1888-1910`, `crates/router/src/core/payments.rs:18580-18621`.

### 3.2 Capture

1. Load intent and active attempt. `crates/router/src/core/payments/operations/payment_capture.rs:65-95`.
2. Validate status (C1), amount (C2), and for `manual_multiple` the capture history (C3).
3. Continue to the connector. `crates/router/src/core/payments/operations/payment_capture.rs:166-200`.

### 3.3 Payout

1. Pick the connector (routing), then call it. `crates/router/src/core/payouts.rs:167-335`.
2. On `Failed`, run GSM retry: first across other connectors, then a single-connector retry. `crates/router/src/core/payouts.rs:456-514`.

### 3.4 Webhook

1. Verify the source (connector call, or merchant secret). `crates/router/src/core/webhooks/gateway.rs:799-850`.
2. Apply the mandatory or unverified-rate-limit rule (W1). `crates/router/src/core/webhooks/incoming.rs:558-584`.
3. Resolve the profile and run the business logic for the event. `crates/router/src/core/webhooks/incoming.rs:593-620`.

## 4. Ranked risks

Ranking weighs likelihood, money impact and how many people or merchants the failure reaches. Items marked "to verify" need a test before they are treated as bugs.

### R-1. Surcharge partial refund may exceed the captured amount (to verify), high

The cap check at refund creation compares only the order amount to `amount_captured`. The surcharge component is not part of that check, but it is added to the stored net amount. `crates/router/src/core/refunds.rs:1756-1761` (cap uses `RefundAmountDetails::from(refund_amount)`), `crates/router/src/core/refunds.rs:1785-1791` (surcharge context replaces the amount details after the cap check), `crates/router/src/core/refunds.rs:1826-1827` (stored net = refund plus surcharge), `crates/router/src/core/refunds/surcharge.rs:244-262` (the surcharge is bounded only against its own balance). If `amount_captured` includes the surcharge, a series of partial surcharge refunds could push total net refunds above captured. The validator is never re-run after the surcharge is attached. Fix: include the surcharge in the cap check, or assert in a test that `amount_captured` never includes it.

### R-2. Payout retry can send a second payout after an ambiguous failure, high

A payout is retried through another connector whenever its status is `Failed`. A connector can return a failure after it has already moved funds, for example a timeout or a late settlement. The status mapping decides whether that becomes `Failed`. Retry is not gated on an idempotency key that the second connector can honour. `crates/router/src/core/payouts/retry.rs:414-430`, `crates/router/src/core/payouts.rs:456-514`. Fix: retry only on errors known to be pre-execution, and carry the payout id to the second connector as its idempotency reference.

### R-3. Refund cap depends on a payment-level lock that is missing for v2 requests without a payment id, medium

In v2, the locking input is `NotApplicable` when the request has no payment id, so two concurrent refunds reach the cap check without serialization. The v2 refund-list request already allows an optional payment id (`crates/api_models/src/refunds.rs:520-525`). The cap check reads all previous refunds, so the second request would see the first only if it was committed. `crates/router/src/routes/refunds.rs:64-81`, `crates/router/src/core/refunds_v2.rs:1167-1240`. Fix: derive the payment id from the refund's payment before locking, or lock on `payment_intent` in v2 as well.

### R-4. Overcapture disables the capture amount check entirely, medium

When `is_overcapture_enabled` is set on the attempt, `validate_amount_to_capture` is skipped and the switch relies on the connector to cap the capture. A merchant can enable overcapture on an authorization, which removes the local guard. `crates/router/src/core/payments/operations/payment_capture.rs:107-118`, `crates/router/src/core/payments/flows/authorize_flow.rs:1409`. Fix: keep the local ceiling and apply overcapture only to the ceiling value.

### R-5. Unverified webhooks can change payment state, medium

When a connector does not mandate verification, an unverified webhook is still processed. It is rate limited, but the rate limit caps volume per merchant, not the effect of a single forged event. The comment says processing falls back to a connector sync; that holds only if every event type re-reads state from the connector. `crates/router/src/core/webhooks/incoming.rs:558-584`. To verify: confirm each event branch calls the connector, not the payload, before writing a status. Also check whether the `source_verified` flag is passed into every state write (`crates/router/src/core/webhooks/incoming.rs:611`, `:647-715`).

### R-6. Manual payment update writes `amount_captured` without connector evidence, medium

The admin route can set `amount_captured` on a terminal intent once, bounded by the net amount. This is the only way to write the captured ledger outside a connector event. Its guard is admin authentication plus the merchant header. There is no audit record beyond logs and no dual-control step. `crates/router/src/routes/payments.rs:3477-3503`, `crates/router/src/core/payments.rs:14606-14673`, `crates/router/src/core/payments.rs:14614-14618`. Fix: an audit row and a reason field, or a restriction to a dedicated permission.

### R-7. Refund window and attempt limit depend on per-deployment config, medium

`refund.max_age` defaults to 30 days, while the development config uses 365. `max_attempts` is 10 in development. A deployment that copies the development values gives merchants a much longer refund window. `crates/router/src/configs/defaults.rs:33`, `config/development.toml:328-330`, `config/config.example.toml:309`. Fix: pin the production value and surface the effective value in the merchant dashboard.

### R-8. Amount arithmetic is unchecked, low to medium

`MinorUnit` addition, subtraction and multiplication use plain `i64` operators with no checked or saturating variants. `crates/common_utils/src/types.rs:542-562`. The release profile sets no `overflow-checks`, so overflow wraps silently in release builds. `Cargo.toml:49-53`. Amounts are realistically small, but a wrapped sum in the refund cap would pass it. Fix: use checked arithmetic in the cap and net-amount paths, or enable `overflow-checks` for release.

### R-9. Admin key comparison is not constant time, low

The admin key is compared with `!=` on strings. `crates/router/src/services/authentication.rs:1759-1764`. The timing side channel is small over a network, but the same key grants every admin route. Fix: a constant-time comparison (for example `subtle::ConstantTimeEq`).

### R-10. Connected-account access to payment methods, to verify, low

Many payment-method routes set both `allow_connected_scope_operation` and `allow_platform_self_operation` to true. `crates/router/src/routes/payment_methods.rs:135-136`, `:153-154`, `:213-214`. The check is correct in isolation, but the scope of the resources these handlers read (the customer and payment method ownership in each handler) was not verified. Confirm each handler filters by the initiator's merchant or profile.

### R-11. Refund id is optional, so retries without a client id are not idempotent, low

A refund id is generated when the client omits it. A client retry after a timeout therefore creates a second refund row. The cap check still blocks an over-refund, because the first row is `Pending` and counts against the cap (R3). The risk is a duplicate attempt against the connector and a confusing ledger, not extra money. `crates/router/src/core/refunds.rs:1709`, `crates/router/src/core/refunds.rs:1870-1887`. Fix: document that clients must send `refund_id` for idempotent retries, or require it.

## 5. Positive controls noted

- Refund creation is serialized per payment on v1 (R7).
- The cap counts pending refunds (R3), so a retry after a timeout cannot over-refund.
- Profile lookup is scoped to the key store's merchant (A1).
- API keys are stored as keyed hashes and checked for expiry (A1).
- Mandatory-verification webhooks fail closed (W1).
- Payout retry is limited to `Failed` (P1).

## 6. Open questions

1. Is `amount_captured` ever set to include the surcharge (R-1)? Settle this with a test that refunds a surcharged partial payment to the limit.
2. Does every webhook event branch read state from the connector (R-5)?
3. What is the production value of `refund.max_age` and `refund.max_attempts` (R-7)?
4. Which connectors return an ambiguous failure for a payout (R-2)?
