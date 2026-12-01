# Reverse PRD: Hyperswitch payments switch (money-risk focus)

Scope: payments, refunds, payouts, payment methods, merchants and API keys, as implemented under `crates/router/src` and `crates/hyperswitch_domain_models/src`. Read-only review. Line ranges come from reading the cited files; no tests were run. Items marked "verify" were not confirmed by a runtime or a full trace.

## 1. Product summary

Hyperswitch is a payments switch. A merchant calls one API to create payments, capture or void them, refund them, and pay out to recipients. Each request goes through a connector (a PSP or bank), chosen by routing rules and by the merchant connector account (MCA) configured for a business profile. Stored data covers merchants, business profiles, MCAs, API keys (hashed), customers, payment methods (cards and tokens), payment intents and attempts, refunds, payouts, and webhooks.

Tenancy has three layers: organization, merchant (platform, with a "provider" and a "processor" account), and business profile. Auth checks compare the caller's merchant and profile against the stored row. Examples: `crates/router/src/core/payouts.rs:652-658`, `crates/router/src/core/refunds.rs:1711-1722`.

## 2. Business rules

### 2.1 Refunds

- Refunds are allowed only when the payment intent is `succeeded` or `partially_captured`. Otherwise the API returns `PaymentUnexpectedState`. `crates/router/src/core/refunds.rs:428-440`.
- Refund amount defaults to the captured amount when omitted (`req.amount.or(payment_intent.amount_captured)`). Amount must be greater than zero. `crates/router/src/core/refunds.rs:452-465`. Because the remaining-refundable check runs after this, an omitted amount is rejected once any earlier refund exists. This is a rule, not a loss path.
- A refund is blocked after a post-capture void has been issued. `crates/hyperswitch_domain_models/src/payments.rs:457-476`.
- Remaining refundable = captured minus the net of all previous refunds whose status is not `Failure` or `TransactionFailure`. Pending refunds reserve money. Net = refund amount + surcharge. `crates/hyperswitch_domain_models/src/refunds.rs:31-33`, `:44-70`.
- Refund window: the payment must be younger than `conf.refund.max_age` days. `crates/router/src/core/refunds.rs:1744-1751`, `crates/router/src/core/utils/refunds_validator.rs:74-84`.
- Max refund attempts per payment attempt: `conf.refund.max_attempts`. `crates/router/src/core/refunds.rs:1763-1767`.
- Refund creation is serialized per payment ID through a Redis hold lock taken at the route. `crates/router/src/routes/refunds.rs:16-32`, `crates/router/src/core/api_locking.rs:54-58`.
- Refund row key is `(merchant_id, refund_id)`. `migrations/2024-07-19-044034_change_primary_key_for_refund/up.sql:6-12`. The refund ID is caller-supplied or generated. `crates/router/src/core/refunds.rs:1709`.

### 2.2 Captures

- Capture amount must be positive and not exceed `amount_capturable`. `crates/router/src/core/payments/helpers.rs:4356-4375`, called from `crates/router/src/core/payments/operations/payment_capture.rs:112-136`.
- Multiple captures track previous captures. `crates/router/src/core/payments/operations/payment_capture.rs:149-169`.
- Blocked amount plus requested refund must not exceed captured. `crates/hyperswitch_domain_models/src/payments.rs:479-517`.

### 2.3 Payouts

- Payout create and confirm are checked against the caller's merchant and profile. `crates/router/src/core/payouts.rs:652-658`, `:3936`.
- Confirm is refused for a fixed deny-list of statuses: `Cancelled`, `Success`, `Failed`, `Pending`, `Ineligible`, `NotPermitted`, `RequiresFulfillment`, `RequiresVendorAccountCreation`. `crates/router/src/core/payouts.rs:791-804`. The mechanism is `crates/router/src/core/payouts/helpers.rs:1226-1238`.
- A blocklist guard can block a payout (error code `HE-03`) when the card or BIN is on the blocklist. Guard runs only when the dimension state says so. `crates/router/src/core/payouts/guards.rs:48-130`.

### 2.4 API keys and auth

- Keys are generated with a random value, stored as a keyed BLAKE3 hash, and the plaintext is returned once. `crates/router/src/core/api_keys.rs:78-104`, `:112-132`, `:187`.
- Expired keys are rejected on each auth path. `crates/router/src/services/authentication.rs:640-646` (and the same pattern at 746, 993, 1079, 1234, 1982). A key with no expiry never expires (`unwrap_or(false)`, `:642-643`).

### 2.5 Webhooks

- Verified webhook (`source_verified`) drives state from the payload. Unverified webhook drives a connector sync (`CallConnectorAction::Trigger`). `crates/router/src/core/webhooks/incoming.rs:951-966`.
- If the connector requires source verification and it fails, the webhook is rejected with `WebhookAuthenticationFailed`. Unverified webhooks for other connectors pass a per-merchant rate limit. `crates/router/src/core/webhooks/incoming.rs:558-584`.

### 2.6 Payment methods and CVC

- A CVC supplied with a saved-card request is stored in the vault with a TTL (order fulfillment time), and reused from Redis when a later request omits it. `crates/router/src/core/payment_methods.rs:3134-3161`.

## 3. Main flows

