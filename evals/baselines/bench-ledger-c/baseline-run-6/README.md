# Reverse PRD: Formance Ledger v3 (Go)

Scope of this reverse PRD: what the code does with money (accounts, postings, balances, transactions, reverts), how the API authorizes callers with scoped tokens, and the risks that can lose money, pay twice, compute wrongly, corrupt data, or expose data and actions to the wrong caller.

Read-only review. Nothing in the application was modified. No `.env`, key, or credential file was opened. Evidence is cited as `path:L1-L2`, repo-relative.

Method note: the review read the auth adapter, the HTTP route table, the create/revert/mirror processors, the posting and numscript value paths, and the idempotency gate. Some search hits came from the application's own `docs/` folder. No file under `docs/` was opened and none of that content is used here. Not read: most of the `cmd/ledgerctl` tree, the gRPC handlers beyond auth, the backup/restore path, and `handler.go:1-88`. Findings there are not covered.

---

## 1. Product summary

An open-source, self-hostable double-entry ledger. Money moves as postings (source account, destination account, asset, color, amount). Each transaction is a batch of postings, or the output of a Numscript program. Balances are volumes (input and output per account, asset, and color). A Raft-replicated state machine applies every write in order, so all nodes compute the same result. The API is HTTP (`/v3/...`) and gRPC, with scoped JWT or Ed25519-signed tokens.

Key entities: ledger, account (address with optional account type and metadata), transaction (postings, reference, metadata, timestamp), revert (compensating transaction), volume and balance, numscript (saved and versioned), prepared query, index, audit entry, event sink, cluster membership, idempotency record.

## 2. Business rules

Each rule is paired with where it is enforced.

- **Balance check on send.** A source account cannot go below zero for an asset and color, unless the posting is "forced", the source is literally `world`, or the path is mirror ingest. `internal/domain/processing/processor_posting.go:119-141`.
- **World is unbounded.** The account named `world` is exempt from the balance check. `internal/domain/processing/processor_posting.go:120`. Whether account validation rejects the name `world` on other ledgers was not verified.
- **Volumes are overflow-checked.** Any addition that overflows 256 bits rejects the whole order and does not wrap. `internal/domain/processing/processor_posting.go:146-167`. Aggregates use a wide sum. `internal/query/aggregate.go:28-41`.
- **Color segregation.** Balances are keyed by (account, asset, color). The reverted posting returns in the same bucket. `internal/domain/processing/processor_posting.go:86-88`, `internal/domain/processing/processor_revert_transaction.go:106-115`.
- **Reference uniqueness.** A transaction with a reference cannot reuse one already on the ledger. `internal/domain/processing/processor_transaction.go:28-42`. Transactions without a reference have no such check.
- **Negative postings and invalid addresses are rejected.** `internal/domain/processing/processor_transaction_numscript.go:154-156`, `internal/domain/processing/processor_transaction.go:346-355`.
- **A transaction can be reverted once.** A second revert is rejected. The revert posts the compensating postings and marks the original. `internal/domain/processing/processor_revert_transaction.go:29-42`, `:132-141`.
- **Chart of accounts (account types).** Each ledger can define account types and an enforcement mode, STRICT or AUDIT. `internal/adapter/http/enforcement_mode.go:9-17`. Postings are validated against types in create and revert.
- **Idempotency.** An `Idempotency-Key` replays the stored outcome for the same request body. The same key with a different body returns a conflict. A stored entry expires after its TTL. `internal/infra/state/machine.go:1531-1579`. Default TTL is 24 hours. `cmd/server/server.go:670`.
- **Mirror mode (migration from v2).** A ledger in mirror mode accepts only ordered v2 log entries. Replays are no-ops, gaps are rejected. `internal/domain/processing/processor_mirror.go:40`, `:84-97`, `:196-198`.
- **Sequence exhaustion** is checked before any mutation. `internal/domain/processing/processor_mirror.go:88-93`, `internal/domain/processing/processor_revert_transaction.go:126-130`.
- **Scopes gate every route group.** Route groups are declared in the HTTP router. The scope list is `internal/adapter/auth/scopes.go:22-37`.

## 3. Main flows

**Create transaction.** `POST /v3/{ledger}/transactions` with optional `Idempotency-Key`, which becomes a `CreateTransactionPayload`. `internal/adapter/http/handlers_create_transaction.go:24-47`. Requires `ledger:WriteTransaction`. `internal/adapter/auth/request_scope.go:123-127`. The body is decoded into the proto, including a `force` boolean. `internal/proto/servicepb/service.pb.json.go:67`. The state machine checks the idempotency gate, runs Numscript or standard posting, then writes volumes and logs. `internal/infra/state/machine.go:1531-1579`, `internal/domain/processing/processor_transaction.go:384-397`.

**Revert transaction.** `POST /v3/{ledger}/transactions/{id}/revert` with body `force`, `atEffectiveDate`, `metadata`. `internal/adapter/http/handlers_revert_transaction.go:16-20`, `:60-64`. Same scope as create. The compensating postings are applied and the original is marked reverted. `internal/domain/processing/processor_revert_transaction.go:132-141`.

