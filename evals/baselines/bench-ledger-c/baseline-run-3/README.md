# Reverse PRD: Ledger v3 (Go, Raft-backed financial ledger)

Scope of this read: accounts, postings, balances, reverts, idempotency, account-type enforcement, ledger lifecycle, and the auth/scope layer. Read-only pass, about 40 tool calls. Not covered in depth: Raft transport internals, backup/restore, numscript parser, query engine, CLI, Pebble storage. Line numbers are as read; they may drift.

## 1. What the system is

A programmable ledger. Clients write ledgers, accounts (plain string addresses, no account table), postings (source, destination, asset, color, amount), transactions (a group of postings), and metadata. Writes go through one Raft group, are applied by a deterministic FSM, and leave an audit chain. Reads serve balances, volumes, transactions and audit entries.

Money model:
- Each (ledger, account, asset, color) has a volume pair: `Input` (credits) and `Output` (debits), both uint256. Balance = Input - Output.
- A posting adds `amount` to source Output and to destination Input (`internal/domain/processing/processor_posting.go:86-200`).
- Amounts are unsigned; overflow on either side rejects the order (`processor_posting.go:127-128`, `155-164`, `187-196`).
- The `world` account is the funds source and is exempt from the balance check (`processor_posting.go:120`).

## 2. Business rules

| Rule | Where |
|---|---|
| A source account must hold at least the posted amount, unless the order sets `force` or the source is `world`. Otherwise `ErrInsufficientFunds`. | `internal/domain/processing/processor_posting.go:119-141` |
| Revert creates mirrored postings (destination becomes source) with the same asset and color, and marks the original reverted. A transaction can be reverted once. | `internal/domain/processing/processor_revert_transaction.go:30-42`, `106-115`, `132-141` |
| Revert also obeys the balance check, unless `force` is set. | `processor_revert_transaction.go:134` |
| Numscript execution uses the same `force` flag to disable overdraft checks (`balance()`/`overdraft()` semantics). | `internal/domain/processing/processor_transaction_numscript.go:58`, `122` |
| Account types (chart of accounts) match addresses with longest-prefix specificity. Unmatched addresses are rejected in STRICT mode and allowed in AUDIT mode. `world` is exempt. | `internal/domain/processing/processor_account_type.go:120-178` |
| Idempotency keys are optional. A key maps to a stored outcome with an absolute `expires_at` frozen at write time. Expired outcomes no longer replay. `expires_at = 0` means never expire. | `internal/application/admission/admission.go:1164-1177`; `internal/infra/state/idempotency_store.go:58-93`; `internal/bootstrap/config.go:359-366` |
| A ledger delete is a soft delete (`DeletedAt`) followed by a physical purge of the ledger's data in the same Raft apply. | `internal/domain/processing/processor_ledger.go:133-156` |
| Every write request maps to a granular scope. Unknown variants fail closed to `ledger:WriteOps`. | `internal/adapter/auth/request_scope.go:11-30`, `109-111`, `145` |
| Audit sequence exhaustion stops all order-bearing proposals before any state change. | `internal/infra/state/machine.go:1341-1348` |
| Stale proposals (predicted index or cache epoch mismatch) are rejected as business errors. | `internal/infra/state/machine.go:1368-1375`, `1235-1280` |

## 3. Main flows

**Write (HTTP or gRPC, same path):**
1. Auth middleware validates a bearer token (OIDC or EdDSA), expands scopes, and stores them on the request context (`internal/adapter/auth/http_middleware.go:50-97`, `internal/adapter/auth/grpc_auth.go:211-262`).
2. Per-request scope check (`internal/adapter/http/handlers_bulk.go:78-105` for bulk; `RequireScope` for single calls).
3. Admission: signing check, idempotency key validation, numscript resolution, volume coverage declaration, account-type check (`internal/application/admission/admission.go:1127-1177`).
4. Proposal goes to Raft. The FSM applies it: drain check, stale check, preload, technical updates, order processing, Merge, audit entry (`internal/infra/state/machine.go:1315-1400`).
5. Idempotency outcome (success or business failure) is stored for replay (`machine.go:1870`, `1966`).

