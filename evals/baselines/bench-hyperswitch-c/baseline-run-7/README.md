# Reverse PRD: money and access risks in the payments core (hyperswitch, Rust)

Scope: payments (capture, refund), refunds, payouts, API-key authentication, and the Redis locks that serialize money-moving calls. Read-only pass, about 35 targeted reads. Line ranges come from the excerpts read; ranges marked "~" were located by function start and are approximate. Items marked **verify** are inferred from code paths that were not fully traced.

## 1. Purpose and scope of the product

Hyperswitch is a payments switch. A merchant calls one API (payments, refunds, payouts, payment methods, merchants, API keys) and the switch routes the call to one of many connectors. This document covers only the money-moving core. Connector-specific transformers, analytics, and the Stripe compatibility layer are out of scope except where they touch these rules.

Relevant code:
- Refund core: `crates/router/src/core/refunds.rs` (`refund_create_core` at ~405-460, `validate_and_create_refund` at 1677-1900).
- Refund validators: `crates/router/src/core/utils/refunds_validator.rs`.
- Remaining-refundable math: `crates/hyperswitch_domain_models/src/refunds.rs:44-66`.
- Intent-level checks: `crates/hyperswitch_domain_models/src/payments.rs:457-511`.
- Payout core: `crates/router/src/core/payouts.rs` (`payouts_create_core` 695, `payouts_confirm_core` ~745), validators in `crates/router/src/core/payouts/validator.rs`.
- Capture validation: `crates/router/src/core/payments/helpers.rs:4356-4374`.
- API-key auth: `crates/router/src/services/authentication.rs` (`ApiKeyAuth` 603-710, second variant 712-835, internal merchant/profile auth ~2650-2700).
- Redis locks: `crates/router/src/core/api_locking.rs`, and their use in `crates/router/src/routes/payments.rs` (~3774-3945) and `crates/router/src/routes/payouts.rs` (323-333).

## 2. Business rules

Refund rules (all enforced in `refund_create_core` and `validate_and_create_refund`):

- R1. A refund is allowed only when the payment intent is `succeeded` or `partially_captured` (`refunds.rs` ~420-432).
- R2. Refund amount is checked against the intent's `blocked_amount` plus the requested amount, against `amount_captured` (`payments.rs:479-511`, called at `refunds.rs:443`).
- R3. Refund amount must not exceed the captured total minus the net of all previous refunds that are not in `Failure` or `TransactionFailure` (`hyperswitch_domain_models/src/refunds.rs:44-66`, `refunds.rs:1756-1760`).
- R4. If no amount is given, the refund amount defaults to `amount_captured` (`refunds.rs:452-455`). It does not default to the remaining refundable amount.
- R5. A refund is refused after a post-capture void (`refunds.rs:449`, `payments.rs:457-477`).
- R6. The payment must be younger than `conf.refund.max_age` days (`refunds_validator.rs:74-84`, `refunds.rs:1744`).
- R7. The total number of refunds on the connector transaction, including failed ones, must not exceed `conf.refund.max_attempts` (`refunds_validator.rs:87-94`, `refunds.rs:1756-1770` area).
- R8. A request-supplied `merchant_id` must equal the authenticated processor merchant (`refunds.rs` ~1700-1715).
- R9. Scheduled refunds may not carry `payment_method_data` (`refunds.rs` ~1690-1700).
- R10. `refund_id` is generated (prefix `ref`) when the client omits it. A duplicate `refund_id` is rejected by a unique-violation mapping to `DuplicateRefundRequest` (`refunds.rs:1871-1881`).

Payout rules:

- P1. Payout amount must lie between the profile's configured min and max for the currency (`payouts/validator.rs:362-382`, `384-410`).
- P2. Payout confirm is refused when the payout is already `Cancelled`, `Success`, `Failed`, `Pending`, `Ineligible`, `NotPermitted` or `RequiresFulfillment` (`payouts.rs` ~745-760).
- P3. Payout create with `confirm: true` runs the connector call right after DB entries are written (`payouts.rs:695-745`).

Capture rules:

- C1. `amount_to_capture` must be positive and not exceed `amount` (`payments/helpers.rs:4356-4374`).

Auth rules:

- A1. API keys are looked up by a keyed hash, never stored in plaintext (`services/authentication.rs:626-638`, `core/api_keys.rs` ~50-80).
- A2. Expired keys are refused (`services/authentication.rs:640-649`).
- A3. Merchant-type access is checked after lookup (`check_merchant_access`, `services/authentication.rs:6487`).