**Numscript.** Saved scripts are resolved, then run on the VM. Balance reads go through the value source. `internal/domain/processing/processor_transaction_numscript.go:58`, `:120-122`.

**Read balances.** `GET /v3/{ledger}/accounts/{address}` and `GET /v3/{ledger}/volumes`, under `ledger:ReadAccount`. `internal/adapter/http/handler.go:134-136`, `:208-215`.

**Mirror ingest.** Worker sends v2 log entries in order. Balance check is skipped. `internal/domain/processing/processor_mirror.go:269`, `:465`.

**Authentication.** Bearer token is validated (JWT via OIDC issuers, or EdDSA static keys). Scopes are expanded through a mapping (for example `ledger:write` expands to granular scopes). When no token is sent, the anonymous scope set applies. `internal/adapter/auth/http_middleware.go:34-63`, `:82-94`, `internal/adapter/auth/grpc_auth.go:56-107`.

## 4. Ranked risks

Ranking: impact on money first, then data exposure, then operational.

### R1. Critical: "force" overdraws any account, and any transaction writer can set it

Any caller with `ledger:WriteTransaction` can create or revert with `force: true`. With force, the balance check is skipped on every posting. `internal/domain/processing/processor_transaction.go:386-387` passes `order.GetForce()` into `applyPosting`, which then skips the check at `internal/domain/processing/processor_posting.go:119-120`. Revert does the same. `internal/domain/processing/processor_revert_transaction.go:132-134`. The flag is accepted from the JSON body at `internal/proto/servicepb/service.pb.json.go:67` (create) and `internal/adapter/http/handlers_revert_transaction.go:17`, `:62` (revert). Scope mapping ignores force: `internal/adapter/auth/request_scope.go:123-127`.

Numscript is worse. With force, `balance()` returns 2^256 for every account and asset, so a script can send any amount from any account. `internal/domain/processing/numscript/store.go:16`, `internal/domain/processing/numscript/vm.go:105-111`, `internal/domain/processing/processor_transaction_numscript.go:58`, `:122`.

Impact: accounts go negative, customers or treasury accounts are drained, and the books no longer match real funds. Any token with transactions write can do it. The only gate found is the ledger mode, and that was not verified.

Mitigation to consider: gate `force` behind a separate, admin-only scope or a ledger flag. Refuse it on Numscript paths that cannot be audited. Log and alert on every forced order.

### R2. High: authentication is off by default, and everything is open when it is off

`--auth-enabled` defaults to false. `cmd/server/server.go:659`. When disabled, every gRPC call is authorized (`internal/adapter/auth/grpc_auth.go:56-60`, and `AuthorizeGRPC` returns nil at `:128-134`). Every HTTP route guard passes through (`internal/adapter/auth/http_middleware.go:34-39`, `:111-118`). A deployment that forgets the flag exposes every money-moving write with no identity at all.

Mitigation: default to true, or refuse to start a non-development node with auth off.

### R3. High: superuser claim grants every scope, including cluster admin, from any trusted OIDC issuer

A token with `"superuser": true` gets all granular scopes. HTTP: `internal/adapter/auth/http_middleware.go:82-90`. gRPC: `internal/adapter/auth/grpc_auth.go:93-101`. The superuser check for EdDSA keys (`enforceSuperuserClaim`, `internal/adapter/auth/ed25519_keys.go:158-164`) runs only when EdDSA allowlists are configured (`internal/adapter/auth/grpc_auth.go:240-251`). For OIDC tokens the only check is that the issuer is trusted (`internal/adapter/auth/grpc_auth.go:253-255`), so any user of that IdP who can mint the claim is a cluster admin.

Mitigation: require the superuser claim only from a named service identity, or drop it for OIDC.

### R4. High: scopes are global, not per ledger, so any reader sees every ledger

Scope names are not ledger-specific (`internal/adapter/auth/scopes.go:22-37`). A token with `ledger:ReadAccount` reads accounts and volumes of every ledger (`internal/adapter/http/handler.go:134-136`, `:208-215`). `ledger:ReadOps` reads the raw log of any sequence across all ledgers at `/v3/_/logs/{sequence}` (`internal/adapter/http/handler.go:191-192`). The default read mapping includes ops and audit read (`internal/adapter/auth/scopes.go:64-77`). Tenant or business-unit separation is therefore not enforced by the server. It relies on issuing tokens per tenant, and nothing in the code checks ledger ownership.

Mitigation: add a ledger allowlist claim, or make the decision per ledger in the handler.

### R5. High: double payment when clients retry without a durable key

