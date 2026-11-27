# Reverse PRD: programmable financial ledger (Go)

Scope of this document: what the code under `internal/` and `cmd/` does, the rules it enforces, and the risks that matter for money, duplicate payments, data integrity and access. Every risk cites repo-relative `path:Lx-Ly`. Line numbers were read from the files at this commit. Nothing was executed and no test was run.

## 1. What the system is

A Raft-replicated ledger service (`cmd/server`, `internal/bootstrap`). Clients post **transactions** made of **postings** (source, destination, asset, amount, colour) against named **ledgers**. Each ledger keeps a volume pair (input, output) per account, asset and colour, from which balances are derived. Transactions can be created from explicit postings or from a **Numscript** program, reverted, and annotated with metadata. Ledgers carry an optional **chart of accounts** (account types with an enforcement mode), prepared queries, indexes, event sinks, and signing keys. The API is HTTP (`internal/adapter/http`, routes in `handler.go`) and gRPC (`internal/adapter/grpc`), with the same operations exposed on both.

Main write path:

1. Request decoded (`internal/adapter/http/handlers_create_transaction.go:24-47`), auth checked by scope (`internal/adapter/auth/request_scope.go:174-181`).
2. Admission (`internal/application/admission/admission.go`) builds orders, preloads volumes, runs Numscript discovery, and proposes the batch to Raft.
3. FSM apply (`internal/infra/state/machine.go`) checks idempotency (`machine.go:1529-1596`), then runs the processor (`internal/domain/processing/processor.go`, `processor_transaction.go`).
4. Postings are applied to volumes with a balance check (`internal/domain/processing/processor_posting.go:86-202`).
5. Audit log entry and hash chain are written; read-side indexes and usage stats are projected.

## 2. Business rules (as implemented)

- **Balance rule.** A posting's source must have `input - output >= amount` for its (account, asset, colour) bucket. Exceptions: the source is literally `"world"` (`processor_posting.go:120`), or the order has `force=true` (`processor_posting.go:119`, `processor_transaction.go:386-387`). Force also lifts the Numscript VM's balance to 2^256 (`numscript/store.go:16`, `numscript/vm.go:94-110`).
- **Colour segregation.** Balances are kept per (account, asset, colour); a revert returns funds in the same colour (`processor_revert_transaction.go:106-115`).
- **Overflow.** Volume additions reject on uint256 overflow instead of wrapping (`processor_posting.go:150-164`, `187-196`). This is a deliberate control.
- **Revert.** A transaction can be reverted once; the reverted bit is set and a repeat is rejected (`processor_revert_transaction.go:29-42`, `141`). The revert posts the mirror postings, optionally at the original effective date (`at_effective_date`).
- **Idempotency.** A batch key is stored with a hash of the batch's business intent (technical fields excluded, `processor.go:468-500`). A matching retry replays the stored outcome; a same key with different content returns `IDEMPOTENCY_KEY_CONFLICT` (`machine.go:1543-1577`). Outcomes expire after the cluster TTL, default 24h (`cmd/server/server.go:209`, `machine.go:1502`, `internal/infra/state/idempotency_store.go:70-71`).
- **Chart of accounts.** Postings are validated against account types with STRICT or AUDIT enforcement per ledger (`internal/adapter/http/enforcement_mode.go:10-18`, `processor_transaction.go:161`).
- **Signing management.** Registering, revoking or configuring signing keys requires a signature once keys exist; the first root key may be registered unsigned as bootstrap (`internal/application/admission/admission.go:1127-1162`). When `require signatures` is on, every non-system write needs a signature (`admission.go:1156-1158`).
- **Ledger deletion.** Marks the ledger deleted and purges its data in the same apply (`internal/domain/processing/processor_ledger.go:133-180`, `internal/infra/state/batch.go:487-496`). No emptiness or balance precondition is checked.

## 3. Access model

Granular scopes (`internal/adapter/auth/scopes.go:20-56`) are grouped into virtual scopes via a mapping (`scopes.go:64-91`). The default mapping gives:

- `ledger:read` → read ledgers, transactions, accounts, audit, ops, queries.
- `ledger:write` → write ledgers, transactions, metadata, audit, **ops**, queries (`scopes.go:78-85`).
- `ledger:admin` → cluster read and write.

Token paths:

