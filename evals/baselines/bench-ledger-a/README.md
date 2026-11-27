# Reverse PRD: Formance Ledger v3 (Go)

Scope of this reverse PRD: the financial core under `internal/` (domain processing, FSM apply path, admission, HTTP and gRPC adapters, auth). Files under `docs/` and `.env`/credential files were not read. Line ranges are from the working tree at the time of reading. Items marked "unverified" were not fully traced.

## 1. Product summary

A clustered (Raft) double-entry ledger. Clients create ledgers, define chart-of-accounts types and enforcement modes, submit transactions (posting lists or Numscript), revert transactions, attach metadata, query volumes and balances, and subscribe event sinks (NATS, ClickHouse, HTTP, Kafka, Databricks). Writes go through admission, are proposed to Raft, applied by a deterministic FSM, and written to an append-only, hash-chained audit log.

## 2. Business rules

- Balance: a posting debits `source` only if `input - output >= amount`, unless the account is `world` (unbounded) or the order carries `force` (`internal/domain/processing/processor_posting.go:119-141`).
- Volumes are uint256 with overflow rejection on both sides, so money cannot wrap silently (`internal/domain/processing/processor_posting.go:150-164`).
- Transactions are immutable. Reverting creates a compensating transaction with source and destination swapped, same asset and color, and marks the original as reverted (`internal/domain/processing/processor_revert_transaction.go:14-42, 102-141`). A second revert of the same transaction is rejected (`processor_revert_transaction.go:40-42`).
- Account-type rules: an account matching no declared type is rejected only in STRICT mode (`internal/domain/processing/processor_account_type.go:148-155`).
- Idempotency: a key with the same proposal hash replays the frozen outcome; a key with a different body is a conflict; outcomes expire after a cluster TTL (`internal/infra/state/machine.go:1540-1579, 1748-1762`).
- Deleting a ledger is a soft delete (`DeletedAt`), after which apply is refused, and the data is purged in the same merge (`internal/domain/processing/processor_ledger.go:133-154`; `internal/domain/processing/processor_apply.go:16-30`).
- Permissions are granular scopes mapped from virtual scopes (`ledger:read`, `ledger:write`, `ledger:admin`) (`internal/adapter/auth/scopes.go:64-91`).

## 3. Main flows

1. Write: HTTP/gRPC handler, then `Admission.resolveBatch` (signature and idempotency-key checks, `internal/application/admission/admission.go:1078-1116`), then preload and plan, then Raft propose, then FSM `Apply` (`internal/infra/state/machine.go:1529-1762`), then audit entry plus idempotency freeze.
2. Revert: `processRevertTransaction` (see rules above).
3. Event delivery: committed logs go to sinks (`internal/application/events/`). The HTTP sink POSTs event payloads to a configured endpoint (`internal/application/events/sink_http.go:64-104`).
4. Mirror: a worker pulls from a remote HTTP source with OAuth2 client credentials (`internal/application/mirror/manager.go:339`).
5. Cluster: membership changes via Raft, plus a leader-only force-remove that bypasses consensus (`internal/adapter/grpc/server_cluster.go:528-543`).

## 4. Ranked risks

Ranking weighs money impact, then data loss, then exposure, then likelihood.

1. **Critical: `force` skips the balance check for any `transactions:write` token.** `force` is a per-order flag with no separate scope. The HTTP scope map sends both create and revert to `ScopeTransactionsWrite` (`internal/adapter/auth/request_scope.go:124-127`), and `ledger:write` includes it (`internal/adapter/auth/scopes.go:78-81`). With force set, `applyPosting` skips the source balance check (`internal/domain/processing/processor_transaction.go:386-387`; `internal/domain/processing/processor_revert_transaction.go:134`; `internal/domain/processing/processor_posting.go:119-120`). Numscript gets the same bypass (`internal/domain/processing/processor_transaction_numscript.go:58, 122`). Effect: any writer can overdraw non-world accounts and create money-like negative balances. Fix: a dedicated `transactions:force` scope and an audit flag on forced orders.

2. **High: no per-ledger authorization.** Scopes are cluster-wide. Nothing in the scope mapping or the HTTP/gRPC auth path binds a token to a ledger name; `scopes.go:69-89` expands virtual scopes without a ledger dimension, and `internal/adapter/auth/scope_context.go` has no ledger check. A token with `ledger:read` reads every ledger on the cluster (balances, transactions, metadata, audit), and `ledger:write` writes to any of them. If one cluster hosts several tenants, this is cross-tenant exposure. Unverified: whether an upstream gateway enforces this.