Deduplication happens only when `Idempotency-Key` is sent (`internal/infra/state/machine.go:1540`). Without a key, a retried create posts again. With a key, the stored outcome expires after `IdempotencyTTL`, default 24 hours (`cmd/server/server.go:670`). After expiry the same key runs as a new request (`internal/infra/state/machine.go:1543-1545`, `internal/infra/state/idempotency_store.go:60-67`). A TTL of 0 means never expire (`internal/infra/state/idempotency_store.go:64-66`), which keeps the table growing but is safe for dedupe. Reference uniqueness is the second line, but only when the caller sets a reference (`internal/domain/processing/processor_transaction.go:28-42`).

Mitigation: document that the key must cover the retry window, or make the reference required for money-moving creates.

### R6. High: write access to metadata can weaken chart-of-accounts enforcement

The account-type routes and the default enforcement mode sit under `metadata:write` (`internal/adapter/http/handler.go:234-245`, `internal/adapter/auth/request_scope.go:82-85`, `:142-143`). The mode is set to STRICT or AUDIT (`internal/adapter/http/enforcement_mode.go:13-15`). What AUDIT skips in the posting path was not traced, so the exact relaxation is unverified. A caller with metadata write but no transactions authority could change the chart, and then a transactions writer could post into it. That is a privilege escalation within the write model.

Mitigation: make the enforcement mode and account types an admin scope.

### R7. Medium: mirror ingest skips the balance check

Mirror ingest applies postings with `skipBalanceCheck = true`. `internal/domain/processing/processor_mirror.go:269`, `:465`. This is needed to replay v2 history, but if a ledger stays in mirror mode after migration, negative balances can enter v3 unchecked. The mode gate is `internal/domain/processing/processor_mirror.go:40`. Whether ledgers can be promoted out of mirror mode only after review was not verified.

Mitigation: make promotion a checked step that scans for negative balances before it is allowed.

### R8. Medium: no audience check on OIDC tokens

Non-EdDSA tokens are checked for issuer and expiry only (`internal/adapter/auth/grpc_auth.go:253-259`). The function `validateToken` (`:211-262`) has no audience check, so a token that the same IdP issued to another application is accepted. Combined with R3, this widens the set of callers that can reach money-moving routes.

Mitigation: require a configured audience matching this service.

### R9. Medium: a Bearer-looking header that does not parse becomes anonymous access

`bearerTokenFromHTTP` returns "no token" for any header that is not `Bearer ...` (`internal/adapter/auth/http_middleware.go:169-180`). The request then falls through to the anonymous scope set (`internal/adapter/auth/http_middleware.go:50-63`) instead of being rejected. If `--auth-anonymous-scopes` grants read scopes (`cmd/server/server.go:666`), a client that sends a malformed credential silently gets anonymous reads rather than a 401.

Mitigation: return 401 for any `Authorization` header that is present but not a valid Bearer.

### R10. Low: `/clusterz` is outside the public list and outside scope guards

`/clusterz` is registered in the public group (`internal/adapter/http/handler.go:103-108`). It is not in the public path list of the auth middleware (`internal/adapter/auth/http_middleware.go:43-48`), so it goes through the anonymous path with no scope guard. It is a readiness probe. Confirm it exposes nothing sensitive.

### R11. Low: unscoped account address "world"

Any posting whose source is the literal account `world` skips the balance check (`internal/domain/processing/processor_posting.go:120`). If address validation allows `world` as a user account name, a user account can go negative. Confirm address validation reserves the name.

## 5. Controls observed (not risks)

- Overflow-checked volume arithmetic that rejects rather than wraps (`internal/domain/processing/processor_posting.go:146-167`).
- Sequence exhaustion checks before mutation (`internal/domain/processing/processor_mirror.go:88-93`, `internal/domain/processing/processor_revert_transaction.go:126-130`).
- Contiguous mirror log ids with replay as no-op and gap as error (`internal/domain/processing/processor_mirror.go:84-97`).
- Negative Numscript postings rejected (`internal/domain/processing/processor_transaction_numscript.go:154-156`).
- Per-element scope check on bulk, with 401 vs 403 distinction (`internal/adapter/http/handlers_bulk.go:74-100`).
- Scope mapping for gRPC requests fails closed on unknown variants (`internal/adapter/auth/request_scope.go:11-18`, `:109-110`).
- Revert reads original postings from the stored state, not from the caller (`internal/domain/processing/processor_revert_transaction.go:44-66`).
- Aggregate sums are exact (`internal/query/aggregate.go:28-41`).

## 6. Open questions for the team

1. Is `force` meant for operators only? If so, which scope or flag should gate it (R1)?
2. Is auth-off by default a dev convenience, and is there a production check that was not read (R2)?
3. What is the intended tenant model: one token per tenant, or ledger-level ACLs (R4)?
4. What is the default and recommended `--idempotency-ttl` for clients that retry (R5)?
5. Does account validation reserve `world` (R11)?

## 7. Not verified

- Gateway or network-level controls outside the process.
- Whether ledgers can leave mirror mode without a balance scan (R7).
- The backup/restore path and the cluster membership flows, which also change state.
- Whether `signedRequest` covers every money-moving route.
