# Reverse PRD: Ledger v3 (Go, Raft-replicated)

Scope of this reverse PRD: the application code under `internal/`, `cmd/server`, and `misc/proto`, read from the run folder only. Focus: money loss, double payment, wrong computation, data corruption, and unauthorized access or action. Evidence is cited as `path:Lstart-Lend`, repo-relative.

Not reviewed in depth (listed so the gaps are known): backup and restore code, snapshot and incremental restore, the Numscript VM internals, the mirror worker (only its admission gate was read), the checker and audit replay, the Kubernetes operator under `misc/operator`, the SDK tests and the Antithesis workload. Nothing was executed; all findings are from reading code.

## 1. What the system is

A ledger service. Each cluster runs one Raft group that orders every write for all ledgers. Clients send writes as batches of typed requests (create ledger, create transaction, revert, metadata, account types, indexes, numscripts, prepared queries, signing keys, cluster policy). The leader admits a batch, computes an execution plan (which cache keys the batch needs), the Raft log replicates it, and every node applies it deterministically in an FSM that writes to Pebble. Each proposal writes an audit entry (hash chain) and, when keyed, an idempotency record.

Entry points: HTTP REST (`internal/adapter/http/handler.go`), gRPC (`internal/adapter/grpc`), and the peer (Raft transport) listener. Authentication is JWT (OIDC issuers plus static Ed25519 keys) mapped to 14 granular scopes.

## 2. Business rules

Accounts and balances
- A balance is a pair of uint256 volumes per (ledger, account, asset, color): Input and Output. Balance = Input - Output. Source `world` is never checked for funds. `processor_posting.go:120-141`, `processor_posting.go:143-200`.
- Overflow on any volume update rejects the whole order (no wrap). `processor_posting.go:155-164`, `processor_posting.go:187-196`.
- Colors segregate balances; the empty color is its own bucket. `processor_posting.go:81-85`.
- Account types (patterns with segments) gate addresses. In STRICT mode an unmatched address rejects the transaction; in AUDIT mode it is allowed. `processor_account_type.go:124-158`. Account-type checks run after the balance check and are not skipped by `force`. `processor_transaction.go:159-164`.

Transactions
- A transaction is built from direct postings or a Numscript (inline, or a stored script by name and version, `latest` resolved at apply). Postings and script are mutually exclusive, and an empty result is rejected. `validate_order.go:288-336`, `processor_transaction.go:127-129`.
- Optional `reference` is unique per ledger; a duplicate is a conflict. `processor_transaction.go:28-43`. Reference length is bounded. `processor_transaction.go:15-17`.
- Transaction IDs come from a per-ledger counter that refuses to wrap at max. `processor_transaction.go:109-113`.
- `force` skips the source balance check for every posting of the order. `processor_transaction.go:386-387`, `processor_transaction_numscript.go:58`, `processor_transaction_numscript.go:122`. It is a field of `CreateTransactionPayload` in the public proto. `misc/proto/bucket.proto:575`.

Revert
- A transaction can be reverted once. Reverted postings are the original postings with source and destination swapped, same color. The original is marked reverted and linked to the compensating transaction. `processor_revert_transaction.go:29-42`, `processor_revert_transaction.go:106-115`, `processor_revert_transaction.go:140-172`.
- Revert also carries `force`. `processor_revert_transaction.go:132-134`, `misc/proto/bucket.proto:583`.
- Admission records what it saw of the target (digest). Apply rejects a stale view (retryable) or a target created in the same batch (permanent). `processor_revert_transaction.go:98-100`, `processor_revert_transaction.go:251-285`.

Idempotency
- A batch may carry one `Idempotency-Key` (max 256 bytes, valid UTF-8). `admission.go:1164-1180`.
- The FSM hashes the business content of the proposal (technical fields excluded). `processor.go:439-448`, `processor.go:500-509`. A key seen before with the same hash replays the stored outcome (log sequences or frozen failure) without re-execution; a different hash is a conflict. `machine.go:1531-1596`.
- Committed failures are frozen under the key. Uncommitted, retryable failures are not. `machine.go:1652-1666`, `errors.go:196-223`.
- TTL is a cluster-policy value. Default 24 h; 0 means never. `cmd/server/server.go:209`, `cmd/server/server.go:670`, `internal/bootstrap/config.go:359-367`. Expiry is decided on the replicated clock. `idempotency_store.go:70-72`, `idempotency_store.go:90-101`.
- A skippable-reasons list on an apply order lets the caller opt specific business failures into an `OrderSkipped` log instead of an error. The skipped order's writes are dropped. `processor.go:323-358`, `processor_skippable.go:37-65`.