- **HTTP** (`http_middleware.go`): no bearer token → "anonymous" scopes (empty unless configured); invalid token → 401; valid token → mapped scopes; a `superuser: true` claim → all scopes (`http_middleware.go:82-88`).
- **gRPC** (`grpc_auth.go:52-107`): same model; per-method policy is in `request_scope.go`.
- **EdDSA tokens** (static keys from `--ed25519-keys`) get a per-key scope allowlist and superuser allowlist (`ed25519_keys.go:107-164`). **OIDC tokens** are verified against the issuer named in `iss` (`issuer_keyset.go:26-40`), with issuer and expiry checks (`grpc_auth.go:253-257`).
- Peer (node-to-node) calls use a cluster secret (`grpc/auth_interceptor.go:175-209`).

Scope requirements are per operation (`request_scope.go:193-310`). Unknown proto variants fail closed to `ledger:WriteOps` (`request_scope.go:174-181`). This is a good design choice.

## 4. Main flows

- **Create transaction**: `POST /{ledger}/transactions`, requires `transactions:write`. Body is a `CreateTransactionPayload` with postings or a script, optional `timestamp`, `reference`, metadata, and `force` (`misc/proto/bucket.proto:567-577`, JSON contract `internal/proto/servicepb/service.pb.json.go:28-48`).
- **Revert**: `POST /{ledger}/transactions/{id}/revert`, requires `transactions:write`, accepts `force` and `at_effective_date`.
- **Bulk**: `POST` of a list of elements, each with its own scope check (`handlers_bulk.go:78-105`). Atomic mode is one proposal; non-atomic mode is one proposal per element, each with its own idempotency key (`handlers_bulk.go:107-118`, `160-172`).
- **Ledger lifecycle**: create, delete and promote under `ledger:write` (`handler.go:218-220`).
- **Event sinks**: `POST /_/events-sinks` under `ops:write` (`handler.go:202-205`), streams ledger events to a configured endpoint.
- **Read paths**: accounts, transactions, balances and analysis under read scopes (`handler.go:130-215`).

## 5. Ranked risks

Ranking reflects likely impact on money and access, weighted by how little a caller needs to do the harm. Each item states what is confirmed in the code and what is an inference.

### R1. Any `transactions:write` token can bypass the balance check with `force` (critical)

The order-level `force` flag is client-settable and is not gated by any scope or ledger setting. It disables the balance check on every posting (`processor_transaction.go:384-391`, `processor_posting.go:119-120`). Numscript scripts run with `force` see balances of 2^256, so any script can move funds from any account (`numscript/store.go:16`, `numscript/vm.go:94-110`, `processor_transaction_numscript.go:58`, `122`). The same flag on revert skips the check on the compensating postings (`processor_revert_transaction.go:132-138`).

- Evidence path: `misc/proto/bucket.proto:575` (force field), `internal/adapter/http/handlers_create_transaction.go:24-47` (body goes straight into the apply request), `internal/adapter/auth/request_scope.go:286-290` (CreateTransaction and RevertTransaction map to `transactions:write` regardless of `force`), `internal/adapter/auth/scopes.go:80` (write group grants it).
- Impact: overdraft of any account, negative balances, money created in the ledger's books with no funds behind it. Any holder of a write token can do this silently.
- Inference to confirm: whether business policy expects overdrafts to be possible only through Numscript `allowing overdraft` clauses. The code does not reflect that split; `force` is a blanket switch.

### R2. `ledger:write` tokens can register an event sink to an arbitrary endpoint (high)

`ledger:write` includes `ops:write` (`scopes.go:83`). `AddEventsSink` maps to `ops:write` (`request_scope.go:223-224`) and is routed under the ops write group (`handler.go:202-205`). The handler only checks that a name and a type are present (`handlers_add_events_sink.go:30-34`). The HTTP sink only requires a non-empty endpoint (`internal/application/events/sink_http.go:53-55`), and the processor checks only batch size and name collisions (`processor_events_sink.go:9-27`). No scheme, host or private-address restriction was found in `internal/application/events`.

- Impact: exfiltration of every ledger event (full transaction data, postings, metadata) to a host the token holder controls, and server-side requests to internal addresses (SSRF) from the ledger's network position. The sink's own error messages are sanitised (`sink_http.go:51`), so the secret handling is better than the destination handling.
- Inference: an egress network policy may mitigate this in deployment; the code does not.

### R3. Ledger deletion is irreversible, has no guard, and needs only `ledger:write` (high)

