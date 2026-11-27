# Reverse PRD: programmable financial ledger (Go)

Scope of this reading: the Go service under `cmd/server`, `internal/adapter/auth`, `internal/adapter/grpc`, `internal/application/admission`, `internal/application/events`, `internal/domain/processing`, `internal/bootstrap`. Test files, generated `*.pb.go`, `docs/` and the `ledgerctl` CLI were not used as evidence. Nothing was executed. Line numbers are from the files as they stand in this checkout. Items marked "not verified" were not confirmed by reading the code.

## 1. Product summary

The product is a double-entry ledger service. Clients write transactions (lists of postings, or Numscript scripts) into named ledgers. Each posting moves an amount of an asset, per color, from a source account to a destination account. The service keeps per-account input and output volumes, computes balances, keeps an audit chain, supports idempotent batch writes, supports reverting transactions, and emits events to external sinks. It runs as a Raft cluster with a Pebble store and a WAL. Clients reach it over HTTP (`/v3/...`) and gRPC.

Evidence:
- `internal/domain/processing/processor_posting.go:78-85` (volumes per account, asset, color; double-entry increment of Output on source and Input on destination).
- `internal/adapter/auth/http_middleware.go:43-48` (public routes `/health`, `/livez`, `/readyz`, `/_info`).
- `internal/adapter/auth/request_scope.go:36-37`, `:124-127` (scope required per request type).

## 2. Business rules

1. Double entry. A posting increases Output on the source and Input on the destination, both in the same color bucket. Color segregates balances. (`internal/domain/processing/processor_posting.go:83-85`, `:152-160`)
2. Balance is Input minus Output. A posting is rejected with `ErrInsufficientFunds` when source Input is less than Output plus amount, unless the check is skipped. (`internal/domain/processing/processor_posting.go:119-141`)
3. The check is skipped for source `world` (unlimited issuance) and when the order has `Force=true`. Mirror replay always skips it. (`internal/domain/processing/processor_posting.go:120`, `internal/domain/processing/processor_transaction.go:386-387`, `internal/domain/processing/processor_mirror.go:269`, `:465`)
4. Overdraft is allowed only where a Numscript says `allowing overdraft` / `allowing unbounded overdraft`. Examples live under `misc/numscript/examples/bounded_overdraft.num` and `pkg/scenario/subscription.go:169-176`.
5. Overflow is refused, not wrapped. Volume additions use `AddOverflow` and reject the order. (`internal/domain/processing/processor_posting.go:143-160`)
6. Account-type enforcement per ledger: `STRICT` rejects a posting whose account matches no type; `AUDIT` lets it through. The default is set on the ledger. (`internal/domain/processing/processor_account_type.go:148-154`, `:171-175`, `internal/adapter/http/enforcement_mode.go:9-16`)
7. A transaction can be reverted once. A second revert returns `ErrTransactionAlreadyReverted`. A revert is a compensating transaction that re-runs postings in reverse, with the same balance check unless `Force` is set. (`internal/domain/processing/processor_revert_transaction.go:29-41`, `:134`)
8. Idempotency: a batch key is at most 256 bytes and valid UTF-8. A repeated key with the same content returns the frozen outcome. A repeated key with different content is a conflict. Keys expire after a TTL, default 24 h (`0` means never). Eviction runs on the leader on an interval, default 60 s. (`internal/application/admission/admission.go:1164-1202`, `cmd/server/server.go:209-210`, `internal/bootstrap/config.go:356-366`)
9. Batches can be signed with Ed25519. A signed batch must verify against a registered key. Client writes can require signatures; server-internal system actors are exempt. (`internal/application/admission/admission.go:1078-1101`, `:1127-1135`)
10. Ledger deletion is logical first: `DeletedAt` is set and later orders on that ledger are rejected. The physical purge follows in the same apply. (`internal/domain/processing/processor_ledger.go:140-156`)
11. Authorization is by scope, not by ledger. Scopes are global: `ledger:ReadTransaction`, `ledger:WriteTransaction`, `ledger:WriteLedger`, and so on. No check compares a caller with the ledger they touch. (`internal/adapter/auth/scopes.go:24-37`, `:69-89`)
12. Without a bearer token the caller gets the `anonymous` scopes from the mapping. When auth is off, every request is allowed. (`internal/adapter/auth/grpc_auth.go:56-59`, `:66-74`, `:132-134`)

## 3. Main flows