Concurrency rules:

- L1. Payment operations hold a Redis lock keyed by `payment_id` (`routes/payments.rs:3785-3806`, `3841-3945`).
- L2. Payout operations hold a Redis lock keyed by `payout_id` (`routes/payouts.rs:323-333`).
- L3. Refund routes take no API lock (no `api_locking` use in `routes/refunds.rs`).

## 3. Main flows

Refund create:
1. Load the payment intent by `payment_id` and `processor_merchant_id`. Check profile ownership against the auth layer (`refunds.rs` ~415-420).
2. Check intent status (R1), intent-level blocked amount (R2), post-capture void (R5), and default the amount (R4). Reject if amount ≤ 0.
3. Load the last successful or partially captured attempt.
4. Insert merchant connector credentials into config if provided.
5. `validate_and_create_refund`: load all refunds for the connector transaction (`refunds.rs:1732`), check order age (1744), check remaining amount (1753-1760), check attempt count, generate `refund_id`, check surcharge, insert the refund row (1871), then insert a process-tracker task so a worker runs the connector refund.
6. Connector call and status sync happen asynchronously through the process tracker. Failure statuses are written back by the sync path.

Payout create and confirm:
1. Validate the request, resolve the profile, and apply the amount config check (`payouts/validator.rs:196-220`).
2. Insert DB entries, store payout method data in the temp locker.
3. If `confirm` is true, run `payouts_core` (connector call). Confirm-only flow re-checks status (P2) under a `payout_id` lock (L2).

Payment authorization and capture: payment operations take the `payment_id` lock (L1) and validate capture amount (C1) before the connector call.

API-key request: parse the key, hash it, look up the stored key, check expiry, load the merchant key store, merchant account, and profile, check merchant access, then build auth data.

## 4. Risks, ranked

Ranking weighs likelihood, money impact, and how hard the failure is to detect.

### R-1. Concurrent refunds are not serialized, so a captured amount can be over-refunded (High, money)

Refund create takes no `api_locking` lock (L3). Every refund reads all refunds (`refunds.rs:1732`), checks the remaining amount (`refunds.rs:1756`), then inserts a new row with a fresh `refund_id` (`refunds.rs:1871`). Two requests that arrive together can both read the same remaining balance, both pass R3, and both insert. The DB unique key only covers `refund_id`, so it does not stop this.

Evidence:
- `crates/router/src/core/refunds.rs:1732-1760` (read, check).
- `crates/router/src/core/refunds.rs:1871-1881` (insert, unique on `refund_id` only).
- `crates/router/src/routes/refunds.rs` has no `api_locking` reference, while `crates/router/src/routes/payments.rs:3785-3806` does.

Verify: whether the DB has a constraint or trigger that bounds the sum of refunds per payment. None was seen in the code read. Fix candidates: take a lock keyed on `payment_id` in the refund route (as payments do), or recheck sum under a transaction with row lock on the intent.

### R-2. API-key path does not check that the requested profile belongs to the key's merchant (High, data and actions across tenants; verify)

In `ApiKeyAuth`, the profile is fetched by `profile_id` alone, not by `(merchant_id, profile_id)`:
- `crates/router/src/services/authentication.rs:666-669` (v1 block).
- `crates/router/src/services/authentication.rs:808-809` (second block).

No merchant-ownership check follows before `check_merchant_access` and `resolve_platform`. The internal path, by contrast, uses the scoped lookup `find_business_profile_by_merchant_id_profile_id` (`authentication.rs:2680`). If the key store for merchant A cannot decrypt merchant B's profile, the lookup fails, which limits exposure. That depends on how profile fields are encrypted and was not traced. If decryption succeeds for any merchant key, merchant A can act with B's profile (connectors, routing, webhook settings).

Verify: trace `find_business_profile_by_profile_id` in `crates/router/src/db/kafka_store.rs:3502` down to the diesel store to see whether the query filters by merchant or whether only decryption enforces it. Fix: add `merchant_id` to the lookup, as the internal path does.

### R-3. Refund idempotency relies on the client sending `refund_id` (High, money paid twice)

When `refund_id` is omitted, the core generates a new `ref_...` ID (`refunds.rs` ~1690-1700, `core_utils::get_or_generate_id`). A retry after a timeout without the original `refund_id` therefore creates a second refund row. The R3 check then counts the first refund only if it is already visible in the query. If the first call is still in flight, both pass. The unique-key protection (R10) works only when the client reuses an ID.

