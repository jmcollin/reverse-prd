# Reverse PRD: Formance-style programmable ledger (Go)

Scope of this reverse PRD: what the code does for accounts, postings, balances, transactions, idempotency, and API access with scoped tokens. Built from a targeted read of about 50 tool calls, not a full audit. Paths are repo-relative. Line ranges are from the files as read. Items marked **verify** were not confirmed in the code I read.

## 1. What the system is

A double-entry ledger service. Every money movement is a posting from a source account to a destination account, per asset and per color (a sub-bucket of the same account and asset). Each ledger keeps:

- Volumes per (account, asset, color): `Input` (credits) and `Output` (debits). Balance = Input - Output.
- Transactions with a monotonically increasing ID per ledger, plus references, metadata, timestamps and a reverted flag.
- An append-only audit chain of logs, with per-ledger log sequences and a hash-chained audit entry per proposal.

Writes go through Raft. Admission (`internal/application/admission`) plans and preloads state, then the FSM (`internal/infra/state/machine.go`) applies orders deterministically through the processor (`internal/domain/processing`). Clients reach the service over HTTP (`internal/adapter/http`) and gRPC (`internal/adapter/grpc`). Auth is JWT/OIDC or self-issued Ed25519 tokens, mapped to granular scopes (`internal/adapter/auth`).

## 2. Business rules (as implemented)

| Rule | Where |
|---|---|
| A source account may not go below zero unless the posting is forced or the source is `world`. Check is `Input >= Output + amount`, with overflow treated as failure. | `internal/domain/processing/processor_posting.go:119-141` |
| Every add to Input or Output uses checked uint256 arithmetic. Overflow rejects the whole order, so money cannot wrap. | `internal/domain/processing/processor_posting.go:150-164`, `:185-196` |
| `world` is the unbounded source. It is matched by exact string. | `processor_posting.go:120`, `processor_account_type.go:140` |
| A transaction must move at least one posting. | `internal/domain/processing/processor_transaction.go:127-129` |
| Transaction references are unique per ledger; a duplicate is a conflict. | `processor_transaction.go:28-43` |
| A transaction ID or log ID that would wrap is refused before any mutation. | `processor_transaction.go:109-113`, `internal/domain/processing/processor_apply.go:70-72` |
| A transaction can be reverted once. Revert posts the reverse postings and marks the original. | `processor_revert_transaction.go:24-42`, `:132-141` |
| Writes to a deleted ledger are refused. | `processor_apply.go:22-30` |
| Mirror-mode ledgers accept only schema/config operations; postings are applied with the balance check skipped. | `processor_apply.go:39-42`, `:134-147`; `processor_mirror.go:269`, `:465` |
| Account types match addresses by longest match. In STRICT mode an unmatched address is rejected; in AUDIT mode it is silently allowed. | `internal/domain/processing/processor_account_type.go:139-154` |
| Idempotency: a batch key replays the stored outcome for an identical batch, conflicts for a different one, and expires after its TTL. | `internal/infra/state/machine.go:1531-1579`, `internal/domain/processing/processor.go:439-447` |
| A replayed outcome creates no new log and no audit entry. | `machine.go:1586-1589` |

## 3. Main flows

1. **Create transaction (HTTP)**: `internal/adapter/http/handlers_create_transaction.go:36` builds a request, then `applyRequests` (`internal/adapter/http/server.go:51-67`) submits it. Admission resolves numscript or plain postings, preloads volumes, and proposes through Raft. The FSM runs `processCreateTransaction` and `applyPosting`.
2. **Revert**: `handlers_revert_transaction.go:23-82` parses a JSON body (including `force`, `atEffectiveDate`, `metadata`) and submits a revert order. The processor reverses each posting, checks the reverted bitset, and marks the original as reverted.
3. **Bulk and atomic apply**: `handlers_bulk.go`, `handlers_atomic_apply.go`. Each request's required scope is checked before submission (`handlers_atomic_apply.go:61-75`).
4. **Auth**: `internal/adapter/auth/http_middleware.go:31-100` and `grpc_auth.go:52-107`. No token means anonymous scopes; a bad token is 401; a valid token expands its scopes through the mapping. Scope gates are `RequireScope` (HTTP) and `AuthorizeGRPC` (gRPC).
5. **Backup and restore**: checkpoint files are verified by sha256 against the manifest (`internal/infra/backup/manifest.go:79-95`; `internal/application/ctrl/file_fetcher.go:103-157`).

