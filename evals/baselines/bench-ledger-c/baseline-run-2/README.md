# Reverse PRD: Ledger v3 (Go, Raft-replicated programmable ledger)

Scope of this document: what the code does, the rules it enforces, the main flows, and the ranked risks that could lose money, pay twice, compute wrongly, corrupt data, or expose data or actions. Reverse-engineered from source only. Tests were not run. Paths are repo-relative.

## 1. Product summary

Ledger v3 is a double-entry ledger served over HTTP (`/v3/...`) and gRPC. Money moves as postings between addresses (accounts) in a given asset, with an optional color bucket. All writes go through one Raft group, and each committed proposal is applied by a deterministic state machine (FSM). Caller intent can also be written as Numscript, a transaction DSL resolved at admission and at apply.

Key entities:
- Ledger: named container; name `_` is reserved for system routes (`internal/adapter/http/handler.go:173-175`).
- Account: address, with optional metadata and account-type matching.
- Volume: per (ledger, account, asset, color) pair of `input` and `output` (uint256). Balance = input - output.
- Transaction: ordered postings, timestamp, optional unique reference, metadata, post-commit volumes. Stored IDs are sequential; MaxUint64 is not allocatable.
- Revert: a compensating transaction linked to the original; the original is marked reverted once.
- Numscript: saved, versioned scripts; `latest` resolves at apply time.
- Idempotency record: key, proposal hash, outcome, expiry.
- Auth: OIDC/JWT (RS256/ES256/PS256) or Ed25519 self-signed tokens, mapped to granular scopes.

## 2. Business rules (as enforced in code)

R1. Balance check. For each posting, the source's input minus output must cover the amount, unless the source is `world` or the order sets `force`. Overflow of the comparison counts as insufficient funds. `internal/domain/processing/processor_posting.go:119-141`.

R2. Overflow guard on volumes. Output of the source and input of the destination are updated with overflow checks; an overflow rejects the whole order (the FSM discards the write set). `processor_posting.go:150-164`, `:185-196`.

R3. Postings are applied in order against the same in-memory volumes, so a multi-posting transaction sees its own earlier effects. `processor_posting.go:86-202`.

R4. A created transaction must move at least one posting. `processor_transaction.go:127-129`. Addresses, assets and colors are validated after Numscript resolution. `processor_transaction.go:346-366`.

R5. Reference uniqueness per ledger, checked only when a reference is supplied. `processor_transaction.go:28-43`. Max reference length 4096 (`internal/domain/validation.go`, `MaxTransactionReferenceLength`).

R6. Account-type enforcement. In STRICT mode an address matching no type is rejected; in AUDIT mode it passes silently. `internal/domain/processing/processor_account_type.go:124-150`. `world` is always exempt.

R7. Revert. The target must exist (ID below the next ID), must not already be reverted, must have postings, and must match the digest admission observed. Reversed postings swap source and destination and keep color. The original is flagged and linked to the compensating transaction. `internal/domain/processing/processor_revert_transaction.go:24-42`, `:51-58`, `:98-100`, `:106-115`, `:140-172`.

R8. Revert timestamp. With `atEffectiveDate`, the compensating transaction takes the original's timestamp; otherwise it takes the FSM date. `processor_revert_transaction.go:155-166`.

R9. Idempotency. A key binds to a hash of the proposal's business intent (technical fields such as coverage bits are excluded). Same key and same hash replays the stored outcome; same key and different hash is `IDEMPOTENCY_KEY_CONFLICT`. `internal/infra/state/machine.go:1540-1553`, `internal/domain/processing/processor.go:470-500`. Outcomes expire at a frozen `expires_at`; after expiry, the same key is executed again. Default TTL is 24 h. `cmd/server/server.go:209`, `internal/infra/state/idempotency_store.go:60-62`, `:70-72`.

R10. Numscript. `latest` resolves to the greatest stored semver at apply, with a stale-proposal check. `processor_transaction.go:53-72`. Negative computed amounts are rejected. `processor_transaction_numscript.go:150`. With `force`, the Numscript balance store reports unlimited balances. `internal/domain/processing/numscript/store.go:60-63`.

R11. Scopes. Every HTTP route is wrapped by a granular scope guard (`handler.go:34-44`, route groups `:129-231`). Atomic and bulk endpoints check scope per element before applying (`handlers_atomic_apply.go:62-65`, `handlers_bulk.go:79-86`). Unknown request variants fail closed to `ledger:WriteOps` (`internal/adapter/auth/request_scope.go:109-110`, `:145`).

R12. Superuser tokens get every granular scope. `internal/adapter/auth/http_middleware.go:81-89`, `grpc_auth.go:93`.

## 3. Main flows