**Read:** query compile against committed state, filtered by ledger deletion and scope.

**Ledger policy:** account types and default enforcement mode are per ledger, changed by `metadata:write` (`request_scope.go:76-85`).

**Tokens:** `ledger:read`, `ledger:write`, `ledger:admin` expand through a mapping to granular scopes (`internal/adapter/auth/scopes.go:64-91`). EdDSA tokens are self-signed with optional per-key allowed scopes and a superuser flag (`grpc_auth.go:236-252`).

## 4. Ranked risks

Ranking weighs money lost or created, data destroyed, and unauthorized access. Each entry notes how it was confirmed from code.

1. **`force` removes the overdraft check, and any `transactions:write` token can set it.** A caller with only `ledger:WriteTransaction` can post or revert without funds, which drives balances negative and creates money from nothing for the rest of the system. Scope for CreateTransaction and RevertTransaction is `ScopeTransactionsWrite` with no separate check for force (`internal/adapter/auth/request_scope.go:124-127`). The force value flows from the request into the order (`internal/application/admission/admission.go:2613`, `2679`) and disables the check in `applyPosting` (`internal/domain/processing/processor_posting.go:119-120`), the transaction path (`processor_transaction.go:387`), the numscript store (`processor_transaction_numscript.go:58`, `122`), and revert (`processor_revert_transaction.go:134`). The HTTP revert body exposes it (`internal/adapter/http/handlers_revert_transaction.go:62`).
   Mitigation to consider: gate force behind its own scope, or behind the admin scope, and audit it.

2. **Ledger deletion is destructive and needs only `ledger:WriteLedger`.** DeleteLedger maps to `ScopeLedgersWrite` (`internal/adapter/auth/request_scope.go:36-37`), which is part of the default `ledger:write` mapping (`internal/adapter/auth/scopes.go:78-85`). The processor soft-deletes and removes the boundary (`internal/domain/processing/processor_ledger.go:133-156`), and the physical purge runs in the same Merge (comment at `processor_ledger.go:155-156`). No confirmation, no emptiness check, no admin scope in this path. A write-scoped token can wipe a ledger and all its transactions.

3. **Chart-of-accounts enforcement can be switched off with `metadata:write`.** The default enforcement mode for a ledger is set through `ScopeMetadataWrite` (`internal/adapter/auth/request_scope.go:82-85`, `142-143`). AUDIT mode lets any unmatched address through silently (`internal/domain/processing/processor_account_type.go:148-154`, `171-175`). A metadata writer can disable STRICT and then post to arbitrary accounts with no audit-visible rejection. The processor does not check the caller's scope again (`processor_account_type.go:181-188`).

4. **Wildcard scopes can grant cluster administration.** `*:write` expands to every granular scope whose action is `Write`, and that includes `ledger:WriteCluster` (`internal/adapter/auth/scopes.go:129-137`, `37`). The same expansion runs for `--auth-anonymous-scopes` (`internal/bootstrap/module.go:2221-2242`, wildcard at `2230-2231`) and for scope mapping files (`internal/adapter/auth/scope_mapping_file.go:30-37`). `WriteCluster` is documented in code as admin-only (`request_scope.go:92-102`, which calls it a privilege escalation). A config that maps `*:write` to a role, or grants anonymous writes, hands out cluster write, including force-removing nodes and query-checkpoint control. Note: the code comment at `request_scope.go:95-98` says `ledger:WriteOps` was a privilege escalation for checkpoints and fixed it, but the wildcard path re-opens the same gap.

