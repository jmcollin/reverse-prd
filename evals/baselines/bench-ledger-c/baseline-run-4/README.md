# Reverse PRD: Formance-style programmable ledger (Go)

Scope of this document: what the code in this checkout does, the business rules it enforces, the main flows, and the risks that matter most (money lost, paid twice or computed wrongly, data corrupted, data or actions reached by people who should not have them). All paths are repo-relative. Line ranges were read directly; nothing was executed.

Method and limits: read-only review of the Go sources under `internal/`, `cmd/server/`. Not reviewed in depth: the Numscript VM internals, WAL/Pebble durability, read-store consistency under checkpoints, mirror ingest, bulk endpoints, the Raft transport, and the test suite. A repo-wide search also matched some lines in the repo's own `docs/` folder; those files were not opened and nothing in this report relies on them.

## 1. What the system is

A ledger service. Clients post atomic batches of operations (create transaction, revert transaction, metadata edits, chart-of-accounts edits, ledger creation, and so on) over HTTP or gRPC. Every write goes through a Raft log and is applied by a deterministic state machine that keeps balances, writes an audit chain and a per-ledger sequence of logs. Reads are served from a separate read index built from checkpoints.

Core entities:
- Ledger: named container, has a default chart enforcement mode and account types.
- Account: a string address. Balances are not stored on the account; they are volumes keyed by (ledger, account, asset, color).
- Volume pair: `input` and `output` uint256 counters per key. Balance = input minus output.
- Transaction: a list of postings (source, destination, asset, amount, color), an optional unique `reference` per ledger, an effective timestamp, metadata. Postings can come from raw input or a Numscript (`internal/domain/processing/processor_transaction.go:14-80`).
- Idempotency outcome: a frozen result stored under a client key (`internal/infra/state/idempotency_store.go`).
- Signing keys, Ed25519 response signatures, and scoped JWT tokens for access.

## 2. Business rules

Money and balances
- A posting moves amount from source to destination: source `output += amount`, destination `input += amount` (`internal/domain/processing/processor_posting.go:86-200`).
- Source balance must cover the amount unless the account is `world` or the order carries `force` (`processor_posting.go:119-141`). `world` is unlimited by design.
- All additions use overflow-checked uint256 and reject the order on overflow (`processor_posting.go:127`, `:155`, `:187`).
- Colors segregate balances: (account, asset, color) is the balance bucket (`processor_posting.go:83-85`).
- Create rejects a reference already used in the same ledger (`internal/domain/processing/processor_transaction.go:28-43`).
- Posting validation checks address, asset and color syntax only (`processor_transaction.go:346-366`). It does not reject zero amounts or source equal to destination.

Revert
- A transaction can be reverted once. The reverted bit is checked before anything is applied (`internal/domain/processing/processor_revert_transaction.go:29-41`) and set after the compensating postings (`:141`).
- Compensating postings swap source and destination, keep the asset and color, and enforce the balance check unless `force` is set (`:106-138`).
- `at_effective_date` gives the compensating transaction the original's timestamp (`:155-166`).

Chart of accounts (account types)
- Ledger default enforcement is STRICT or AUDIT (`internal/adapter/http/enforcement_mode.go:10-17`).
- Under STRICT an address matching no account type is rejected. Under AUDIT it is accepted with no marker recorded (`internal/domain/processing/processor_account_type.go:139-154`). `world` is always exempt (`:140`, `:167`).

Idempotency
- A batch key is the `Idempotency-Key` header (HTTP) or the batch field (gRPC) (`internal/adapter/http/handlers_atomic_apply.go:55-60`). Keys are capped in length and must be valid UTF-8; an empty key means "no idempotency" (`internal/application/admission/admission.go:1165-1179`).
- The proposal hash is a blake3 digest over each order's business intent, with technical fields excluded (`internal/domain/processing/processor.go:433-448`, `:500-509`).
- The state machine classifies a prior outcome before running handlers: a live identical replay returns the frozen result, a live key with different content is an IDEMPOTENCY_KEY_CONFLICT, an expired outcome is re-executed (`internal/infra/state/machine.go:1529-1540`).
- Each stored outcome gets `expires_at` frozen from the cluster TTL at write time (`machine.go:1502`, `idempotency_store.go:70-72`). Default TTL is 24h (`cmd/server/server.go:209`). TTL 0 means never expire.

