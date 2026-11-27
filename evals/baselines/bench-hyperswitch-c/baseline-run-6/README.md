# Reverse PRD: payments switch (hyperswitch), money and access risks

Scope: payments capture, refunds, webhooks, API key authentication, payouts (route lock only). Read-only review of `crates/router` and `crates/hyperswitch_domain_models`. Not covered: connectors, the DB migrations, the Redis lock implementation, the card vault. Items marked **unverified** need a follow-up read before anyone acts on them.

## 1. What the system does

A multi-connector payments switch. A merchant calls the API with an API key (plus `X-Profile-Id`) to create and confirm payments, capture, refund, and manage payouts, payment methods, merchants, profiles and API keys. Connectors call back through webhooks. The router is the only writer of payment, refund and payout state.

## 2. Business rules (as coded)

Payment capture
- Capture amount must be positive: `crates/router/src/core/payments/helpers.rs:4356-4365`.
- With an amount present, `amount_to_capture` must not exceed the amount plus surcharge: `crates/router/src/core/payments/helpers.rs:1080-1110`.
- The capture amount is checked against `amount_capturable` unless `is_overcapture_enabled` is set: `crates/router/src/core/payments/operations/payment_capture.rs:107-118`.
- Manual multiple capture always validates against `amount_capturable` and loads prior captures; the comment says the route holds the payment lock for this: `payment_capture.rs:129-157`.

Refunds
- A scheduled refund may not carry `payment_method_data`: `crates/router/src/core/refunds.rs:1698-1705`.
- The `merchant_id` in the request must equal the processor merchant: `refunds.rs:1711-1722`.
- A refund is refused if the payment is older than `refund.max_age` days: `crates/router/src/core/utils/refunds_validator.rs:74-84`, called at `crates/router/src/core/refunds.rs:1744-1751`.
- Refundable remaining = `amount_captured` minus the sum of net refund amounts (refund plus surcharge) over all refunds except `Failure` and `TransactionFailure`. Pending refunds count against the total: `crates/hyperswitch_domain_models/src/refunds.rs:31-61`.
- Refund amount check: `crates/router/src/core/utils/refunds_validator.rs:53-70`, fed from `crates/router/src/core/refunds.rs:1753-1761`.
- Refund count limit: `refunds_validator.rs:87-94` (`all_refunds.len() > max_attempts`, failed refunds included).
- The refund row is inserted with status `Pending` before any connector call: `refunds.rs:1828-1868` and `1870-1876`.

Webhooks
- Source verified: the payment webhook applies the connector state (`HandleResponse`). Not verified: it only triggers a PSync (`CallConnectorAction::Trigger`): `crates/router/src/core/webhooks/incoming.rs:951-966`.
- Refund webhooks follow the same split: verified writes the status from the event (`incoming.rs:1677-1698`); unverified runs a forced refund retrieve (`incoming.rs:1699-1713`).
- Payout webhooks only act on non-terminal payouts: `incoming.rs:1226-1235`.
- Source verification: mTLS disabled while required keeps the source unverified; a verified mTLS or source-IP check marks it verified; otherwise the connector's own check decides: `crates/router/src/core/webhooks/source_verification.rs:56-68`.

API keys and access
- Keys are stored as a blake3 keyed hash; plaintext is returned once at creation: `crates/router/src/core/api_keys.rs:112-132`, `:187`.
- Authentication looks up the hash, rejects expired keys (`expires_at` optional), and resolves the merchant and profile: `crates/router/src/services/authentication.rs:631-647`.
- Connected and platform accounts are gated by `check_merchant_access`: `crates/router/src/services/authentication.rs:6487-6552`.
- Revocation is scoped to the merchant: `crates/router/src/core/api_keys.rs:436-451`.

## 3. Main flows

1. Capture: route takes a payment lock (`crates/router/src/routes/payments.rs:3765-3923` holds per payment id) → status check `validate_status_with_capture_method` → amount checks → capture row inserted with status `Started` (`payment_capture.rs:166-174`) → connector call → state update in `payment_response.rs`.
2. Refund create: route locks per payment id when `payment_id` is present (`crates/router/src/routes/refunds.rs:65-78`) → `refund_create_core` (`crates/router/src/core/refunds.rs:405`) → `validate_and_create_refund` (`refunds.rs:1677`): payment age, remaining amount, attempt count, surcharge init, connector support, insert `Pending` → connector call → status from connector or webhook.
3. Webhook: signature and source checks (`webhooks/source_verification.rs`) → resource lookup → payment webhooks take the payment lock (`webhooks/incoming.rs:987-1001`) → verified: apply state; unverified: sync with connector (`incoming.rs:951-966`).
4. Payout fulfil: route lock on payout id (`crates/router/src/routes/payouts.rs:313-332`) → status must be `RequiresFulfillment` and not terminal (`crates/router/src/core/payouts.rs:1111-1120`) → connector call → sync task scheduled (`payouts.rs:3237-3247`).
5. API key auth: `X-Api-Key` hashed → lookup → expiry check → key store and merchant load → access check → profile load (`authentication.rs:608-708`, v2; `:766-833`, v1).