F1. Create transaction (HTTP `POST /v3/{ledger}/transactions`). Route guard `ledger:WriteTransaction` (`handler.go:228-229`) -> optional signed-request unwrap (`signed_request.go:36-94`) -> JSON decode into `CreateTransactionPayload` (`handlers_create_transaction.go:24-36`) -> `applyRequests` with optional `Idempotency-Key` -> admission (preloads volumes, discovers Numscript dependencies, `admission.go:2093-2102`) -> Raft -> FSM apply (`processor_transaction.go`) -> log returned with post-commit volumes.

F2. Revert (`POST /v3/{ledger}/transactions/{id}/revert`). Same guard (`handler.go:230`); body carries `force` (`handlers_revert_transaction.go:17`, `:62`); apply path in R7.

F3. Bulk and atomic apply. `POST /v3/{ledger}/bulk` with `atomic` or sequential mode and `continueOnFailure` (`handlers_bulk.go:183-235`); `POST /v3/_/apply` (`handler.go:115`) with per-request scope checks. Sequential elements commit one proposal each.

F4. Auth. `HTTPAuthMiddleware` (`http_middleware.go:31-100`) skips everything when auth is disabled, gives anonymous scopes when no bearer token is present, returns 401 on a bad token, and otherwise expands the token's scopes. `RequireScope` returns 403 for a presented token lacking scope and 401 otherwise (`http_middleware.go:111-138`).

F5. Ed25519 token validation: `validateToken` (`grpc_auth.go:211-256`), with per-key scope allowlists loaded from a JSON file (`ed25519_keys.go:40-98`).

F6. Query and read paths: list/get transactions, accounts, volumes, logs and audit entries, each behind a read scope (`handler.go:129-199`).

## 4. Ranked risks

Ranking: impact on money and data first, then likelihood given default configuration.

### R-1 (Critical). `force` skips balance checks and is open to any transaction writer

- Any token with `ledger:WriteTransaction` can send `"force": true` on create and revert. The JSON contract accepts it (`internal/proto/servicepb/service.pb.json.go:37`, `:67`), the handler does not strip it (`internal/adapter/http/handlers_create_transaction.go:24-36`), and admission forwards it without a further scope check (`internal/application/admission/admission.go:2101`, `:2613`, `:2679`).
- With `force`, the source balance check is skipped (`internal/domain/processing/processor_posting.go:120`). Numscript with `force` uses unlimited balances (`internal/domain/processing/numscript/store.go:60-63`, `internal/domain/processing/processor_transaction_numscript.go:58`, `:122`).
- Effect: accounts can go negative and money can be sent from accounts that hold nothing. Nothing in the code limits this to operators.
- Route guard: `internal/adapter/http/handler.go:228-231`.

### R-2 (High). `ledger:write` implicitly grants ops-level actions

- `DefaultMapping` expands `ledger:write` to include `ScopeOpsWrite` (`internal/adapter/auth/scopes.go:78-85`).
- `ScopeOpsWrite` covers registering and revoking signing keys, setting signing config, adding and removing events sinks, and maintenance mode (`internal/adapter/auth/request_scope.go:54-65`). Events-sink routes are guarded by `requireOpsWrite` (`internal/adapter/http/handler.go:202-205`).
- Consequences:
  - Exfiltration: an events sink can be pointed at any host. Admission only validates the URL format (`internal/application/admission/validate_order_sink_url.go:19-25`), so ledger events can be streamed to an external endpoint by a plain write token.
  - Denial of service: maintenance mode can be switched on by a plain write token.
  - Signing-key injection: registering a signing key may let a holder authorize signed batches (`handlers_atomic_apply.go`, `signed_request.go:89`). Not fully traced.
- The code already treats a similar gap as an escalation for query checkpoints (`request_scope.go:93-102`, which moved them to `ClusterWrite`). The same reasoning does not appear to be applied to ops writes.

### R-3 (High). Superuser claim and token validation paths

- On the OIDC path (non-EdDSA), any token from a trusted issuer that carries `"superuser": true` gets every granular scope, including cluster writes. The only gate is the issuer check (`internal/adapter/auth/grpc_auth.go:154-160`, `:252-254`; HTTP `http_middleware.go:82-89`; gRPC `grpc_auth.go:93-100`).
- On the EdDSA path, the scope allowlist and superuser-key check run only when `Ed25519AllowedScopes` is configured (`grpc_auth.go:240-252`). If it is not configured, scopes and superuser claims are not checked against any key policy.
- `validateToken` checks issuer, signature and expiry (`grpc_auth.go:211-256`). No audience check appears in this path. A token issued by a trusted issuer for another service is accepted here. Not verified against the IdP configuration.

