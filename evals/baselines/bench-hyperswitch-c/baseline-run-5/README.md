# Reverse PRD: Hyperswitch payments switch (risk-focused)

Scope: refunds, payments capture, payouts, API keys, webhooks. Method: code reading only, no tests run, no application files modified. Paths are repo-relative. Every finding below is from reading the cited lines; items marked "to confirm" need a runtime check or a connector-level read before acting.

## 1. What the system does (as far as the code shows)

- Merchants create payments, captures, refunds and payouts through an API. Each object is scoped by `merchant_id`, optionally by `profile_id`. API keys authenticate requests (`crates/router/src/services/authentication.rs:608-680`).
- Money moves through connectors. The switch records state in Postgres and drives connector calls through a process tracker (scheduled tasks) or inline (instant refunds).
- Inbound connector webhooks update payment, refund, dispute and authentication state (`crates/router/src/core/webhooks/incoming.rs`).

## 2. Business rules

| Rule | Where |
|---|---|
| A refund needs the payment intent in `succeeded` or `partially_captured` | `crates/router/src/core/refunds.rs:428-440` |
| Refund amount must be positive | `crates/router/src/core/refunds.rs:459-465` |
| Refund amount must not exceed captured amount minus non-failed refunds. Failed and transaction-failed refunds are excluded from the sum | `crates/router/src/core/utils/refunds_validator.rs:53-71`, `crates/hyperswitch_domain_models/src/refunds.rs:44-70` |
| Refund age is limited by `refund.max_age` days | `crates/router/src/core/refunds.rs:1744-1751` |
| Refund attempt count is limited by `refund.max_attempts` | `crates/router/src/core/utils/refunds_validator.rs:87-94`, `crates/router/src/core/refunds.rs:1763-1767` |
| Refund list `limit` is 1..100, default 10 | `crates/router/src/core/utils/refunds_validator.rs:23-25`, `:96-110` |
| Refund must be supported by the connector and payment method | `crates/router/src/core/utils/refunds_validator.rs:113-141` |
| Surcharge refunds use a two-step Init/Complete protocol, bounded by remaining order and surcharge balances | `crates/router/src/core/refunds/surcharge.rs:105-114`, `:200-265` |
| Payout amount must be inside per-profile min and max (defaults 0 and `MAX_ALLOWED_AMOUNT`) | `crates/router/src/core/configs/dimension_config.rs:747-771`, `crates/router/src/core/payouts/validator.rs:362-412` |
| Payout ID is unique per merchant | `crates/diesel_models/src/schema.rs:1570`, `crates/router/src/core/payouts/validator.rs:115-142` |
| API key expires only if it has an `expires_at` | `crates/router/src/services/authentication.rs:640-647` |
| API keys are stored as BLAKE3 keyed hashes; plaintext is shown once | `crates/router/src/core/api_keys.rs:54-108`, `:112-134` |
| Refund `sent_to_gateway` gates re-execution | `crates/router/src/core/refunds.rs:2499-2502` |

## 3. Main flows

**Refund create** (`refund_create_core`, `crates/router/src/core/refunds.rs:405-500`)
1. Load the payment intent, check status and profile scope (`:416-426`, `crates/router/src/core/utils.rs:2889-2912`).
2. Check against blocked amount metadata (`:442-447`) and post-capture void (`:449`).
3. Default amount to the captured amount when none is given (`:452-456`).
4. Load last successful attempt and merge connector details (`:467-487`).
5. `validate_and_create_refund` (`:1700-1900`): read all refunds (`:1732-1739`), check age, amount and count (`:1744-1767`), run the surcharge path (`:1772-1791`), check connector support (`:1808-1812`), insert the refund as `Pending` (`:1828-1887`).
6. `schedule_refund_execution` (`:2480-2530`): if the refund is `Pending`, not yet sent, and has no process-tracker row, either schedule `EXECUTE_REFUND` or call the connector now via `trigger_refund_to_gateway` (`:504-600`).
7. The connector result is written back (`:823-843`), with `sent_to_gateway: true` set in the same update.