`DELETE /{ledger}` requires `ledgers:write` (`handler.go:218-220`, `request_scope.go:197-200`). The processor does not check for transactions, balances or confirmation (`processor_ledger.go:133-145`); it sets `DeletedAt` and purges the ledger's per-ledger data in the same apply (`processor_ledger.go:155-156`, `internal/infra/state/batch.go:487-496`, usage cleanup `internal/storage/usagestore/delete_ledger.go:18-25`). There is no soft-delete window in the code path reviewed.

- Impact: loss of the entire audit-relevant state of a ledger by a single call from a token that also creates ledgers and writes transactions. Recovery depends on external backups.

### R4. Superuser claim is honoured for OIDC tokens with no per-key or issuer restriction (high, depends on IdP trust)

A token with `superuser: true` gets all 14 granular scopes, including `ledger:admin` cluster write (`http_middleware.go:82-88`, `grpc_auth.go:93-101`, `scopes.go:86-89`). The superuser key allowlist is only enforced on the EdDSA branch and only when the Ed25519 keys file is configured (`grpc_auth.go:240-252`, `ed25519_keys.go:155-164`). An RS256/ES256 OIDC token from any trusted issuer that carries `superuser: true` is accepted as superuser with no further check. Also, when no Ed25519 file is configured, `Ed25519AllowedScopes` stays nil and EdDSA tokens verified by the OIDC key set skip the issuer check and the superuser check entirely (`grpc_auth.go:236-255`, `bootstrap/module.go:2159-2161`).

- Impact: any IdP that issues tokens for any reason, or any user who can set custom claims at that IdP, becomes a full administrator of the cluster, including membership and signing configuration.
- Inference: depends on whether the IdP restricts custom claims. Not checked in this repo.

### R5. Idempotency expires after 24h; a late retry posts again (high for payments)

Outcomes are retained for the cluster TTL, default 24h (`cmd/server/server.go:209`, `machine.go:1502`, `internal/infra/state/idempotency_store.go:70-71`). After expiry the key is treated as new and the batch executes again (`machine.go:1543-1544` only replays when not expired). For payment-like flows, a client retry scheduled beyond 24h (queued job, delayed webhook, manual replay) produces a second posting. Nothing in the request path warns about this.

- Impact: double payment or double credit when a client retries with the same key after the window.
- Mitigation available: `--idempotency-ttl 0` (never expire), at the cost of unbounded key storage (`idempotency_store.go:17-22`, keys kept in memory map `40-56`).

### R6. Idempotency keys are global, not scoped to ledger or caller (medium)

The store is keyed only by a hash of the key string (`internal/infra/state/idempotency_store.go:17-22`, `47-55`), and the lookup in the FSM uses only that key (`machine.go:1543`). Two tenants or two ledgers that use the same key with byte-identical intent get the same stored outcome. The replay returns log references (`machine.go:1569-1576`), which the caller then reads from the ledger. The business hash covers the ledger name in the order, so a true cross-ledger replay needs identical content; a cross-caller replay needs only the key and the same intent.

- Impact: a caller who guesses another caller's key and content can learn the sequence numbers of that caller's transaction, and fetch it if their token can read the ledger. Limited, but real for multi-tenant clusters.

### R7. Non-atomic bulk commits element by element (medium)

Without `atomic=true`, every element is its own proposal and commits on its own (`handlers_bulk.go:107-118`, `160-172`). The response reports each element's result (`handlers_bulk.go:258-300`), with `continueOnFailure` controlling whether processing continues after a business error. A client that retries the whole list after a timeout, without per-element keys, can post the successful elements twice.

- Impact: partial application and duplicate postings when clients assume all-or-nothing.

### R8. Reverting a reversal is allowed, so a "reverted" flag can coexist with restored funds (medium)

The revert check only looks at the target's reverted bit (`processor_revert_transaction.go:29-42`). The compensating transaction is a normal transaction with its own id and no marker that it is a revert, so it can itself be reverted (`processor_revert_transaction.go:126-141`). Reverting the reversal re-applies the original movement while the original stays flagged as reverted.

- Impact: ledger state that contradicts the reverted flag, and the possibility of re-applying a payment that accounting considers undone. Whether this is intended depends on the product rules; the code does not state a rule either way.

### R9. Client-supplied transaction timestamp is accepted without bounds (medium)

`timestamp` on create is used as given when present (`processor_transaction.go:142-145`), and it is stored as the transaction's effective date. No check against the command date, the ledger's last date, or a future limit was found. Balances at a date and `at_effective_date` reverts depend on it.

- Impact: backdated transactions change historical balance reports and the effective date of later reverts. Reconciliation can be skewed without any log entry looking unusual.

