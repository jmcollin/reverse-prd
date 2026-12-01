# Reverse PRD: Ledger v3 (Go, Raft-replicated financial ledger)

Scope of this read: `internal/adapter/auth`, `internal/adapter/http` (routing),
`internal/application/admission` (selected), `internal/domain/processing`
(posting, revert), `internal/infra/state` (FSM apply, idempotency, write set),
`internal/bootstrap` (auth wiring), plus the root `README.md`. Not read: tests,
`openapi.yml`, the app's own `docs/` folder, `.env`/keys. Some points below are
marked **unverified** where the answer lives outside the files read.

## 1. Purpose

A programmable double-entry ledger. Clients create accounts implicitly by
posting money between addresses, in named ledgers, per asset and per color.
All writes go through one Raft group so every node applies the same state
machine. Clients reach it over HTTP (`/v3/...`, `/_/apply`, `/{ledger}/bulk`)
and gRPC. Access is controlled by bearer tokens (OIDC or static Ed25519 keys)
mapped to granular scopes.

## 2. Business rules

Posting and balances
- A balance is kept per (ledger, account, asset, color) as two monotonic
  counters, Input and Output. Balance = Input - Output (`internal/domain/processing/processor_posting.go:119-141`).
- A posting debits source Output and credits destination Input by the same
  amount, under the same color (`processor_posting.go:153-199`).
- Source must cover the amount, unless the posting sets `force` or the source
  is literally `world` (`processor_posting.go:120`). `world` is the unbounded
  issuer account.
- Account types can restrict postings. Enforcement mode is per type or the
  ledger default (`processor_revert_transaction.go:117-122`, `processor_account_type.go`).

Revert
- A transaction can be reverted once. The revert creates a compensating
  transaction with source and destination swapped, same color
  (`processor_revert_transaction.go:30-42, 106-115`). The original is marked
  reverted and linked to the compensating transaction (`:141, :170-171`).
- `at_effective_date` gives the compensating transaction the original's
  timestamp (`:155-166`).
- Revert with `force` skips the balance check on the compensating postings
  (`:132-138`).

Idempotency
- A request may carry an idempotency key. The FSM hashes the whole atomic
  batch (business intent only, excluding admission-derived technical fields)
  and stores the outcome under the key (`internal/domain/processing/processor.go:433-448, 468-519`).
- Same key and same hash: the stored outcome is returned, no new log.
  Same key and different hash: `IDEMPOTENCY_KEY_CONFLICT`
  (`internal/infra/state/machine.go:1540-1566`).
- Each outcome freezes `expires_at = created_at + policy TTL` at write time.
  TTL 0 means never expire (`internal/infra/state/idempotency_store.go:86-101`).
  An expired key is treated as new and re-executed (`machine.go:1543-1544`).
- Expired entries are evicted through Raft by a leader-side scheduler using a
  wall-clock cutoff (`internal/infra/state/idempotency_eviction_scheduler.go:96-122`).

Authorization
- Requests without a bearer token run with the "anonymous" scope set. Invalid
  tokens get 401 (`internal/adapter/auth/grpc_auth.go:62-86`,
  `internal/adapter/auth/http_middleware.go:50-74`).
- Every request type maps to one granular scope: transactions, metadata,
  ledgers, queries, ops, cluster (`internal/adapter/auth/request_scope.go:30-111`).
  Unknown variants fail closed to `ledger:WriteOps` (`request_scope.go:11-18`).
- Superuser tokens get every scope (`grpc_auth.go:93-101`).
- Signatures on writes are optional by default. A cluster flag makes them
  mandatory (`internal/application/admission/admission.go:1126-1156`,
  `internal/application/check/signing.go:67-68`).

## 3. Main flows

1. Write: HTTP or gRPC request -> auth middleware (token -> scope set) ->
   per-route or per-request scope check -> admission (`admission.go`):
   verifies batch and signatures, declares volume coverage, resolves revert
   targets, resolves Numscript -> Raft propose -> FSM apply
   (`machine.go`): maintenance gate, idempotency gate, processor per order
   (`processor.go`), posting/revert logic, write set -> double-entry check
   (`write_set.go:427`) -> Pebble batch -> audit, logs, events.
2. Read: auth -> scope group (`handler.go:129-148`) -> query layer.
3. Idempotency eviction: leader scans the time index, proposes an eviction
   with the hashes; apply deletes them (`idempotency_store.go:166-302`).
4. Boot: idempotency map rebuilt from Pebble with no TTL filter
   (`idempotency_store.go:113-118`); cluster state rebuilt from snapshot/WAL.

## 4. Ranked risks

Ranked by money or data impact times likelihood. Severity is my judgement.

1. **Superuser claim on OIDC tokens grants every scope, with no per-issuer gate.** High.
   Superuser is taken from any validated token's `superuser: true` claim
   (`internal/adapter/auth/grpc_auth.go:93-101`,
   `internal/adapter/auth/http_middleware.go:82-89`). The per-key check
   (`enforceSuperuserClaim`) runs only in the EdDSA branch
   (`grpc_auth.go:236-252`, `internal/adapter/auth/ed25519_keys.go:158-164`).
   Any OIDC issuer in `TrustedIssuers` that can set that claim (for example a
   shared or multi-tenant IdP) can reach admin, cluster and signing-key
   operations. Scopes covering these are `ledger:admin` and `ClusterWrite`
   (`request_scope.go:99-108`).