Evidence: `crates/router/src/core/refunds.rs:1871-1881`, `refunds.rs` ~1690-1700.

Fix candidates: require `refund_id` for refunds, or accept an `Idempotency-Key` header and store it with a unique constraint.

### R-4. Payout amount limits are skipped when amount or currency is missing (Medium, money out of policy)

`validate_payout_amount_against_config` only checks limits when both amount and currency are present (`amount.zip(currency)`, `payouts/validator.rs:384-410`). `amount` is optional in the request (`crates/api_models/src/payouts.rs:66`). A payout created without amount or currency bypasses the profile min/max, and the code path that later fills in the amount was not traced.

Also, `validate_payout_amount` (`validator.rs:362-382`) does not itself reject zero or negative amounts. It relies on configured `min_amount` being greater than zero. **Verify**: whether `Amount` can be negative, and what the default min is.

### R-5. Lock expiry can let a slow operation run concurrently with a second one (Medium, double processing)

Payment and payout operations rely on a Redis key with TTL `redis_lock_expiry_seconds` (`api_locking.rs`, `perform_locking_action`). If a request runs longer than the TTL, the key expires and a second request on the same `payment_id` acquires the lock while the first is still calling a connector. The Hold path retries `lock_retries` times with `delay_between_retries_in_milliseconds`, then returns `ResourceBusy` (`api_locking.rs` ~60-120). The comment on the multi-key branch says "if even 1 does match, the lock is not acquired", but the code uses `all(...)` (`api_locking.rs` ~100-110). The comment and the code disagree. The code is the correct one for "all keys must be ours", but the comment should be fixed to avoid a wrong future change.

Evidence: `crates/router/src/core/api_locking.rs` (HoldMultiple branch), `crates/router/src/routes/payments.rs:3785-3806`.

### R-6. Refund attempt cap counts failed refunds (Low, business rule that blocks legitimate refunds)

`validate_maximum_refund_against_payment_attempt` counts every refund row, including `Failure` and `TransactionFailure` (`refunds_validator.rs:87-94`). Repeated failed attempts can lock out a valid partial refund even though the money was never moved. The remaining-amount check (R3) explicitly excludes failed refunds, so the two rules disagree.

### R-7. Omitted refund amount refunds the captured total, not the remaining amount (Low, UX and retry surprise)

`refunds.rs:452-455` sets the default to `amount_captured`. After any partial refund, a request without an amount fails R3 instead of refunding the remainder. This is safe (no over-refund) but surprising, and it can cause a client retry loop.

### R-8. Intent-level blocked-amount check and refund-level check use different bases (Low, consistency)

R2 (`payments.rs:479-511`) compares `blocked_amount + requested` against `amount_captured`. R3 compares against captured minus previous non-failed refunds. Both must pass. If `blocked_amount` is stale, R2 can reject valid refunds or let through a refund that R3 would reject. Consistency here depends on how `blocked_amount` is written. Not traced.

## 5. Positive controls observed

- Payment and payout operations take per-ID Redis locks (`routes/payments.rs:3785-3806`, `routes/payouts.rs:323-333`).
- Refund rows are deduplicated by `refund_id` (`refunds.rs:1871-1881`).
- Payout confirm refuses statuses that would double-send (`payouts.rs` ~745-760).
- API keys are stored hashed (`services/authentication.rs:626-638`) and expired keys are refused (`authentication.rs:640-649`).
- Capture amount is bounded by the authorized amount and must be positive (`payments/helpers.rs:4356-4374`).

## 6. Gaps and what was not checked

- Connector webhook and refund status sync (where failure statuses are written back) were not read. Money state after a connector timeout depends on it.
- The DB schema for refunds (unique keys, constraints) was not read.
- `ApiKeyAuth` v2 block and the JWT path were only partly read.
- Stripe compatibility layer, analytics, and the `revenue_recovery` flows were not reviewed.
- Redis lock release on error paths was not traced in full.
- Tests were not read, so it is not known which of the rules above have test coverage.

## 7. Recommended next steps

1. Verify R-1 with a DB constraint check, then add a `payment_id` lock to refund create.
2. Verify R-2 by tracing the profile lookup to the diesel store. Add a merchant filter to the lookup regardless of the result.
3. Decide the `refund_id` policy (R-3) and document it for merchants.
4. Require amount and currency on payout create, or apply the limit with a default (R-4).
5. Fix the HoldMultiple comment and review lock TTL against worst-case connector latency (R-5).