## 4. Ranked risks

Ranking: impact on money first, then data corruption, then unauthorized access. Each risk lists the evidence and the mitigation I would add.

### R1. Balance check bypass via `force`, gated only by transactions:write (high)

`force` disables the source-balance check. It is set from several places, and none of them checks a separate privilege:

- The revert HTTP body accepts `"force": true` and passes it through (`internal/adapter/http/handlers_revert_transaction.go:17`, `:62`). The revert processor then calls `applyPosting(..., order.GetForce(), ...)` (`internal/domain/processing/processor_revert_transaction.go:132-134`).
- The create-transaction order has a `force` field described as "Skip balance checks when true" (`internal/proto/raftcmdpb/raft_cmd.pb.go:2883`). It reaches `applyPosting` (`internal/domain/processing/processor_transaction.go:387`) and the numscript VM store (`processor_transaction_numscript.go:58`, `:122`). The gRPC and signed-batch paths can set it; I did not find it set from the plain HTTP create handler.
- Authorization for these requests is by request type only. `requiredScopeForLedgerApply` maps CreateTransaction and RevertTransaction to `ScopeTransactionsWrite` regardless of `force` (`internal/adapter/auth/request_scope.go:123-127`).

Effect: a holder of a plain transactions:write token can drive an account negative and create money out of nothing from the ledger's point of view, with no separate admin scope.

Mitigation: require a distinct scope (for example `transactions:force`) for any request with `force=true`, enforce it in `RequiredScopeForRequest` and at the HTTP/gRPC boundary, and log forced postings.

### R2. Superuser claim on OIDC tokens grants every scope without a key check (high)

For any token that passes OIDC issuer validation, `"superuser": true` in the claims makes `isSuperuserMode` true, and the request gets `allScopes()`. That includes `ledger:admin` (ClusterRead/ClusterWrite) and every write scope (`internal/adapter/auth/grpc_auth.go:93-101`; `internal/adapter/auth/http_middleware.go:82-88`; `grpc_auth.go:166-170`).

The superuser check is enforced only for self-issued EdDSA tokens, and only when `Ed25519AllowedScopes` is configured (`grpc_auth.go:236-252`). For OIDC tokens the code checks only the issuer (`grpc_auth.go:253-255`) and never calls `enforceSuperuserClaim`.

Effect: whoever controls a trusted IdP, or any token from it carrying a `superuser` claim, has full cluster control. The blast radius is the whole cluster, not one ledger.

Mitigation: honor `superuser` only for keys listed in `Ed25519SuperuserKeys`, or require an explicit allowlist of OIDC issuers and subjects for superuser. Do not trust a bare custom claim.

### R3. Idempotency expiry allows a second execution of the same payment (medium-high)

A replay returns the stored outcome only while `!IsExpired(stored, effectiveDate)` (`internal/infra/state/machine.go:1543-1544`). After expiry, the same key and the same body run again as a new write, and the outcome is written again (`machine.go:1502`, `:1754`). Expired keys are also evicted (`internal/infra/state/idempotency_eviction_scheduler.go:108`; `machine_technical_updates.go:325`).

Effect: a client that retries a payment after the TTL, for example after a timeout, pays twice. The default TTL and whether 0 means "never expire" could not be confirmed in the code I read (**verify**: `internal/bootstrap/config.go:210`, `:359-366`).

Mitigation: make the default TTL long or infinite for write keys, document the window to clients, and return a distinct error when a key is reused after eviction.

### R4. Idempotency key covers only the first order of a batch in preload (medium)

For a batch, the key is attached to the needs of the first order only (`internal/application/admission/admission.go:692-698`). The comment says the FSM dedups per proposal. The hash covers all orders in the proposal (`processor.go:439-447`). This works for the FSM, but a partial preload failure of the first order can change which key is found at apply time. I did not trace that path to a concrete failure (**verify**).

Mitigation: add a test that a batch whose first order fails admission still produces the same replay and conflict outcome as a retried batch.

### R5. Account-type enforcement is silent in AUDIT mode (medium)