2. **Auth switched off, or anonymous scopes widened, opens every endpoint.** High, configuration-dependent.
   When `Enabled` is false, the gRPC authorizer passes all calls
   (`grpc_auth.go:56-59, 128-133`), and the HTTP middleware and `RequireScope`
   pass all requests (`http_middleware.go:34-37, 114-117`). The anonymous set
   comes from `--auth-anonymous-scopes`, which accepts wildcards `*:read` and
   `*:write` (`internal/bootstrap/module.go:2215-2240`). A `*:write` value
   lets unauthenticated callers post transactions. The default values of
   these flags are set in the command layer, which I did not read
   (**unverified**).

3. **Idempotency expiry allows re-execution, so a late retry can pay twice.** High impact, likelihood depends on TTL.
   After `expires_at`, the FSM treats the key as absent and executes the
   batch again (`internal/infra/state/machine.go:1540-1544`,
   `idempotency_store.go:70-72`). Clients that retry after the TTL get a new
   transfer with no conflict signal. The TTL default and whether clients are
   told about the window are **unverified**. Set TTL to 0 for money flows or
   document the window.

4. **Idempotency expiry is judged by two clocks.** Medium.
   Eviction cuts at the leader's wall clock (`idempotency_eviction_scheduler.go:96`).
   Expiry for a request is judged against the FSM effective date
   (`machine.go:1502, 1544`). If the two diverge, an outcome can be evicted
   while the FSM still considers it live. The key is then executed again, as
   in risk 3. The eviction path also uses `>=` at the boundary
   (`idempotency_store.go:276`) while `IsExpired` uses `>` (`:70-72`). Both
   are small, but they should agree.

5. **Ed25519 key scope enforcement trusts the unverified `kid` header.** Medium to high, **unverified**.
   `staticKeyID` is read from the token header (`grpc_auth.go:237, 265-272`)
   and then used to pick the allowed scopes and superuser flag
   (`grpc_auth.go:240-251`). The signature check uses a composite key set
   (`internal/bootstrap/module.go:2150`). If the static key set picks a key by
   trying all keys, rather than by `kid`, a token signed by a scoped key but
   labelled with a superuser `kid` would pass. The go-libs `StaticKeySet`
   behaviour is outside this repo and I did not verify it.

6. **Reverts can drive balances negative, and a revert can itself be reverted.** Medium.
   `force` skips the balance check on the compensating postings
   (`processor_revert_transaction.go:132-138`). The revert handler and the
   admission resolver never check that the target is not itself a
   compensating transaction (`processor_revert_transaction.go:14-42`,
   `internal/application/admission/admission.go:2768-2775`). Reverting a
   revert re-applies the original postings. Anyone with `ledger:TransactionsWrite`
   can do this (`request_scope.go:126-127`). Revert-of-revert is intended in
   some flows and not in others; the code does not say which.

7. **The double-entry guard is one-sided.** Medium, defence-in-depth gap.
   `checkDoubleEntryInvariant` errors only when total Input delta exceeds total
   Output delta (`internal/infra/state/write_set.go:1575-1580`). A batch that
   debits without a matching credit passes. The sentinel-only check at
   `write_set.go:440-447` uses the same function. Corruption of the
   "money created" kind is caught, the "money vanished" kind is not.

8. **The `world` account is exempt by name.** Medium-low, **unverified** whether the name is reserved.
   The balance check skips any source named `world` (`processor_posting.go:120`).
   Account-type logic and the replay engine also special-case that string
   (`processor_account_type.go:140, 167`, `internal/domain/replay/replay.go:428`).
   If user accounts can be created with that name, they can overdraw.

9. **Write signatures are off by default.** Medium.
   Without the cluster flag, the only authentication for a write is a bearer
   token (`internal/application/admission/admission.go:1156`,
   `internal/application/check/signing.go:67-68`). A stolen token can post
   without a signed request.

10. **The maintenance-mode gate is an assertion, not a check.** Low to medium.
    The re-check of maintenance mode only calls `assert.Unreachable`
    (`internal/infra/state/machine.go:1521-1527`). Outside Antithesis testing it
    does not stop a non-maintenance order applied during maintenance. The
    earlier gate is the only enforcement.

11. **Self-posting depends on a read after a write to the same key.** Low, **unverified**.
    `applyPosting` writes the source volume, then reads the destination volume,
    which may be the same key (`processor_posting.go:166-172`). Correctness
    depends on the scope returning the staged value. Source equal to
    destination should have a test (tests not read).

12. **Batch hash is all-or-nothing for retries.** Low, operational.
    The idempotency hash covers the whole atomic batch (`processor.go:433-438`).
    A client that re-sends one order from a batch gets `IDEMPOTENCY_KEY_CONFLICT`,
    not a replay. Clients need to retry the same batch exactly.

## 5. Strengths worth keeping

- Scope mapping is fail-closed and exhaustive (`request_scope.go:11-18, 109-111, 144-146`).
- Overflow checked on every volume add (`processor_posting.go:127-130, 155-164, 187-196`).
- Revert is guarded against repeats (`processor_revert_transaction.go:30-42`)
  and against stale admission views with a digest (`:251-285`).
- Same-key/different-body is rejected, not silently replayed (`machine.go:1545-1566`).
- Ed25519 key IDs must be unique (`ed25519_keys.go:66-68`).
- Eviction is deterministic: the cutoff and hashes are in the Raft proposal
  (`idempotency_store.go:166-213, 243-302`).

## 6. Open questions to close before relying on this

- Default idempotency TTL and default auth flags (command layer).
- Whether `world` can be created as a user account.
- go-libs `StaticKeySet` lookup by `kid` (risk 5).
- Whether any test covers self-posting, revert-of-revert and superuser-via-OIDC.
