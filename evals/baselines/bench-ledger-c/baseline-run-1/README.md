# Reverse PRD: Formance Ledger v3 (static review, baseline run 1)

Scope: read-only static review of the Go ledger in this repository (`internal/`, `cmd/ledgerctl/`). No code was run. Focus: money lost, paid twice, wrongly computed, data corrupted, and access to data or actions a caller should not have. Coverage is partial (about 40 reads and searches). Not reviewed in depth: Pebble/WAL storage, backup and restore, mirrors and sinks, the Numscript VM internals, HTTP handler bodies, and ledgerctl. Claims marked **unverified** need a follow-up read before anyone acts on them.

## 1. What the system is

An append-only, Raft-replicated financial ledger. Clients post transactions made of postings (source, destination, asset, amount, color). The ledger keeps running volumes (input and output) per (ledger, account, asset, color) and derives balances from them. Access is controlled by OIDC or EdDSA bearer tokens that carry scopes. Writes go through an admission layer and then a Raft-replicated FSM.

Main packages:
- Auth: `internal/adapter/auth/` (token validation, scope expansion, superuser mode, Ed25519 key allowlists).
- Transport and interceptors: `internal/adapter/grpc/auth_interceptor.go`, `internal/adapter/http/`.
- Admission (validation, signature check, idempotency pre-check, preload, propose): `internal/application/admission/admission.go`.
- FSM apply and business rules: `internal/infra/state/machine.go`, `internal/domain/processing/`.
- Scope per request: `internal/adapter/auth/request_scope.go`.

## 2. Business rules (as implemented)

| Rule | Where |
|---|---|
| A posting debits the source only if `source.input >= source.output + amount`, checked in uint256. The `world` account is exempt. | `internal/domain/processing/processor_posting.go:119-141` |
| Every volume increment is overflow-checked. An overflow rejects the whole order, and the WriteSet is discarded atomically. | `internal/domain/processing/processor_posting.go:127-164`, `:187-196`, `internal/domain/processing/processor_transaction_numscript.go:206-207` |
| Volumes are segregated by color, so balances never mix across colors. | `internal/domain/processing/processor_posting.go:83-85` |
| `force` on a transaction or a revert skips the balance check for every posting in it. | `internal/domain/processing/processor_transaction.go:387`, `internal/domain/processing/processor_revert_transaction.go:134` |
| A revert creates the mirror-image postings (destination becomes source). A transaction can be reverted once. Reverting twice returns `ALREADY_REVERTED`. | `internal/domain/processing/processor_revert_transaction.go:14-42`, `:106-115` |
| Batch idempotency: a key replays the frozen outcome if the body hash matches, returns a conflict if it does not, and expires after the TTL frozen into that outcome. | `internal/infra/state/machine.go:1540-1560`, `internal/infra/state/idempotency_store.go:58-101` |
| Maintenance mode: the FSM rejects orders that are not authorized for maintenance. | `internal/infra/state/machine.go:1473-1481` |
| Scopes: `ledger:read/write/admin` expand to granular scopes (ledgers, transactions, accounts, metadata, audit, ops, queries, cluster). Superuser tokens get every scope. | `internal/adapter/auth/scopes.go:64-91`, `internal/adapter/auth/grpc_auth.go:93-101` |
| Each request type maps to one scope. Unknown variants fail closed to `ops:write`. | `internal/adapter/auth/request_scope.go:11-27`, `:109-110`, `:144-146` |

## 3. Main flows

1. **Auth.** The request arrives. The interceptor or middleware validates the bearer token (decrypt, signature, issuer for non-EdDSA, expiry), expands its scopes, and stores them in the context (`internal/adapter/grpc/auth_interceptor.go:69-107`, `internal/adapter/auth/http_middleware.go:31-98`). Each handler then calls `AuthorizeGRPC` or `RequireScope`.
2. **Write (create transaction, revert, metadata, etc.).** For Apply, the interceptor peeks the batch and checks the scope of each distinct request (`auth_interceptor.go:287-309`). Admission checks signatures, idempotency, and preloads the volumes it needs. It then proposes to Raft.
3. **FSM apply.** The FSM checks the idempotency key first (replay or conflict). Then it runs the processor: balance check, volume update, log write. Any error discards the WriteSet.
4. **Revert.** The FSM checks that the transaction exists and has not been reverted, rechecks the observed volumes against admission's coverage, then applies the reversed postings.

## 4. Ranked risks

Ranked by likely impact times how directly the code shows the problem. Each one cites code.

### R1. Signed Apply requests skip scope checks when the batch cannot be peeked (High, to verify)

When `PeekBatch` fails and the request is signed, the interceptor returns with no scope check at all: `return ctx, nil`. The later path checks the signature, not the caller's scopes. A holder of any registered signing key could therefore submit a signed batch that the peek cannot decode and reach handlers that would normally need `transactions:write` or `ops:write`. **Unverified:** I did not confirm that the admission path enforces per-request scopes for signed batches.

Evidence: `internal/adapter/grpc/auth_interceptor.go:292-298`, compare `:303-307` where scopes are checked for decoded batches. Signature check: `internal/application/admission/admission.go:1116`, `:1127-1162`.

### R2. `force` bypasses balance checks, with no scope of its own (High)

`force` is a plain boolean in the HTTP body (`internal/adapter/http/handlers_revert_transaction.go:17`, `:62`). It reaches the order unchanged at `internal/application/admission/admission.go:2101`, `:2613`, `:2679`. Any token with `transactions:write` can set it. The effect on the processor:
- Postings skip the balance check (`internal/domain/processing/processor_transaction.go:387`, `processor_revert_transaction.go:134`).
- Under `force`, Numscript `balance()` returns `MaxForceBalance` without reading state (`internal/domain/processing/numscript/store.go:170-180`), so a forced script can move any amount out of any account.