### R-4 (High). Authentication is off by default

- `auth` is enabled only when the flag is set; default `false` (`cmd/server/server.go:659`).
- When disabled, every middleware passes through (`http_middleware.go:34-39`, `:113-118`; `grpc_auth.go:132`). Every route, including all writes and ops, is open to anyone who can reach the port.
- Deployment-dependent, but the default is unsafe for a money system.

### R-5 (High). Double execution after idempotency expiry

- Idempotency outcomes expire after the TTL (default 24 h, `cmd/server/server.go:209`). After that, the same key is executed as a new request (`internal/infra/state/machine.go:1543-1544`, `internal/infra/state/idempotency_store.go:70-72`).
- Reference uniqueness protects only transactions that carry a `reference` (`internal/domain/processing/processor_transaction.go:28-43`). A retry of a reference-less payment after 24 h posts again.
- Retry logic in clients that spans more than the TTL can pay twice. The API does not warn about this.

### R-6 (Medium). Reverts are not restricted to the originator, and compensating transactions can be reverted

- Any holder of `ledger:WriteTransaction` can revert any transaction in the ledger (`handler.go:230`; no ownership check in `processor_revert_transaction.go:24-42`).
- The target check rejects only already-reverted IDs and missing state (`processor_revert_transaction.go:29-42`). A compensating transaction carries `RevertsTransaction` (`:176-182`) and can itself be reverted, which re-applies the original effect with no record that the original was re-executed.
- Non-force reverts can fail mid-business, which is correct; `force` on revert (R-1) removes that protection.

### R-7 (Medium). Off-chart accounts pass silently in AUDIT mode

- With `CHART_ENFORCEMENT_AUDIT` (the non-STRICT default), postings to addresses that match no account type are accepted without error (`processor_account_type.go:141-150`). Expected by design, but any chart-of-accounts guarantee is advisory unless the ledger is in STRICT mode.

### R-8 (Medium). Bulk sequential mode commits element by element

- In sequential mode each element is its own proposal (`handlers_bulk.go:205-235`). With `continueOnFailure`, earlier successes stay committed while later elements fail. Scope is checked for all elements before any apply (`handlers_bulk.go:79-86`), which limits the damage from scope failures, not from business failures.
- Callers must use `atomic` when they need all-or-nothing behaviour.

### R-9 (Low). Zero-amount postings are not rejected

- `stdPostingProducer` does not reject zero amounts (`processor_transaction.go:384-397`; `applyPosting` has no zero guard, `processor_posting.go:86-202`). Harmless to balances but produces empty-value transactions and log noise.

## 5. Mitigations already in place (verified in code)

- Single serialized FSM apply path; volumes are preloaded and verified against admission's observation (`processor_revert_transaction.go:213-285`), so stale views are rejected rather than applied.
- Overflow checks on every volume update (`processor_posting.go:150-196`).
- Idempotency keyed by a hash of business intent; conflicting reuse is rejected (`machine.go:1543-1553`).
- Fail-closed scope mapping for unknown request variants (`request_scope.go:109-110`), with an exhaustiveness test referenced at `request_scope.go:27-29`.
- Maximum filter depth to prevent stack-exhaustion DoS (`internal/domain/validation.go`, `MaxFilterDepth = 100`).
- Metadata limits come from committed cluster policy, so nodes apply the same rule (`processor_transaction.go:182-186`).
- Signed-request envelope validation rejects unknown and duplicate fields (`signed_request.go:105-153`).

## 6. Gaps and what was not verified

- Tests were not run. Claims about test coverage are not made here.
- Not traced: admission's full write path (`internal/application/admission/admission.go`), the signed-batch verifier, the backup/restore overwrite guard, the v2 mirror path (`processor_mirror.go`, which applies `force=true` by design), and the event-sink delivery code.
- Not verified: whether IdP configurations in use include `superuser` claims or an audience check; whether deployments run with auth enabled.
- The application's own `docs/` folder was intentionally not read.

## 7. Recommended order of work

1. Restrict `force` to an operator-only scope on create, revert and Numscript paths; reject it for `ledger:WriteTransaction` tokens (R-1).
2. Move ops writes out of `ledger:write` in `DefaultMapping`, and validate events-sink targets against an allowlist (R-2).
3. Require an explicit key-policy check for superuser claims on all paths, add an audience check, and make the Ed25519 allowlist mandatory when Ed25519 is enabled (R-3).
4. Change the default of `auth-enabled` to true, or refuse to start an unauthenticated server outside development mode (R-4).
5. Require `reference` for money-moving writes, or document and enforce a retry window shorter than the idempotency TTL (R-5).
6. Forbid reverting a compensating transaction and add an ownership or role rule for reverts (R-6).
