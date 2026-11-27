# Reverse PRD: Hyperswitch payments switch (baseline run 2)

Scope: payments (capture, refunds), payouts, API-key authentication, webhooks, and the merchant/profile access model. Read-only review of the code; no application file was changed. Paths are repo-relative. Line ranges come from the files as read; items marked "unverified" were not traced to the end and need a test or a second read before anyone relies on them.

## 1. Product summary

Hyperswitch is a Rust payments switch. A merchant calls the HTTP API with an API key. The router authenticates the key, resolves a platform/processor/provider merchant context and a business profile, then drives a payment through a connector (PSP). The main objects are payment intents and attempts, captures, refunds, payouts, payment methods, merchant accounts, business profiles, and API keys.

Money model: amounts are `MinorUnit` (integer minor units). A payment intent carries an `amount_captured`; an attempt carries `amount_capturable`. Refunds are rows linked to the attempt's connector transaction id, each with a `refund_amount`, an optional `refund_surcharge_amount`, and a net amount.

## 2. Business rules

| Rule | Where it is enforced |
|---|---|
| A refund may not push total non-failed refunds above the captured amount. Failure and TransactionFailure refunds do not count; Pending and Success do. | `crates/hyperswitch_domain_models/src/refunds.rs:44-70`, `crates/router/src/core/utils/refunds_validator.rs:53-71` |
| Refund amount defaults to the captured amount when the request has none; a zero or negative refund is rejected. | `crates/router/src/core/refunds.rs:452-465` |
| Refund count per payment attempt is capped by config. | `crates/router/src/core/refunds.rs:1763-1767`, `crates/router/src/core/utils/refunds_validator.rs:87-94` |
| Orders older than `refund.max_age` days cannot be refunded. | `crates/router/src/core/refunds.rs:1744-1751`, `crates/router/src/core/utils/refunds_validator.rs:74-84` |
| Capture amount must not exceed `amount_capturable` unless overcapture is enabled on the attempt. | `crates/router/src/core/payments/operations/payment_capture.rs:107-118` |
| ManualMultiple captures each insert a capture row in state `Started` and are validated against the remaining authorization. | `crates/router/src/core/payments/operations/payment_capture.rs:129-179` |
| A payout can be fulfilled only when it is in `RequiresFulfillment` and not terminal. | `crates/router/src/core/payouts.rs:1104-1120` |
| Refund `refund_id` is unique per (refund_id, merchant_id); a collision returns DuplicateRefundRequest. | `migrations/2022-09-29-084920_create_initial_tables/up.sql:516`, `crates/router/src/core/refunds.rs:1870-1886` |
| API key is accepted only if its keyed hash is found and `expires_at` is not in the past. | `crates/router/src/services/authentication.rs:624-647` |
| The merchant in the route must equal the processor merchant of the key for merchant-scoped routes. | `crates/router/src/services/authentication.rs:883-888` |
| A webhook that fails source verification is rejected when the connector marks verification mandatory; otherwise it is accepted but rate-limited and synced back with the connector. | `crates/router/src/core/webhooks/incoming.rs:558-584` |

## 3. Main flows

### 3.1 Authentication (API key)
1. Read the `api-key` header, trim it, reject empty (`crates/router/src/services/authentication.rs:608-619`).
2. Read `X-Profile-ID` (`:621-622`).
3. Compute the keyed hash with a server-side HMAC-style key loaded once into a static `OnceCell` (`crates/router/src/core/api_keys.rs:26-33`, `:78-`). Look up the row by hash (`authentication.rs:629-638`).
4. Reject if expired (`:640-647`). Load the merchant key store, the merchant account, and the business profile (`:649-670`).
5. Apply the account-type and connected/platform rules (`:673-679`), then build the platform context (`:687-694`).

### 3.2 Refund creation
1. Route takes a per-payment lock (`crates/router/src/routes/refunds.rs:18-30`).
2. Load the payment intent and attempt; the attempt must be the last successful or partially captured one (`crates/router/src/core/refunds.rs:467-474`).
3. Load all refunds for the connector transaction id (`:1732-1739`).
4. Validate order age, refund amount against captured amount, and refund count (`:1744-1767`).
5. Optional surcharge init (`:1772-1791`), connector support check (`:1808-1812`), multi-currency check (`:1820-1825`).
6. Insert a Pending refund row; a unique violation becomes DuplicateRefundRequest (`:1870-1887`).
7. Execute with the connector (`schedule_refund_execution`, `:1888-1900`). On success, update the intent's state metadata asynchronously (`:1903-1923`).

### 3.3 Capture
1. Route builds a lock key from the payment id (`crates/router/src/routes/payments.rs:1398`).
2. Overcapture check, then `amount_to_capture` vs `amount_capturable` (`payment_capture.rs:107-137`).
3. For ManualMultiple, insert a Started capture row (`:166-178`), then call the connector.
4. The connector response updates `amount_capturable` through `payment_response.rs` (around `:2799-2808`).

### 3.4 Payout fulfillment
1. Load the payout; reject if terminal or not `RequiresFulfillment` (`crates/router/src/core/payouts.rs:1104-1120`).
2. Resolve the connector and payout method data, then call the connector (`:1122-1160` onward).
3. A payout-id lock is defined in `crates/router/src/routes/payouts.rs:314-331`.

### 3.5 Webhooks
1. Verify source via the connector (`crates/router/src/core/webhooks/incoming.rs:4108`).
2. If verification fails and the connector requires it, reject (`:566-574`). Otherwise apply a per-merchant, per-profile, per-connector-account rate limit and sync from the connector (`:575-583`).
3. Process the event under a payment-id Hold lock (`incoming.rs:987-990`).

## 4. Ranked risks