In AUDIT mode an address that matches no account type is allowed with no log and no flag (`internal/domain/processing/processor_account_type.go:149-153`). The chart of accounts is therefore advisory: postings to unmapped accounts are accepted and not recorded as violations. This can make reports and reconciliations wrong without any error.

Mitigation: emit an audit event or failure detail when an AUDIT-mode posting matches no type, and surface it in `ledgerctl` / the audit API.

### R6. `world` is an exact-string special case in the balance check (medium, verify)

The balance check is skipped when `posting.GetSource() == "world"` (`processor_posting.go:120`). The account-type check also skips `world` (`processor_account_type.go:140`, `:167`). If account names are not reserved, a user can create a non-world account that is treated specially, or a name that differs only by case or whitespace may bypass the rule. I did not confirm reservation of `world` at admission (**verify**: the account-name validation in `internal/domain`).

Mitigation: reserve `world` in name validation and document it.

### R7. Mirror ledgers apply postings with the balance check off (medium, by design)

Mirror-mode ledgers apply every posting with `skipBalanceCheck = true` (`processor_mirror.go:269`, `:465`). The mirror source is trusted to be consistent, so a negative balance can appear on a mirror with no local check. User writes to mirror ledgers are blocked except schema operations (`processor_apply.go:39-42`, `:134-147`).

Mitigation: alert on mirror balances below zero, and keep the mirror path behind the same admin scope as R1.

### R8. Peer and auth configuration defaults (medium, verify)

- With auth disabled, the API is open: `bootstrap/config.go:509-520` only warns about unused credentials. Whether `--auth-enabled` defaults to false was not confirmed (**verify**: flag definition under `cmd/`).
- The cluster secret is optional when auth is off (`internal/adapter/auth/grpc_auth.go:37`, comment "empty = disabled"). Peer RPC is then unauthenticated on the same network.
- When auth is on, the code enforces TLS `required` and a cluster secret (`bootstrap/config.go:498-504`). This is a good control.

Mitigation: default auth on, or refuse to start without auth outside an explicit dev mode.

### R9. `RemoveNode --force` bypasses consensus (medium, admin only)

Force-removal of a node runs on the leader directly and skips Raft (`internal/adapter/grpc/server_cluster.go:528-543`). It needs `ledger:admin` (ClusterWrite). A wrong force-remove can leave the cluster without quorum or with a stale membership view.

Mitigation: require a second confirmation or a maintenance-mode check before forced removal.

### R10. Numscript missing-funds error loses account and color (low)

`convertVMError` maps a VM missing-funds error to `ErrInsufficientFunds` with only asset, amount and balance. Account and color are not set, so `ColorKnown` is false (`internal/domain/processing/numscript/vm.go:176-187`). The result is a correct rejection, but the error can point at the wrong bucket when colors are used.

Mitigation: carry account and color through the VM error.

## 5. Things that are already sound (for the record)

- Checked uint256 arithmetic on every volume change (`processor_posting.go:150-196`).
- ID and log sequence exhaustion refused before mutation (`processor_transaction.go:109-113`, `processor_apply.go:70-72`).
- Revert once only, via the reverted bitset (`processor_revert_transaction.go:29-42`).
- Replays create no duplicate log or audit entry (`machine.go:1586-1589`).
- Backup restore verifies sha256 and size against the manifest (`internal/infra/backup/manifest.go:79-95`; `internal/application/ctrl/file_fetcher.go:157`).
- Fail-closed scope mapping for unknown request variants (`internal/adapter/auth/request_scope.go:11-16`), with an exhaustiveness test referenced in the comment at `request_scope.go:27`.
- Auth with TLS and cluster-secret is enforced at startup (`bootstrap/config.go:498-504`).
- Anonymous access is opt-in and empty by default (`bootstrap/module.go:2215-2244`; `internal/adapter/auth/http_middleware.go:55-58`).

## 6. Open questions

1. Who may set `force` on the gRPC and signed-batch paths in production, and is there a deployment rule that forbids it? (R1)
2. Is `"superuser": true` in any trusted IdP's token a supported feature? (R2)
3. What is the default `--idempotency-ttl`, and is 0 "never expire"? (R3)
4. Is `world` reserved in account-name validation? (R6)
5. Is `--auth-enabled` default true or false? (R8)