**Inbound webhook** (`crates/router/src/core/webhooks/incoming.rs:~370-430`)
- Source verification combines mTLS, a source-IP allowlist and the connector's own signature check (`crates/router/src/core/webhooks/source_verification.rs:60-68`, `ip_verification.rs:51-110`).
- Verified sources update refund and payment state. Unverified ones are not trusted (`incoming.rs:1677`, `:2028`, `:3158`, `:3284`).

**API key auth** (`crates/router/src/services/authentication.rs:608-680`)
- Hash the presented key, look it up by hash, check expiry, load the merchant key store, merchant account and profile, then check merchant access.

**API key create** (`crates/router/src/core/api_keys.rs:112-150`)
- Generate a random key with an environment prefix, store its keyed hash and first 12 characters as prefix, spawn an expiry tracker if an expiry was given.

**Payout create** (`crates/router/src/core/payouts.rs:2366`, validator `crates/router/src/core/payouts/validator.rs:115-412`)
- Check ID uniqueness, then profile-scoped amount limits, then the connector path.

## 4. Ranked risks

Ranking uses money impact first, then data integrity, then access. Confidence is in brackets.

### R1. Over-refund under concurrent requests (money lost) [high]

The refund cap is checked against a snapshot read, then the refund row is inserted with no lock or conditional write.

- Read: `crates/router/src/core/refunds.rs:1732-1739` loads `all_refunds`.
- Check: `crates/router/src/core/refunds.rs:1753-1761` and `crates/router/src/core/utils/refunds_validator.rs:53-71`.
- Insert: `crates/router/src/core/refunds.rs:1870-1887`. The only unique violation handled is a duplicate `refund_id` (`:1879-1880`, key in `crates/diesel_models/src/schema.rs:1655`). Two refunds with different IDs, sent at the same time, can both pass the check.
- No lock or serialisable transaction around the read-check-insert was found in `crates/router/src/core/refunds.rs` (grep for `lock`, `idempot` and `unique` returned only the duplicate handling).

Fix direction: a conditional insert or a row lock on the payment attempt or intent while the cap is checked and the row is written.

### R2. Refund sent to the connector twice after a crash or timeout (paid twice) [high]

`sent_to_gateway` is set to `true` only after the connector returns (`crates/router/src/core/refunds.rs:823-843`). Until then the row stays `Pending` with `sent_to_gateway = false`.

- The execute gate is `(sent_to_gateway == false, no process row)` (`crates/router/src/core/refunds.rs:2499-2502`). The process-row ID is deterministic (`:2489-2497`).
- If the process dies, or the connector call times out, after the money moved but before the update is written, a retry sees `false` and sends a second refund.
- The sync path repeats the same trigger for `(false, Pending)` (`crates/router/src/core/refunds.rs:2791-2829`).

To confirm: whether connectors use idempotency keys on refunds (for example, the refund ID). If they do, the risk drops sharply. Not checked in this pass.

### R3. Webhook source verification by IP allowlist overrides the connector signature check (forged state changes) [high if the IP header is spoofable, medium otherwise]

`resolve_source_verified` returns `true` when the IP check passes, even if the connector's own signature check failed (`crates/router/src/core/webhooks/source_verification.rs:60-68`). The IP comes from a configurable header (`crates/router/src/core/webhooks/ip_verification.rs:80-105`; the header name is config-driven, so trust depends on the proxy overwriting it). A trusted source then updates refund and payment state (`crates/router/src/core/webhooks/incoming.rs:406`, `:1677`, `:2028`).

- Elsewhere, `realip_remote_addr()` is used (`crates/router/src/routes/payments/helpers.rs:44`, `crates/router/src/routes/payouts.rs:673`), which honours `X-Forwarded-For` when present. This suggests the platform does not strip client-supplied forwarding headers. To confirm at the ingress.
- IP verification is off by default (`ip_verification.rs` comment, `source_verification.rs:96-98`), so this only bites where a deployment turns it on.

### R4. Surcharge refund rules reject the final refund and mis-route full refunds [medium-high, business-rule bug]