3. **High: `ledger:write` can delete and promote ledgers, with no confirmation and an irreversible purge.** `DELETE /v3/{ledger}` maps to `ScopeLedgersWrite` (`internal/adapter/auth/request_scope.go:36-37`) and is a bare call with no confirmation or dry run (`internal/adapter/http/handlers_delete_ledger.go:10-27`). The processor soft-deletes, then the merge purges all ledger data (`internal/domain/processing/processor_ledger.go:140-156`). Whether backups exist is outside this scope.

4. **High: double posting on retry when no `Idempotency-Key` is sent.** The header is optional. Empty keys are accepted (`internal/application/admission/admission.go:1164-1168`), the key is read straight from the header (`internal/adapter/http/handlers_create_transaction.go:36`), and admission only attaches dedup when the key is non-empty (`internal/application/admission/admission.go:692-698`). A client that times out and retries creates the transaction twice, and that is the most likely real-world "paid twice" path. Fix: require the key on money-moving routes.

5. **High: signed batches have no nonce or timestamp, and unsigned writes are the default.** Verification checks the Ed25519 signature over the payload and the key id only (`internal/application/admission/admission.go:1088-1101`). No replay window or nonce exists in the signing path (grep of `internal/domain/crypto/signing/` and `internal/adapter/http/signed_request.go` found none). A captured signed batch without an idempotency key replays indefinitely. Separately, unsigned writes pass unless `RequireSignatures` is set (`internal/application/admission/admission.go:1156-1158`), and that flag is off by default (unverified default value).

6. **Medium-high: idempotency keys are a global namespace, not scoped by ledger or caller.** The store is a single map keyed only by the key hash (`internal/infra/state/idempotency_store.go:35-55`). The FSM replays a stored outcome whenever the hash matches (`internal/infra/state/machine.go:1543-1576`), returning log references that admission then reads back (`internal/application/admission/admission.go:932-978`). The hash covers order business intent (`internal/domain/processing/processor.go:439-448, 515-521`). Unverified: whether the ledger name is inside those bytes. If it is not, caller B can send caller A's key and body and receive A's log sequence, which exposes A's transaction.

7. **Medium: transient failures are frozen and replayed for the whole TTL.** Failures of kind Validation, NotFound, AlreadyExists, Conflict or Precondition are stored under the key (`internal/domain/errors.go:281-288`; `internal/infra/state/machine.go:1966-1996`). Insufficient funds or missing preload can be retryable in practice, and a retry with the same key then returns the old failure until expiry, even after the funds arrive. Clients need to be told to use a fresh key after a retryable failure.

8. **High: event HTTP sink accepts any endpoint, with no SSRF or host guard, and sends full event data.** `validateOrderSinkURL` checks only NATS and ClickHouse URLs (`internal/application/admission/validate_order_sink_url.go:13-30`). HTTP sinks are not validated and POST to any URL (`internal/application/events/sink_http.go:64-104`). Adding a sink needs `ops:write` (`internal/adapter/auth/request_scope.go:60-63`). A writer with ops rights can point sinks at internal metadata endpoints (SSRF) or export every committed transaction to an external host. Sink credentials are redacted on read (`internal/adapter/http/handlers_get_events_sinks.go:27`).

9. **Medium: mirror source is an outbound HTTP client to a user-supplied URL, carrying OAuth2 secrets.** `internal/application/mirror/manager.go:339` builds a client for a configured source, and the URL is only parsed (`internal/application/admission/validate_order.go:463`). Same SSRF class as risk 8. Secrets are redacted in responses (`internal/adapter/http/atomic_apply_response.go:26, 48`).

10. **Medium: AUDIT enforcement mode silently accepts unmatched accounts.** Non-STRICT mode hits a `continue` with no record and no error (`internal/domain/processing/processor_account_type.go:148-155`). AUDIT therefore produces no violation log in this path, so the chart of accounts can drift without any trace. Unverified: whether a separate audit log is written elsewhere.

11. **Medium: leader-only force-remove of a node bypasses consensus.** `server_cluster.go:528-543` runs `RemoveNode` with `force` outside Raft, gated only by the cluster scope and the leader check. A mistaken force-remove can leave membership and log state inconsistent across nodes. Operator tooling is the only guard.

Mitigations seen: uint256 overflow checks (risk-free arithmetic), a bitset guard against double revert (`processor_revert_transaction.go:40-42, 141`), fail-closed scope for query checkpoints (`request_scope.go:92-108`), anonymous access off by default (`internal/bootstrap/config.go:29-34`), and redaction on ledger, sink and mirror reads.

## 5. Open questions

- Is there a gateway in front that enforces ledger-level tenancy (risk 2)?
- Default of `RequireSignatures` (risk 5).
- Whether the ledger name is part of the hashed order bytes (risk 6).
- Backup and retention policy before ledger purge (risk 3).