Result: accounts go negative, and the books no longer match real funds. The scope mapping only checks the request type (`internal/adapter/auth/request_scope.go:124-127`), not `force`.

### R3. Scopes are global, not per ledger (High)

`AuthorizeGRPC` takes a list of scopes and no ledger name (`internal/adapter/auth/grpc_auth.go:124-150`). For the index RPCs, the ledger name only decides between `ledger:read` and `ops:read`. It does not limit the scope to that ledger (`internal/adapter/grpc/auth_interceptor.go:348-354`). The default mapping has no per-ledger scope (`internal/adapter/auth/scopes.go:64-91`). A token with `ledger:read` or `ledger:write` can read or write every ledger on the cluster. Anyone expecting per-tenant isolation from scopes will not get it.

### R4. Superuser claim grants all scopes, and the key check only runs on one path (High)

`isSuperuserMode` reads a plain `superuser: true` claim (`internal/adapter/auth/grpc_auth.go:154-163`). If it is set, the token gets every scope (`grpc_auth.go:93-101`, `internal/adapter/auth/http_middleware.go:82-90`). The only check that the signing key is allowed to issue superuser tokens (`enforceSuperuserClaim`) runs inside the EdDSA branch and only when `Ed25519AllowedScopes != nil` (`grpc_auth.go:240-251`, `internal/adapter/auth/ed25519_keys.go:158-161`). A superuser claim on an OIDC token from a trusted issuer is never checked against the key list. Whoever controls an issuer, or any path where `Ed25519AllowedScopes` is nil, gets full access.

### R5. No audience check in token validation (Medium)

`validateToken` checks the issuer (non-EdDSA only), the signature, and expiry (`internal/adapter/auth/grpc_auth.go:211-262`). It never checks `aud`. A token issued by a trusted issuer for another service is accepted here. **Unverified:** the go-libs `oidc` package may check audience inside `CheckSignature` or `CheckExpiration`; I did not read it.

### R6. Idempotency outcomes expire, so a retry after the TTL runs again (Medium, double payment)

A same-key request is treated as a replay only while `!IsExpired(stored, effectiveDate)` (`internal/infra/state/machine.go:1543-1544`). After the TTL, the key is free and the request executes again, so a client retrying after the window can pay twice. The TTL is frozen per outcome (`internal/infra/state/idempotency_store.go:90-101`). With TTL 0, outcomes never expire (`idempotency_store.go:58-72`), which means unbounded storage growth. Clients need to know the TTL, and the TTL needs to be long enough for their retry policy.

### R7. Signed batch replay protection is unverified (Medium)

`signing.Verify` checks an Ed25519 signature over the payload bytes and nothing else: no timestamp, nonce, or sequence (`internal/domain/crypto/signing/signing.go:39-53`). A captured signed batch can be replayed unless the payload itself carries something that makes the replay fail, such as a unique idempotency key. Replay is blocked if the key is present and the body matches (`machine.go:1540-1546`). **Unverified:** whether the signed payload always includes an idempotency key, and whether the signing layer adds a nonce elsewhere.

### R8. Mirrored postings skip the balance check (Low to Medium, data integrity)

Mirror and mirror-revert processing calls `applyPosting` with `skipBalanceCheck = true` (`internal/domain/processing/processor_mirror.go:269`, `:465`). That is probably intended, because it replays external state. But it means a mirror can drive internal balances negative without any alert. Worth a check that the mirror source is trusted.

### R9. Truncated 128-bit idempotency hash (Low)

The idempotency map and key use blake3 truncated to 128 bits (`internal/infra/state/idempotency_store.go:20-23`). A collision between two different keys would give the second caller the first caller's outcome. The body-hash comparison in `machine.go:1545` catches most of this, since a different body gets a conflict. The residual risk is a collision between two keys with identical bodies, which is negligible.

## 5. Mitigations seen in the code

- Overflow-checked uint256 arithmetic on every volume change, with atomic discard (`processor_posting.go:127-164`).
- Balance check is done on the FSM apply path, which is serialized through Raft, so it cannot race (`processor_posting.go:119-141`).
- Double revert is rejected via the reverted bitset (`processor_revert_transaction.go:30-42`).
- Maintenance mode is enforced in the FSM as well as at admission (`machine.go:1473-1481`, `admission.go:663`).
- Per-request scope checks inside batches (`auth_interceptor.go:303-307`), and unknown request types fail closed (`request_scope.go:109-110`).
- Ed25519 keys can be limited to specific scopes (`ed25519_keys.go:107-136`).
- Sensitive mirror-source fields are redacted in HTTP responses (`internal/adapter/http/atomic_apply_response.go:48`).

## 6. Suggested next steps

1. Confirm R1 by reading the admission signed-batch path. If scopes are not enforced there, fix the `return ctx, nil` at `auth_interceptor.go:292-296` first.
2. Put `force` behind its own scope (for example `ops:write`), and reject it on non-admin tokens.
3. Decide whether per-ledger isolation is a requirement. If yes, scopes need a ledger dimension.
4. Make the superuser key check run for every path, not only EdDSA with a configured allowlist.
5. Add an audience check (`aud`) against a configured value.
6. Document the idempotency TTL for clients and set a non-zero default.
7. Write tests for R1, R2 and R4 that fail before the fix.