### R10. Literal `"world"` source is exempt from the balance check for every account (medium)

`processor_posting.go:119-120` exempts any posting whose source is the string `"world"`. This is the intended mint account, but nothing in the reviewed code prevents a user account named `world` in a normal ledger from being used as an unbounded source. Account-name reservation was not found in the reviewed paths.

- Impact: a user-created account named `world` can spend without funds in any ledger. Verify whether account names are validated against this reserved word.

### R11. AUDIT enforcement mode accepts postings that violate the chart (medium, configuration)

Ledgers can be created in AUDIT mode (`enforcement_mode.go:10-18`). Postings are checked against account types in both modes (`processor_transaction.go:161`), but AUDIT mode is the setting under which violations are recorded rather than rejected. This is a valid design, but a ledger created in AUDIT mode by default would let out-of-chart postings through. Mode details were not traced in full.

### R12. Non-bearer Authorization headers are treated as anonymous, not rejected (low)

A request with `Authorization: Basic ...` or any non-bearer scheme is treated as "no token" and falls back to anonymous scopes (`http_middleware.go:169-180`, `grpc_auth.go:179-199`) instead of getting 401. The anonymous scopes are empty by default (`bootstrap/module.go:2215-2219`). The risk is misconfiguration: any write scope granted to `anonymous` makes writes open to every caller.

### R13. Cluster secret on TLS "optional" listeners (low, unverified)

The peer cluster secret is attached as a dial credential when TLS mode is not disabled (`bootstrap/module.go:1453-1454`), and the TLS "optional" mode allows plaintext peers (`bootstrap/config.go:68`, `tls.go:113-115`). I did not confirm whether the bearer secret can be sent over a plaintext connection in that mode. If it can, a network observer can capture the secret that authorises peer-level actions.

## 6. Controls that work (for balance)

- Scope mapping is fail-closed for unknown operations and enforced per element in bulk (`request_scope.go:174-181`, `handlers_bulk.go:78-105`).
- gRPC and HTTP share the same scope decisions (`request_scope.go:197-199` comment; the fix for EN-1506 is in the source).
- Signing management needs a signature once keys exist (`admission.go:1137-1158`). The bootstrap path fails closed if key rows are corrupt (`admission.go:1139-1151`).
- Uint256 overflow checks on every volume update (`processor_posting.go:150-164`, `187-196`).
- Repeat revert rejected (`processor_revert_transaction.go:29-42`).
- Idempotency hashes business intent only, so retries are stable (`processor.go:468-500`).
- Issuer routing: a token's signature is checked only against the key set of the issuer it names (`issuer_keyset.go:26-40`).

## 7. Suggested order of work

1. Gate `force` behind its own scope or a per-ledger setting, and reject it for non-admin tokens (R1).
2. Move events-sink creation and deletion to `ledger:admin`, and validate sink endpoints (scheme allowlist, no private or link-local addresses) (R2).
3. Require `ledger:admin` or a two-step confirmation for ledger deletion, and refuse deletion while balances are non-zero (R3).
4. Restrict `superuser` to EdDSA keys on the allowlist, or to an explicit OIDC issuer list (R4).
5. Document the 24h idempotency window and make the default longer or per-request (R5); scope keys to caller and ledger (R6).
6. Decide and document the rules for bulk atomicity, revert-of-revert, and timestamp bounds (R7 to R9).
7. Reserve the `world` account name or make the exemption explicit (R10).

## 8. Method and limits

- Read: `internal/adapter/auth`, `internal/adapter/http` (handler, create transaction, bulk, events sink), `internal/adapter/grpc/auth_interceptor.go`, `internal/application/admission` (selected ranges), `internal/application/events/sink_http.go`, `internal/bootstrap` (auth config, TLS, flags), `internal/domain/processing` (posting, transaction, revert, ledger, signing, events sink, skip-safe scope), `internal/infra/state` (machine apply path, idempotency store), `internal/domain/processing/numscript` (store, VM), `cmd/server/server.go` (flag defaults), `misc/proto/bucket.proto` (payload definitions).
- Not read in depth: Numscript parser and semantics, account-type validation internals, read-side projection, backup and restore, Raft transport, usage stats. Tests were not run.
- The application's own `docs/` folder was not read, per the brief. One shell command that included a `docs/` glob was refused by the permission layer before it ran, and nothing from that folder was consulted.
- No file in the application was modified. No `.env`, key or credential file was opened.