Authentication and authorization
- Tokens are JWTs verified against an OIDC key set or an Ed25519 static key set. Token scopes expand through a mapping into granular scopes (for example `transactions:write`) (`internal/adapter/auth/scopes.go:93-113`).
- Requests without a bearer token get the scopes of the reserved `anonymous` mapping key, empty by default (`internal/adapter/auth/grpc_auth.go:66-73`, `http_middleware.go:50-60`).
- Each operation maps to one granular scope (`internal/adapter/auth/request_scope.go:118-147`). Batch operations are checked one by one in the HTTP handler, but only when auth is enabled (`internal/adapter/http/handlers_atomic_apply.go:61-76`).
- Auth is off unless `--auth-enabled` is set (`cmd/server/server.go:659`). When off, every request is accepted (`internal/adapter/auth/grpc_auth.go:132`).
- Ed25519 keys can carry an allowlist of scopes; superuser-mode keys bypass it (`internal/adapter/auth/ed25519_keys.go:107-136`).
- Unsigned batches are accepted unless signatures are required; the flag starts false (`internal/infra/state/shared_state.go:101`, `internal/application/admission/admission.go:1127-1162`).

Maintenance mode
- While maintenance is on, the FSM rejects writes except maintenance-mode carve-outs (`internal/infra/state/machine.go:1470-1489`).

## 3. Main flows

Apply (write path, HTTP or gRPC)
1. Transport auth: bearer token validated, scopes expanded, or anonymous scopes applied (`grpc_auth.go:60-107`, `http_middleware.go:40-90`).
2. Per-operation scope check (`request_scope.go`, `handlers_atomic_apply.go:61-76`).
3. Admission: signature verification if signed, idempotency key validation, preload of balances and metadata, Numscript resolution, coverage plan (`internal/application/admission/admission.go:1085-1120`).
4. Raft proposal; every node runs the FSM apply.
5. FSM apply: maintenance gate, HLC timestamp advance, idempotency classification, per-order processors, audit entry, volume writes atomically in one write set (`internal/infra/state/machine.go:1480-1540`, `internal/domain/processing/processor.go`).
6. Response: per-order logs, optional Ed25519 response signature, optional payload stripping (`internal/adapter/grpc/server_bucket.go:140-200`).
7. Wait for any query checkpoint created by the batch so a read on this node can see it (`server_bucket.go:223-239`).

Revert: same as Apply, with the revert processor (section 2).

Restore/rebuild: audit deltas replayed into a fresh store, idempotency outcomes rebuilt from audit headers (`internal/infra/backup/rebuild.go:1155-1230`).

## 4. Ranked risks

Ranking reflects severity times how plausible the path is from the code as written.

1. Superuser claim honored on any validly signed token. Any token whose claims contain `superuser: true` gets every granular scope, including cluster writes and membership changes (`internal/adapter/auth/grpc_auth.go:93-101`, same for HTTP at `internal/adapter/auth/http_middleware.go:82-89`). The only check on that claim (`grpc_auth.go:246-249`) runs only on the EdDSA branch and only when `Ed25519AllowedScopes` is configured (`grpc_auth.go:240`). An OIDC-signed token, or an EdDSA token when the allowlist is unset, skips it. Impact: full read and write across all ledgers. Trigger: any compromised or over-trusted signing key or issuer.

2. Auth disabled by default, and everything is open when disabled. `cmd/server/server.go:659` defaults `--auth-enabled` to false. `grpc_auth.go:132` returns success for every request when state is not enabled, and the HTTP scope loop only runs when `authCfg.Enabled` (`handlers_atomic_apply.go:61`). A deployment that forgets the flag has no access control on money-moving writes.

3. No per-ledger authorization. Scopes are global (`request_scope.go:124-147`), and nothing in the adapter checks the target ledger name against the caller. A token with `transactions:write` can create or revert transactions in any ledger, and can add or remove account types in any ledger via `metadata:write`. Impact: cross-tenant money movement if the service is shared between tenants.

4. `force` skips the balance check, and any transactions writer can set it. `force` is a plain JSON field on revert (`internal/adapter/http/handlers_revert_transaction.go:17`, `:62`) and on create (`internal/application/admission/admission.go:2101`). It disables the source balance check on every posting of the order (`internal/domain/processing/processor_transaction.go:387`, `processor_revert_transaction.go:134`, `processor_posting.go:120`). Only `transactions:write` gates it. Impact: negative balances, money created from nothing for a holder who did not have funds, reversals that drive the original recipient negative. This is the most direct path to money being computed wrongly.