Ranking weighs money impact first, then likelihood given the controls found. Evidence is what was read.

1. **Refund creation without a client `refund_id` is not idempotent (paid twice).** If `refund_id` is absent, a new id is generated on every call, so a client retry after a timeout creates a second refund row and a second connector refund. The only dedupe is the unique index on client-supplied ids. The cap check still limits the total to the captured amount, so the exposure is double refund of the same amount until the total is reached, not over-refund beyond it. Evidence: `crates/router/src/core/refunds.rs:1709` (`get_or_generate_id`), `:1870-1887` (dedupe only on insert conflict), `migrations/2022-09-29-084920_create_initial_tables/up.sql:516`.

2. **Refund over-refund under concurrency relies on a route lock, not on the database.** The amount check reads `all_refunds` (`crates/router/src/core/refunds.rs:1732-1739`) and then inserts (`:1870`) with no transaction and no row lock. Two concurrent refunds that each pass the check can together exceed the captured amount. The per-payment Hold lock at `crates/router/src/routes/refunds.rs:18-30` serializes requests that come through this route. Residual risk: the lock is only as strong as its backing store and expiry; other entry points that create refunds (for example v2 `crates/router/src/core/refunds_v2.rs:1317`, `:1569-1608`, and the webhook path) were not traced for the same lock. Unverified.

3. **Overcapture bypasses the local cap on capture.** When `is_overcapture_enabled` is set on the attempt, the `amount_to_capture` vs `amount_capturable` check is skipped entirely (`crates/router/src/core/payments/operations/payment_capture.rs:107-118`). The merchant can then capture more than was authorized, bounded only by what the connector accepts. Whether the flag can be set by a merchant API call, and how it is set, was not traced. Unverified.

4. **ManualMultiple captures check only the single request against `amount_capturable`, not the running total.** `previous_captures` is loaded (`payment_capture.rs:139-147`) and used only for multi-currency metadata (`:154-164`). Each request is validated with `validate_amount_to_capture(amount_capturable, amount_to_capture)` (`:134-137`), so the sum of several captures is not checked here. The protection then depends on `amount_capturable` being decremented after each successful capture in `payment_response.rs` (around `:2799-2808`, which takes it from the connector's status). Not verified end to end.

5. **Refund row owner mismatch (provider vs processor merchant).** Validation and lookup use the processor merchant (`crates/router/src/core/refunds.rs:1714`, `:1733-1737`), but the inserted row uses the provider merchant as `merchant_id` (`:1833`) and `processor_merchant_id` separately (`:1863`). The refund uniqueness index is on `(refund_id, merchant_id)` (`migrations/2022-09-29-084920_create_initial_tables/up.sql:516`), so it is scoped to the provider. Risk: refund lookup, listing, or access checks that filter on one of the two ids may miss or leak rows. Unverified beyond the lines cited.

6. **Payouts: status check is read-then-act; double fulfillment depends on the lock.** `payouts_fulfill_core` reads the status (`crates/router/src/core/payouts.rs:1104-1120`) and then calls the connector (`:1122-1160` onward). Protection against two concurrent fulfillments depends on the payout-id Hold lock (`crates/router/src/routes/payouts.rs:314-331`) being applied to the fulfill route. The fulfill route's lock action was not visible in the read range. Unverified.

7. **Unverified webhooks can drive state.** For connectors where source verification is not mandatory, a webhook that fails verification is still processed, with the connector used as the source of truth (`crates/router/src/core/webhooks/incoming.rs:575-583`). This limits forged-event damage, but it adds connector traffic and a rate limit that can drop real events. Operators must know which connectors fall in this bucket. Medium.

8. **Profile scoping from header.** The profile is taken from `X-Profile-ID` (`crates/router/src/services/authentication.rs:621-622`) and loaded with the merchant's key store (`:666-670`). Cross-merchant isolation therefore relies on the profile being encrypted under the merchant key and on the lookup failing otherwise. There is no explicit check that the profile's merchant equals the key's merchant in this block. Unverified; a test that uses a profile id from another merchant would settle it.

9. **Arithmetic wraps in release builds.** Refund net amounts and remaining-refundable math use plain `+`/`-` on `MinorUnit` (`crates/hyperswitch_domain_models/src/refunds.rs:31-33`, `:57-60`). The Cargo release profile does not set `overflow-checks` (`Cargo.toml:49-60`). Whether `MinorUnit` arithmetic is checked was not verified. Low likelihood with realistic amounts; high impact if reached.

10. **Dead validation.** `validate_success_transaction` (`crates/router/src/core/utils/refunds_validator.rs:42-50`) has no call site (only its definition matched a search). The attempt query at `crates/router/src/core/refunds.rs:467-474` is what filters to successful attempts today. If that query changes, refunds against non-charged attempts would no longer be stopped. Low.

11. **API key hash key cached for process lifetime.** The hash key is loaded once into a static `OnceCell` (`crates/router/src/core/api_keys.rs:26-33`). Rotating it requires a restart, and a wrong key is only detected on first use. Operational risk, low.

## 5. Gaps and what to check next

- Confirm the refund lock covers every refund entry point (v2, webhook-driven refunds, revenue recovery).
- Add a test for two concurrent refunds that together exceed the captured amount, and for two ManualMultiple captures whose sum exceeds the authorization.
- Confirm where `is_overcapture_enabled` is set and who may set it.
- Confirm the payout-id lock applies to `payouts_fulfill`.
- Decide whether refund creation without `refund_id` should require an idempotency key.
- Check the merchant-id ownership of refund rows (`merchant_id` vs `processor_merchant_id`) against list and retrieve queries.
- Not reviewed: payment method vaulting, PII in logs, connector-specific amount conversion, and the v2 API surface beyond what is cited.