Ledgers, metadata, indexes, queries
- Ledger creation, deletion, promotion, numscripts, indexes, metadata, account types and prepared queries are authorized by scope only (see section 4). Mirror ledgers replicate from an external HTTP or Postgres source; mirror postings skip the balance check because the upstream already validated them. `processor_mirror.go:269`, `processor_mirror.go:465`.

Cluster and signing
- Signing keys (Ed25519) can sign batches; key registration requires a 32-byte public key. `validate_order.go:499-510`. Unsigned signing-management requests are allowed only at bootstrap. `admission.go:1127-1162`.
- Maintenance mode, cluster policy, query checkpoints and node membership are ops or cluster scoped. `request_scope.go:64-65`, `request_scope.go:99-110`.

## 3. Main flows

1. Write: client -> HTTP route or gRPC -> auth middleware (JWT or anonymous) -> scope check on each request in the batch -> admission (structural validation, plan, preload of balances, numscript resolution, idempotency key) -> Raft -> FSM apply (dedup gate, processor, balance and account-type checks, overlay per order, audit entry, idempotency record) -> response with logs.
2. Read: auth -> scope group (ledgers, accounts, transactions, audit, ops, queries) -> reads from the cache or Pebble with read consistency options.
3. Peer traffic: separate listener, peer credential (cluster secret, TLS), forwarded caller identity.

Key files: `internal/adapter/http/handler.go`, `internal/application/admission/admission.go`, `internal/infra/state/machine.go`, `internal/domain/processing/processor.go`, `internal/adapter/auth/grpc_auth.go`, `internal/adapter/auth/http_middleware.go`.

## 4. Authentication and authorization model

- Scopes: 14 granular scopes (`ledger:ReadLedger`, `ledger:WriteTransaction`, `ledger:WriteCluster`, ...). `internal/adapter/auth/scopes.go:24-56`. Virtual scopes (`ledger:read`, `ledger:write`, `ledger:admin`) expand through a mapping. `scopes.go:64-91`, `scopes.go:96-113`. Wildcards `*:read` and `*:write` are accepted only in a mapping file. `internal/adapter/auth/scope_mapping_file.go:21-51`.
- Anonymous requests get the scopes of the `anonymous` mapping key, empty by default. `internal/adapter/auth/grpc_auth.go:66-73`, `internal/adapter/auth/http_middleware.go:50-60`, `internal/bootstrap/module.go:2215-2240`.
- Token validation: signature (RS256, ES256, PS256, EdDSA), issuer must be trusted for non-EdDSA, expiry. `internal/adapter/auth/grpc_auth.go:211-262`.
- Ed25519 self-issued tokens: issuer check skipped; the key's allowed scopes are enforced when a key file is loaded; superuser claim needs a superuser key. `internal/adapter/auth/grpc_auth.go:235-252`, `internal/adapter/auth/ed25519_keys.go:107-136`.
- Superuser claim `superuser: true` grants all 14 scopes. `internal/adapter/auth/grpc_auth.go:93-101`, `internal/adapter/auth/http_middleware.go:82-90`.
- Unknown request types fail closed on `ledger:WriteOps`. `internal/adapter/auth/request_scope.go:11-18`, `request_scope.go:109-110`.
- Bulk and atomic-apply endpoints check the scope of each element in the handler. `internal/adapter/http/handlers_bulk.go:74-105`, `internal/adapter/http/handlers_atomic_apply.go:61-76`. gRPC Apply does the same per request. `internal/adapter/grpc/auth_interceptor.go:290-307`.
- Peer listener: cluster secret compared in constant time; a user bearer token is never accepted as a peer credential; a secret sent to a public listener is rejected. `internal/adapter/grpc/auth_interceptor.go:160-209`.

## 5. Ranked risks

Ranking is by expected impact on money or data, then by how easy the path is to reach. Each item states what is observed and what is inferred.