5. Idempotency keys are global strings, not scoped to a caller or ledger. The key is the raw header or batch field (`handlers_atomic_apply.go:60`, `admission.go:1112-1116`), stored as-is (`internal/domain/keys.go:272-291`) and hashed only for lookup (`internal/infra/state/idempotency_store.go:20-23`, `:47-56`). Two clients that pick the same key will see each other's outcome: a replay of another client's logs, or a spurious conflict. Impact: data leak across clients and failed legitimate writes.

6. Empty key disables deduplication. `validateIdempotencyKey` returns nil for `""` (`admission.go:1165-1168`) and no outcome is stored for it. A client that retries without a key after a timeout can post the same transaction twice, unless it set a unique `reference`.

7. Idempotency expires after 24h by default, and expired keys re-execute. `server.go:209` sets 24h; `machine.go:1531-1540` re-runs an expired key; `idempotency_store.go:70-72` defines expiry. A retry after the TTL, with a key and without a `reference`, is applied again. Paid-twice risk for integrations that keep retry logic longer than the TTL. The reference check (`processor_transaction.go:28-43`) only protects transactions that set a reference.

8. Restore can overwrite a frozen idempotency outcome. `internal/infra/backup/rebuild.go:1161-1169` folds audit entries last-write-wins and says no overwrite guard is needed. That holds only if the audit reason exactly mirrors the FSM's live/expired decision. A mismatch after restore can replace a frozen result, so a later retry of the same key gets a different outcome.

9. Peer and internal calls run with every scope. `WithPeerSystemAuthentication` grants `allScopes()` and cluster-internal status to any caller that passes the cluster secret (`internal/adapter/auth/grpc_auth.go:113-119`). Anyone holding the cluster secret, or a compromised node, has full access, including membership changes. The HTTP-to-service path skips the gRPC interceptor and depends on the HTTP layer having authorized the batch (`internal/adapter/grpc/server_bucket.go:147-155`), so any new HTTP route that forgets the scope check opens the write path.

10. Unsigned writes allowed by default. `RequireSignatures` starts false (`shared_state.go:101`) and unsigned batches pass when it is false (`admission.go:1156-1158`). Combined with risk 2 (auth off) or a shared network, any client can write without a signed batch, so there is no per-request non-repudiation.

11. Zero-amount and self-transfer postings accepted. `validatePostings` does not reject zero amounts or source equal to destination (`processor_transaction.go:346-366`). Impact is noise and audit clutter rather than money loss, but it inflates volumes and can hide intent in reconciliation.

12. AUDIT chart mode is silent. Non-matching accounts are accepted with no marker in the log (`processor_account_type.go:148-153`). Chart compliance is then not visible in the audit trail.

13. Reads can lag writes on followers. `waitCreatedQueryCheckpoints` only covers the node the client talks to (`server_bucket.go:223-239`, comment lines 205-216). A read routed to another node can return a retryable Unavailable or stale data for a just-applied batch. Impact: wrong read-side balance shown to a caller that acts on it immediately.

## 5. Mitigations already in the code

- Overflow-checked uint256 arithmetic on every volume write (`processor_posting.go:127`, `:155`, `:187`).
- Revert is one-shot (`processor_revert_transaction.go:29-41`).
- Reference uniqueness checked before any write (`processor_transaction.go:28-43`).
- Response signing with Ed25519 (`server_bucket.go:181-190`).
- Maintenance gate re-checked before mutation (`machine.go:1521-1527`).
- Anonymous scopes are empty by default, so an unauthenticated caller can do nothing on writes when auth is enabled.
- Idempotency expiry frozen at write time so every node decides the same way (`machine.go:1498-1502`).

## 6. Suggested first actions (for the reviewer)

- Restrict the superuser claim to explicitly listed key IDs on every path, or drop it (risk 1).
- Make `--auth-enabled` default to true or refuse writes when it is off (risk 2).
- Add a ledger-level scope or allowlist to every write (risk 3).
- Gate `force` behind its own scope and log every use (risk 4).
- Namespace idempotency keys by caller identity, and require a key on writes that move money (risks 5 and 6).
- Document the TTL trade-off and set a longer default, or require `reference` when a key is used (risk 7).