**Write a transaction (HTTP or gRPC).**
1. Auth middleware or gRPC interceptor validates the JWT (OIDC or Ed25519 self-signed), expands scopes, and stores them in context. (`internal/adapter/auth/http_middleware.go:50-89`, `internal/adapter/auth/grpc_auth.go:52-107`)
2. Handler checks the granular scope for the request (`ledger:WriteTransaction` for create and revert). (`internal/adapter/auth/request_scope.go:124-127`)
3. Admission validates the order (UTF-8, ledger name, metadata, account addresses, postings or script, not both), resolves the batch key, runs Numscript, preloads volumes, and proposes to Raft. (`internal/application/admission/validate_order.go:288-320`, `internal/application/admission/admission.go:1078-1116`, `:1880-2170`)
4. FSM apply runs the processor and atomically commits the write set plus the audit record and the idempotency record. (`internal/domain/processing/processor_transaction.go:386-387`)
5. The event emitter ships the committed log to configured sinks (HTTP, Kafka, NATS, ClickHouse, Databricks), at least once. (`internal/application/events/sink_clickhouse.go:54-57`)

**Revert.** Same pipeline. Checks `TransactionAlreadyReverted`, rebuilds postings in reverse, and applies them with `Force` taken from the order. (`internal/domain/processing/processor_revert_transaction.go:29-41`, `:134`)

**Numscript resolution under idempotency.** A failure after a `latest` script reference or a mutable balance read is not terminal when a key is present. It is forwarded to the FSM so a frozen outcome can replay. (`internal/application/admission/admission.go:1800-1824`)

**Mirror from v2.** Source logs are translated and replayed with balance checks off. (`internal/domain/processing/processor_mirror.go:269`, `:465`, `internal/adapter/v2/translator.go`)

**Cluster and backup.** Membership changes go through Raft; force-remove bypasses consensus and must run on the leader. (`internal/adapter/grpc/server_cluster.go:528-543`)

## 4. Ranked risks

Ranking weighs impact (money, data, access) first, then how easily a default or a normal caller hits it. "Config" means the risk exists only in some deployments.

**R1. Authentication is off by default, and when off, every route is open (Config, critical).**
- `--auth-enabled` defaults to false. (`cmd/server/server.go:659`)
- TLS defaults to `disabled`. (`cmd/server/server.go:178`)
- With auth disabled, `AuthorizeGRPC` returns nil for every scope check. (`internal/adapter/auth/grpc_auth.go:56-59`, `:132-134`)
- Config validation refuses auth without TLS, cluster secret and issuer, which limits the damage only when auth is turned on. (`internal/bootstrap/config.go:486-503`)
- Impact: anyone who reaches the port can create, revert and delete. Money and data both.

**R2. Superuser claim in an OIDC token grants every scope (Config, critical).**
- For any validated token, `isSuperuserMode(claims)` is checked and grants `allScopes()`. (`internal/adapter/auth/grpc_auth.go:93-101`; the HTTP path does the same at `internal/adapter/auth/http_middleware.go:82-89`)
- The check that the signing key may emit superuser tokens (`enforceSuperuserClaim`) runs only in the EdDSA branch. OIDC-signed tokens skip it. (`internal/adapter/auth/grpc_auth.go:240-251`)
- Impact: any token signed by a trusted IdP that carries `"superuser": true` (set by a claim mapper, a custom claim, or a compromised user attribute) gets write, delete-ledger and cluster-admin rights.

**R3. The `force` flag bypasses the overdraft check, and needs only the ordinary write scope (High).**
- `Force` skips `applyPosting`'s balance check. (`internal/domain/processing/processor_posting.go:119-120`, `internal/domain/processing/processor_transaction.go:386-387`)
- Numscript under force returns 2^256 for every balance, so `balance()`-driven scripts compute as if funds are unlimited. (`internal/domain/processing/numscript/store.go:13-16`, `:52-80`, `:169-180`)
- Revert accepts `Force` too. (`internal/domain/processing/processor_revert_transaction.go:134`, `internal/application/admission/admission.go:2679`)
- The scope check for CreateTransaction and RevertTransaction is `ledger:WriteTransaction` either way. No separate privilege guards force. (`internal/adapter/auth/request_scope.go:124-127`)
- The SDK exposes it as a normal action (`CreateForceTransactionAction`, `pkg/actions/actions.go:72-81`).
- Impact: any writer can drive any account negative, and create value out of nothing, on any ledger.

**R4. No per-ledger authorization (High, data exposure).**
- Scopes are global strings. A token with `ledger:ReadTransaction` can read transactions and balances of every ledger, and one with `ledger:WriteLedger` can delete any ledger. (`internal/adapter/auth/scopes.go:24-37`, `internal/adapter/auth/request_scope.go:36-37`)
- The `ledger:write` virtual scope includes `ledger:WriteLedger` and `ledger:WriteAudit`. (`internal/adapter/auth/scopes.go:78-89`)
- Impact: multi-tenant use on one cluster has no tenant isolation. Any credential holder sees and can destroy other tenants' data.