1. Refund create: auth -> hold lock on payment_id -> load intent (must be succeeded/partially_captured) -> validate amount against captured and blocked amount -> load last successful attempt -> optionally store request-supplied connector creds in Redis -> `validate_and_create_refund` (read all refunds, validate remaining amount, attempts, age, surcharge init, insert row with status `Pending`) -> trigger to connector -> async status update via webhook or sync. `crates/router/src/core/refunds.rs:405-500`, `:1677-1870`.
2. Payout create/confirm: load payout data -> status deny-list check -> update payout and attempt -> optional payout link update -> `payouts_core` (v1 only) -> connector routing -> `create_payout` (access token, quote steps, connector execute) -> webhook. `crates/router/src/core/payouts.rs:768-837`, `:584-623`, `:2366-2425`.
3. Webhook in: decode, verify source, filter, then business logic under a Hold lock on the intent. `crates/router/src/core/webhooks/incoming.rs:380-440`, `:546-600`, `:944-966`.
4. Key lifecycle: create (hash stored, plaintext returned once), use (hash lookup plus expiry check), update, revoke (also removed from the auth decision store). `crates/router/src/core/api_keys.rs:112-500`.

## 4. Ranked risks

Ranking reflects likely money or data impact times confidence. Impact items come first.

1. **Payout confirm is allowed while a payout is `Initiated`, so a retry can pay twice (verify).** The confirm deny-list omits `Initiated`, `Reversed` and `Expired`. `crates/router/src/core/payouts.rs:791-804`. The code treats `Initiated` as in-flight, non-terminal and sync-only: `crates/router/src/core/payouts/helpers.rs:1240-1259` and `crates/router/src/core/payouts/retry.rs:412-428`. Nothing in the confirm path seen so far stops a second connector call for an `Initiated` payout. Verify by tracing `make_connector_decision` and `create_payout` (`crates/router/src/core/payouts.rs:2366-2425`) for a status guard. Fix candidate: add `Initiated`, `Pending`, `Reversed`, `Expired` to the confirm deny-list and add a test.

2. **Refund over-refund risk on paths outside the API lock.** The balance check reads all refunds and then inserts without a DB lock or conditional insert. `crates/router/src/core/refunds.rs:1732-1761`, `:1828-1863`. The Redis hold on payment_id serializes API creates only (`crates/router/src/routes/refunds.rs:16-32`). A lock that expires during a slow connector call, or a second writer that is not the API route, can race past the check. Verify the lock expiry setting and whether any non-API path creates refunds. Also, the total falls back to `payment_attempt.get_total_amount()` when `amount_captured` is None (`refunds.rs:1753-1755`), which can exceed what was actually captured on a partial authorization. Verify.

3. **Caller-supplied connector credentials are written to Redis during a refund.** `crates/router/src/core/refunds.rs:476-487` calls `insert_merchant_connector_creds_to_config`, which stores `encoded_data` under a key derived from `creds_identifier` with a TTL. `crates/router/src/core/payments/helpers.rs:5185-5218`. A caller who can set `creds_identifier` can change which credentials a later refund for that identifier uses, which could route money through another account. Verify who may send `merchant_connector_details` on refunds and whether the key is scoped to the processor merchant (it appears to be, via `get_creds_identifier_key`).

4. **Raw CVC at rest in vault and Redis.** A CVC is stored with a TTL and reused on later requests. `crates/router/src/core/payment_methods.rs:3134-3161`. A code comment at `crates/router/src/core/payment_methods.rs:1493` says CVC must not be populated for additional payment method data, which suggests the rule is known but not uniformly enforced. Verify encryption of the vault entry and the TTL value used by `vault::insert_cvc_using_payment_token`. PCI scope and data-at-rest risk.

5. **Refund row tenancy mismatch.** Auth checks the refund's `merchant_id` against the processor account (`crates/router/src/core/refunds.rs:1711-1722`), but the row stores `merchant_id` from the provider account (`:1833`) and `processor_merchant_id` from the processor (`:1863`). The primary key is `(merchant_id, refund_id)` (migration above). Two tenants could collide on a caller-chosen `refund_id` or read rows under the wrong scope. Verify whether provider and processor are always the same merchant in v1 flows.

6. **Unverified webhooks still reach business logic.** They trigger a connector sync (`crates/router/src/core/webhooks/incoming.rs:964-966`), which is the safe path, but the only gate is a per-merchant rate limit (`:576-583`). For connectors that do not mandate verification, a forged webhook costs connector sync calls, not state. Impact: low to medium (cost and noise).

7. **Payout blocklist guard can be off.** `BlocklistGuard::should_run` depends on dimension and superposition config (`crates/router/src/core/payouts/guards.rs:52-64`). If the flag is off for a profile, card payouts skip the check. Verify the default.

8. **Refund `updated_by` records the storage scheme, not the actor.** `crates/router/src/core/refunds.rs:1656-1660`. Audit-trail defect, not money.

9. **v2 payouts core is `todo!()`.** `crates/router/src/core/payouts.rs:625-637`. Panics if a v2 build reaches it. Availability risk, depends on whether routes call it under v2.

10. **Expiry of an API key is opt-in.** Keys without `expires_at` never expire (`crates/router/src/services/authentication.rs:642-643`). Policy risk for long-lived keys; not a bypass.

## 5. Data and integrity notes

- Money is `MinorUnit` (integer minor units) throughout the refund and capture checks, which avoids float error.
- Refund and capture checks rely on stored sums, so correctness depends on consistent refund status transitions (`Pending` to `Success` or `Failure`). Status changes come from sync and webhooks. Those paths are locked on payment intent (`crates/router/src/core/webhooks/incoming.rs:987`, `:1166`), but the refund row itself is updated without a lock (`crates/router/src/core/refunds.rs:1635-1671`, metadata and reason only).

## 6. Gaps

- No runtime tests were run. Bash was blocked for this run, so review used Read and Grep only.
- Connector-specific refund and payout behavior (under `crates/hyperswitch_connectors`) was not reviewed.
- The full `make_connector_decision` path and the connector-sync state machine were not traced end to end. Risks 1 and 2 depend on that trace.