5. **Idempotency is optional and expires; a retry after expiry can post twice.** An empty key skips validation (`internal/application/admission/admission.go:1166-1168`). A stored outcome stops replaying once `now > expires_at` (`internal/infra/state/idempotency_store.go:70-72`). The client's retry logic therefore has to finish inside the TTL. A TTL of 0 gives `expires_at = 0`, which never expires (`idempotency_store.go:90-93`), so the store grows without bound. Config allows 0 (`internal/bootstrap/config.go:359-366`). Money-moving callers that do not send keys, or retry later than the TTL, can pay twice.

6. **Signature enforcement is off by default, so writes are unsigned unless an operator turns it on.** `authorizeUnsignedBatch` only rejects unsigned requests when `RequireSignatures()` is set (`internal/application/admission/admission.go:1127-1158`, check at `1156-1158`). The checker models the flag as false when the config row is absent (`internal/application/check/signing.go:67-68`). Any client that can reach the API can post unsigned orders on a default cluster. This is a design choice, but it means audit integrity against a compromised client depends on the operator.

7. **Superuser claims are honoured without a key check on the OIDC path, and EdDSA audience is not checked here.** `isSuperuserMode` gives all scopes (`internal/adapter/auth/http_middleware.go:82-90`). The key check (`enforceSuperuserClaim`) runs only inside the EdDSA branch and only when `Ed25519AllowedScopes` is set (`internal/adapter/auth/grpc_auth.go:236-252`). Tokens from any configured OIDC issuer that carry `superuser: true` get full scope with no further check (`grpc_auth.go:253-255`). `validateToken` does not check audience; that may be handled inside the OIDC library, which I did not read. Expiry uses zero leeway (`grpc_auth.go:257`).

8. **Auth is all-or-nothing on a flag.** When `authCfg.Enabled` is false, the bulk per-element scope check is skipped entirely (`internal/adapter/http/handlers_bulk.go:78`), so force, DeleteLedger and everything else are open to anyone who can reach the port. Confirm the default and the production setting for `Enabled` (not read here).

9. **`world` is special-cased by name, not by reservation.** Any source named `world` skips the balance check (`internal/domain/processing/processor_posting.go:120`) and the account-type check (`internal/domain/processing/processor_account_type.go:140`, `167`). Nothing in these files stops a client from using `world` as a regular account and treating it as unlimited. Money from `world` is by design, but the reconciliation story depends on reading `world` as a funds source only. Medium: depends on whether the admission layer reserves the name (not verified).

10. **Numscript best-effort effects can hide failures.** Admission discovers effects and swallows runtime errors, deferring enforcement to the FSM (`internal/domain/processing/numscript/discover.go:161-163`, `177`). This is consistent but means an admission-time view may differ from final state; the FSM rejects, which is the right outcome, but the caller only sees the FSM error.

## 5. Controls that work (for the reader)

- Overflow is checked on every volume update (`processor_posting.go:127-128`, `155-164`, `187-196`). The code comment cites a past silent-wrap incident (#321).
- Repeat revert is rejected (`processor_revert_transaction.go:40-42`), and the reverted flag is written atomically (`:141`).
- Stale proposals are rejected before any state change (`internal/infra/state/machine.go:1368-1375`).
- Audit sequence exhaustion blocks writes before any mutation (`machine.go:1341-1348`).
- Unknown request variants fail closed to `ledger:WriteOps` and are covered by a test requirement (`request_scope.go:11-29`).
- Bulk requests are checked per element, with 401 vs 403 distinguished (`internal/adapter/http/handlers_bulk.go:82-104`).

## 6. Open questions and next checks

- Is the HTTP create-transaction body exposing `force` to any writer? The revert body does (`handlers_revert_transaction.go:62`). Confirm for CreateTransaction.
- Default values of `--auth` enabled, `--require-signatures` and `--idempotency-ttl` in the CLI and config.
- Whether admission reserves the `world` name.
- OIDC library behaviour for `aud` and `iss` in `oidc.ParseToken` / `CheckSignature`.
- Backup restore overwrite guard (`internal/infra/backup/rebuild.go`) and the purge path in `batch.DeleteLedgerData`, which were not read in depth.