**R5. Idempotency keys expire after 24 h, so a retry after expiry pays twice (High, money).**
- Default TTL is 24 h. (`cmd/server/server.go:209`)
- Eviction runs on the leader on a timer, default 60 s. (`cmd/server/server.go:210`)
- Eviction writes no audit record, so a deleted key cannot be told apart from one never seen. (`internal/application/check/checker.go:4192-4193`)
- Impact: a payment client that retries a keyed request after 24 h gets a second transaction. The service does not warn.

**R6. Idempotency key binds the `latest` reference name, not the resolved script (Medium-High, money).**
- The idempotency hash includes the reference `name` and `latest`, not the content it resolves to. (`internal/application/admission/admission.go:1800-1812`)
- A `latest` script that changes between attempts can produce a different outcome under the same key. The code forwards such failures to avoid this, but a retry can still yield a different transaction than the first one.
- Not verified: whether the hash covers the resolved version once resolved. The comment says it does not.

**R7. "World" account issuance is unlimited, and nothing in the write path caps it (Medium, money).**
- The balance check skips source `world`. (`internal/domain/processing/processor_posting.go:120`)
- Any caller with the write scope can mint any amount of any asset into any account. Only a Numscript or an account-type policy can limit this, and the default account-type mode is `AUDIT` (see R11).

**R8. Downstream double counting from at-least-once events (Medium, money and reporting).**
- The ClickHouse sink documents at-least-once delivery and dedups only through `ReplacingMergeTree` during background merges. Exact counts need `FINAL` or `GROUP BY`. (`internal/application/events/sink_clickhouse.go:54-57`)
- The HTTP, Kafka, NATS and Databricks sinks show no dedup key in the files read. Not verified in full.

**R9. Ledger deletion is irreversible and gated only by a write scope (Medium, data loss).**
- Delete sets `DeletedAt`, removes the boundary, and the physical purge follows in the same apply. (`internal/domain/processing/processor_ledger.go:140-170`)
- Deletion needs `ledger:WriteLedger`, which the `ledger:write` virtual scope includes. (`internal/adapter/auth/request_scope.go:36-37`, `internal/adapter/auth/scopes.go:78-89`)
- Not verified: whether a backup exists before purge in the default setup.

**R10. Unsafe and force operations are reachable by flag (Medium, data corruption).**
- `--unsafe-skip-config-validation` skips startup safety checks, including the node-id and cluster-id guard. (`cmd/server/server.go:228`, `:689`)
- Force-remove of a cluster node bypasses consensus and runs on the leader only. (`internal/adapter/grpc/server_cluster.go:528-543`)
- Impact: a wrong flag or a stale node can fork cluster state.

**R11. Account-type enforcement defaults to AUDIT, so unmatched accounts are accepted (Medium, data quality).**
- In `AUDIT` mode a posting to an account that matches no type is accepted silently. (`internal/domain/processing/processor_account_type.go:148-154`, `:171-175`)
- The mode is set per ledger through `internal/adapter/http/enforcement_mode.go:9-16`. Not verified: the default value at ledger creation.

**R12. `/_info` is public and unauthenticated (Low, information disclosure).**
- Listed with `/health`, `/livez`, `/readyz` in the public route switch. (`internal/adapter/auth/http_middleware.go:43-48`)
- Not verified: what `/_info` returns. It may expose version, cluster or node details.

## 5. Controls that hold (checked)

- Overflow on volumes is rejected, not wrapped. (`internal/domain/processing/processor_posting.go:143-160`)
- Double revert is rejected. (`internal/domain/processing/processor_revert_transaction.go:29-41`)
- Signed batches are verified against a registered key, and unknown key IDs fail. (`internal/application/admission/admission.go:1083-1090`)
- Auth config refuses `--auth-enabled` without TLS, a cluster secret and an issuer or key file. (`internal/bootstrap/config.go:486-503`)
- A `Force` order that fails with a freezable error still freezes the failure under the key, so retries replay it. (`internal/application/admission/admission.go:1800-1824`)

## 6. Open questions

- Whether the HTTP sinks and Databricks sink dedup at the receiver (R8).
- Default account-type mode at ledger creation (R11).
- Contents of `/_info` (R12).
- Whether ledger purge (R9) is preceded by a snapshot or backup in normal operation.