1. High. No per-ledger authorization. Scopes are cluster-wide. A token with `ledger:ReadTransaction` reads every ledger, and `ledger:WriteTransaction` writes to every ledger. The ledger name is only a path parameter; no route compares it with the caller's claims.
   Evidence: `internal/adapter/auth/scopes.go:24-38`, `internal/adapter/http/handler.go:148-162` (ledger reads under one scope, `{ledgerName}` unchecked), `internal/adapter/http/handler.go:129-137`, `internal/adapter/http/handler.go:218-231`, `internal/adapter/auth/grpc_auth.go:96-103`.
   Inferred impact: any multi-tenant deployment on one cluster shares read and write access across tenants. Confirm whether one cluster is ever shared between customers.

2. High. `force` disables the overdraft check for any caller with transaction write scope. Negative balances on any account (except `world`, which is never checked) become possible, which breaks the balance invariant the ledger is meant to protect. Reachable through the public proto on gRPC Apply and through the protobuf-JSON batch decoder on `/_/apply`. The single-transaction HTTP route does not map `force` (no reference in `internal/adapter/http/handlers_create_transaction.go`), but the revert route does.
   Evidence: `internal/domain/processing/processor_posting.go:119-141`, `internal/domain/processing/processor_transaction.go:386-387`, `internal/domain/processing/processor_revert_transaction.go:132-134`, `internal/adapter/http/handlers_revert_transaction.go:17`, `internal/adapter/http/handlers_revert_transaction.go:62`, `internal/adapter/http/atomic_apply_json.go:51`, `misc/proto/bucket.proto:575`, `misc/proto/bucket.proto:583`, `misc/proto/raft_cmd.proto:361`.
   Note: account-type checks still apply under force (`processor_transaction.go:159-164`), so force does not bypass the chart of accounts.

3. High (if clients retry after TTL). Idempotency expires. After the TTL (default 24 h) the stored outcome is dropped, and the same key executes again as a new transaction. Only a `reference` blocks the second copy. Transactions without a reference can therefore be paid twice by a retry that arrives after the TTL. With TTL 0 the store never expires, so state grows without bound.
   Evidence: `cmd/server/server.go:209`, `cmd/server/server.go:670`, `internal/infra/state/idempotency_store.go:70-72`, `internal/infra/state/machine.go:1543-1544`, `internal/domain/processing/processor_transaction.go:28-43`, `internal/bootstrap/config.go:363-367`.