- `validate_surcharge_order_amount` rejects `requested >= remaining` (`crates/hyperswitch_domain_models/src/refunds.rs:270-277`). A refund that exactly drains the remaining order amount is refused, with a message that says it "exceeds" the remaining amount.
- When no amount is given, `order_amount` defaults to `remaining_order_amount` (`crates/router/src/core/refunds/surcharge.rs:255-256`), so the default full refund hits the same `>=` check and fails. This applies whenever the payment has a usable surcharge and no prior failed refund (`:244-262`).
- `is_whole_order_refund` contradicts its own doc comment. The comment says "no prior non-failed refund" (`surcharge.rs:103-104`), but the code returns `true` when a prior refund failed and no amount was given (`:110-113`). The legacy single-call path is therefore taken in the opposite case from the one documented.

Effect: customers cannot fully refund surcharged payments through the default path. To confirm with a test on a surcharged intent.

### R5. Surcharge fee is checked against its own balance, not against the captured amount [medium, question]

The captured-amount check at creation uses the order amount only (`crates/router/src/core/refunds.rs:1753-1761`). The surcharge fee is checked against remaining surcharge balance only (`crates/router/src/core/refunds/surcharge.rs:132-145`). The captured amount is not checked against order plus surcharge. Whether this is intended depends on how InterPayments funds the surcharge. To confirm with the product owner.

### R6. Payout limits skipped when amount or currency is absent [medium]

`validate_payout_amount_against_config` only applies the min and max when both amount and currency are present (`crates/router/src/core/payouts/validator.rs:391-411`). If either can be omitted on create, the per-profile limit does not apply. To confirm whether the create request requires both.

Also, the default minimum is 0 (`crates/router/src/core/configs/dimension_config.rs:747-758`), so zero and negative amounts depend on the amount type to be rejected. Not verified.

### R7. API keys do not expire unless an expiry is set [medium]

`expires_at` is optional and the check passes when it is `None` (`crates/router/src/services/authentication.rs:640-647`). Creation takes `api_key.expiration.into()` with no default (`crates/router/src/core/api_keys.rs:132`). A key created without an expiry lives until deleted. Revocation behaviour was not read.

### R8. Merchant-level keys see every profile's records [low, probably by design]

With no profile in the auth layer, the profile check is skipped (`crates/router/src/core/utils.rs:2889-2912`, branch `(None, _) => Ok(())`). This is the expected behaviour for a merchant key, but a profile-scoped JWT or key is only protected where the check is applied. Coverage of the check across all routes was not verified.

### R9. Payout ID uniqueness is check-then-insert [low, mitigated by DB key]

`validate_uniqueness_of_payout_id_against_merchant_id` reads first (`crates/router/src/core/payouts/validator.rs:115-142`), but the primary key `(merchant_id, payout_id)` (`crates/diesel_models/src/schema.rs:1570`) rejects the second insert. The residual risk is a confusing error, not a duplicate payout.

## 5. Checked and not flagged

- Refund amount `<= 0` is rejected (`crates/router/src/core/refunds.rs:459-465`).
- Surcharge fee overflow uses checked arithmetic (`crates/router/src/core/refunds/surcharge.rs:153-160`).
- The 2026-10-08 migrations that drop `payment_attempt` and `payment_intent` composite indexes (`migrations/2026-10-08-103001_*`, `migrations/2026-10-08-103002_*`) are covered by the primary keys `(attempt_id, merchant_id)` and `(payment_id, merchant_id)` (`migrations/2024-06-03-090859_make_id_as_optional_for_payments/up.sql`). Uniqueness is preserved.
- Capture amount bounds are checked in two places (`crates/router/src/core/payments/helpers.rs:4356-4375`, `crates/hyperswitch_domain_models/src/payments/payment_attempt.rs:335-344`). The two bounds were not compared against each other.

## 6. Gaps in this review

- No tests run. Findings R1, R2, R4 and R6 should each get a failing test before any fix.
- Connector idempotency behaviour (R2) and ingress header handling (R3) were not read.
- Payment confirm, capture and void state machines were only sampled, not traced end to end.
- Encryption of stored card data and the master-key handling were not reviewed.