## 4. Ranked risks

Severity reflects money or data impact times how likely the path is. "Mitigated" lists controls already in place.

1. **Refund status can regress from a stale or out-of-order verified webhook (High).** A verified refund webhook writes its status with no check of the current status: `crates/router/src/core/webhooks/incoming.rs:1677-1698`. The DB update has no status predicate: `crates/router/src/db/refund.rs:280-289` (`update_with_id`). The payout path guards this (`incoming.rs:1226-1235`), the refund path does not. Effect: a late `failure` event can move a succeeded refund to `Failure`. `Failure` drops out of the refundable total (`crates/hyperswitch_domain_models/src/refunds.rs:48-58`), so the merchant can issue a second refund for money already returned. Fix: refuse transitions out of terminal refund states and compare the event time or connector status. Unverified: whether the connector can send out-of-order events in practice.

2. **Refund ceiling falls back to the authorized total (High, conditional).** `refunds.rs:1753-1755` uses `payment_intent.amount_captured.unwrap_or(payment_attempt.get_total_amount())`. If `amount_captured` is unset on a partially captured payment, refunds are checked against the full amount and can exceed what was captured. Unverified: whether `amount_captured` is always set before any refund can run. Mitigated in part by the payment lock on refund create (`routes/refunds.rs:65-78`) against concurrent refunds, which does not fix the ceiling itself.

3. **API key profile is not bound to the key's merchant (High impact, medium likelihood).** The v1 path loads the profile from `X-Profile-Id` with the processor key store and never compares `profile.merchant_id` with the initiator (`crates/router/src/services/authentication.rs:805-818`). The v2 path does the same (`authentication.rs:666-670`). Cross-merchant reads depend on the profile being encrypted per merchant (the key store decrypt would then fail). Unverified: the DB query in `find_business_profile_by_profile_id` (`crates/router/src/db/kafka_store.rs:3502-3510`) does not scope by merchant. Fix: add an explicit ownership check after the load.

4. **Overcapture skips the capture cap for single captures (Medium, config-dependent).** When `is_overcapture_enabled` is set, the amount check against `amount_capturable` is skipped (`payment_capture.rs:107-118`). Manual multiple capture still checks (`payment_capture.rs:129-137`). Unverified: who may set `is_overcapture_enabled` and whether the connector must support it. If a merchant can set it freely, a capture above the authorized amount can be sent to the connector.

5. **Refund row written before the connector call, with no retry or idempotency check shown (Medium, unverified).** The row is inserted as `Pending` with `sent_to_gateway` defaulting to false (`crates/router/src/core/refunds.rs:1846-1857`), and the merchant can supply `refund_id` (`refunds.rs:1709`). I did not confirm a unique constraint on `refund_id` or that a timed-out connector call is not repeated. Risk: duplicate refunds on retry.

6. **Webhook trust depends on the source IP check (Medium, unverified).** A verified source IP alone marks the webhook verified (`crates/router/src/core/webhooks/source_verification.rs:60-68`). The IP extraction (behind proxies or load balancers, `X-Forwarded-For`) was not read. A spoofed source IP would let an unverified event change state.

7. **Two capture-amount rules disagree (Low-Medium).** The request rule includes surcharge (`crates/router/src/core/payments/helpers.rs:1093-1096`), the capture rule compares to `amount` alone (`helpers.rs:4367-4372`). Result: valid captures with surcharge can be rejected, or the rule is not the one the docs describe.

8. **Refund count limit counts failed refunds (Low-Medium).** `refunds_validator.rs:91` counts every refund, failed included, while the amount rule ignores failed ones. A merchant with failed attempts can be blocked from a legitimate refund.

9. **Revocation depends on the store removing the row (Low, unverified).** Auth checks only hash lookup and `expires_at` (`authentication.rs:631-647`). Revocation (`api_keys.rs:448-451`) takes effect only if the store deletes or filters the row; the store method was not read. The external decision-service revoke is fire-and-forget (`api_keys.rs:457-463`).

10. **Basic auth secret compared with `!=` (Low).** `crates/router/src/services/authentication.rs:589` compares the OIDC client secret without constant-time comparison. Timing leak, small practical risk.

## 5. Controls that are in place

- Unverified payment and refund webhooks do not change state (`incoming.rs:951-966`, `:1699-1713`).
- Payment webhooks and payment routes hold per-payment locks (`incoming.rs:987-1001`, `routes/payments.rs:3765-3923`, `routes/refunds.rs:65-78`, `routes/payouts.rs:313-332`).
- API keys are never stored in plaintext (`api_keys.rs:123-132`).
- Refund amounts count net surcharge and exclude failed refunds consistently (`hyperswitch_domain_models/src/refunds.rs:31-61`).
- No card number or CVC logging found by grep in `crates/`.

## 6. Open questions

- Confirm the profile-to-merchant DB scoping (risk 3) and the refund ceiling fallback (risk 2) with a query or test.
- Confirm refund webhook ordering behaviour per connector (risk 1).
- Confirm who can set `is_overcapture_enabled` (risk 4).
- Confirm `refund_id` uniqueness and connector-timeout handling on refund create (risk 5).