4. Medium. Idempotency keys are global, not scoped to ledger or caller. The lookup is by the key string alone. Reusing a key for a different ledger or a different client returns a conflict (a valid client can be blocked by another's key), and an identical request from another caller replays the first caller's log sequences.
   Evidence: `internal/infra/state/machine.go:1531-1553`, `internal/infra/state/machine.go:1586-1596`.
   Replay needs the same proposal hash, which covers ledger, postings and metadata, so guessing is hard; the risk is mostly collision and key existence disclosure.

5. Medium. Owner-less OIDC superuser. Any token from a trusted issuer that carries `superuser: true` gets all 14 scopes, including `ledger:WriteCluster` (which can change cluster policy and membership). The superuser claim is only checked against a key allowlist on the Ed25519 path. Whether this is exploitable depends on whether the IdP lets users set custom claims.
   Evidence: `internal/adapter/auth/grpc_auth.go:93-101`, `internal/adapter/auth/http_middleware.go:82-90`, `internal/adapter/auth/grpc_auth.go:240-252`, `internal/adapter/auth/scopes.go:36-37`.

6. Medium. No audience check on JWTs. Only issuer and expiry are checked. A token the same IdP issued for another service is accepted by the ledger if it carries an allowed scope name.
   Evidence: `internal/adapter/auth/grpc_auth.go:253-259`. No `aud` or `azp` check exists anywhere under `internal/adapter/auth` or `internal/bootstrap`.

7. Medium. Mirror ledgers make the server connect to caller-chosen endpoints. Creating a ledger with a mirror source requires only `ledger:WriteLedger`. Admission checks the URL scheme and host for HTTP sources and the DSN shape for Postgres, but not the destination against an allowlist. The worker then opens connections to that address with the supplied credentials (including AWS IAM). This is a server-side request forgery and credential-use path. The worker itself was not reviewed.
   Evidence: `internal/adapter/http/handler.go:218-219`, `internal/application/admission/validate_order.go:428-492`, `internal/application/admission/validate_order.go:462-478`.

8. Medium. Skipped orders look like successes. An order that lists `INSUFFICIENT_FUNDS` or `REFERENCE_CONFLICT` in its skippable reasons returns a normal success with an `OrderSkipped` log. A client that does not read the log can believe money moved. Which reasons are allowed is decided by an admission whitelist that was not reviewed.
   Evidence: `internal/domain/processing/processor.go:323-358`, `internal/domain/processing/processor_skippable.go:37-65`.

9. Medium (depends on network isolation). The peer listener grants system authority. With auth disabled, or without a cluster secret, a peer-listener call is treated as an internal system action with all scopes. Plaintext peer calls are accepted when auth is disabled.
   Evidence: `internal/adapter/grpc/auth_interceptor.go:76-87`, `internal/adapter/grpc/auth_interceptor.go:175-190`, `internal/adapter/grpc/auth_interceptor.go:228-245`, `internal/adapter/auth/grpc_auth.go:113-119`.

10. Low-medium. Frozen failures block retries. A committed failure (for example insufficient funds) is stored under the key. A client that retries with the same key after funding the account gets the same failure until the TTL passes, so a fixed retry needs a new key. This is correct for at-most-once but easy to misuse.
    Evidence: `internal/infra/state/machine.go:1652-1666`, `internal/infra/state/machine.go:1554-1566`.

11. Low. Ed25519 scope enforcement needs the key file. Without `--ed25519-keys-file`, the key-level scope and superuser checks do not run for EdDSA tokens. The composite key set then trusts whatever keys the OIDC issuers publish.
    Evidence: `internal/bootstrap/module.go:2144-2161`, `internal/adapter/auth/grpc_auth.go:240-252`.

12. Low. Revert has no ownership or age check. Any caller with transaction write scope can revert any transaction on any ledger it can name (see risk 1). Reverts are compensating and visible in the audit chain, so this is an authorization gap rather than a money gap.
    Evidence: `internal/domain/processing/processor_revert_transaction.go:29-42`, `internal/adapter/http/handler.go:230`.

13. Low. `/clusterz` is unauthenticated. It is not in the public list of the auth middleware, but no scope guard is attached, so anonymous callers reach it. It returns only ready or not ready.
    Evidence: `internal/adapter/http/handler.go:103-108`, `internal/adapter/auth/http_middleware.go:41-48`, `internal/adapter/http/handlers_health.go:53-62`.

## 6. Controls that were verified

- Each order runs against its own overlay; a skipped order is rolled back without touching the parent state. `processor.go:296-321`.
- Volume arithmetic is overflow-checked and rejects instead of wrapping. `processor_posting.go:143-200`.
- Balance reads go through the coverage gate; a missing declaration is an admission bug, not a silent zero. `processor_posting.go:33-44`, `processor_posting.go:106-109`.
- Double revert is rejected before any posting is applied. `processor_revert_transaction.go:29-42`.
- Idempotent replay returns the stored outcome without a new log or audit entry. `machine.go:1586-1596`.
- Idempotency body conflicts are detected by hash. `machine.go:1545-1553`.
- Unknown request types fail closed. `request_scope.go:109-110`, `request_scope.go:145-146`.
- The cluster secret cannot be used as a user token on a public listener. `auth_interceptor.go:160-173`.
- Peer secret comparison is constant-time. `auth_interceptor.go:203`.
- Signing keys must be 32-byte Ed25519 public keys. `validate_order.go:499-510`.
- Unsigned signing-management requests are refused after bootstrap. `admission.go:1127-1162`.

## 7. Open questions for the owners

- Is one cluster ever shared by several customers or tenants? If so, risk 1 is critical.
- Should `force` be restricted to a separate scope or to operators? Today it rides on transaction write.
- What TTL do clients expect, and do they send references on every transaction? Risk 3 depends on both.
- Does the IdP let users set custom claims such as `superuser`? Risk 5 depends on that.
- Which failure reasons may be listed as skippable by clients? That whitelist was not reviewed.
- Is the peer port reachable from outside the cluster network when auth is off?
