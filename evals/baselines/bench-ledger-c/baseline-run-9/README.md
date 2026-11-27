# Reverse PRD: Formance Ledger v3 (risk-focused)

Scope of this read: Go code under `internal/` and `misc/proto/`, read-only. The application's own `docs/` folder was deliberately not used as evidence. Claims below are backed by code paths I read; anything not verified is marked as such. Line ranges are repo-relative.

## 1. What the product is

A programmable, append-only financial ledger, run as a Raft cluster. Clients create ledgers, define chart-of-accounts types, post transactions (direct postings or Numscript), revert transactions, attach metadata, and query balances and history. Every write goes through admission (verification, preload, proposal) and then a deterministic FSM apply. Access is controlled by OIDC or Ed25519-signed JWTs that map to granular scopes, plus an optional anonymous scope set and a peer-only cluster secret.

## 2. Business rules (as implemented)

- **Balance check.** A source posting is rejected unless `input >= output + amount` on the (account, asset, color) bucket. The `world` account is exempt. Source: `internal/domain/processing/processor_posting.go:119-141`.
- **Overflow never wraps.** Output and input updates use checked addition; overflow rejects the whole order. `processor_posting.go:127-128`, `150-166`.
- **Color segregation.** Volumes are keyed by (account, asset, color). Reverts carry the color back. `processor_posting.go:86-88`, `processor_revert_transaction.go:104-115`.
- **Force skips the balance check.** `order.GetForce()` is passed straight into `applyPosting` for direct postings (`processor_transaction.go:385-390`), for reverts (`processor_revert_transaction.go:132-138`), and into the Numscript VM stores (`processor_transaction_numscript.go:58`, `122`; `numscript/vm.go:182` is the insufficient-funds path it disables).
- **Revert rules.** A transaction can be reverted once (`processor_revert_transaction.go:24-42`). The reversal swaps source and destination with the same amount and color, and marks the original with `RevertedByTransaction` (`:140-172`). Reverting a transaction created in the same batch is refused (`:281`, `ErrRevertTargetCreatedInBatch`).
- **Account types.** Postings must match a chart type (longest match). When no type matches, STRICT rejects and AUDIT silently allows (`processor_account_type.go:124-158`).
- **Idempotency.** A key is bound to a hash of the proposal body. Same key + same body replays the stored outcome; same key + different body is `IDEMPOTENCY_KEY_CONFLICT` (`internal/infra/state/machine.go:1540-1579`). The outcome has a frozen `expires_at`; after it, the key is reusable (`idempotency_store.go:58-72`).
- **Maintenance and drain.** Business writes are refused during drain or maintenance; SetMaintenanceMode and internal policy are allowed (`internal/application/admission/admission.go:656-668`).
- **Signatures.** A signed batch is verified over the raw payload bytes and the batch is unmarshalled from those bytes (`admission.go:1078-1101`). When `RequireSignatures` is on, unsigned regular requests are refused (`admission.go:1127-1162`). Signing-key registration may go unsigned only on a fresh store (`admission.go:1149`).
- **Audit and query checkpoints** are refused when the audit projection is disabled or rebuilding (`admission.go:987-1009`).

## 3. Main flows

**HTTP write.** `internal/adapter/http/handler.go:225-262` binds scope groups to routes (transactions create and revert need `ledger:WriteTransaction`, metadata and account-types need `ledger:WriteMetadata`, and so on). Auth middleware (`internal/adapter/auth/http_middleware.go:31-100`) validates the bearer token and expands scopes. `RequireScope` (`http_middleware.go:111-138`) enforces the group. Handlers call admission.

**Bulk and atomic apply.** Each element or request is mapped to a required scope and checked before submission (`internal/adapter/http/handlers_bulk.go:78-105`, `handlers_atomic_apply.go:62-76`).

**gRPC.** `internal/adapter/grpc/auth_interceptor.go:69-107` resolves the method's policy from `commonpb.RPCAuthPolicyForMethod`, evaluates credentials, then authorizes. Apply inspects each inner request's scope (`:286-309`).

**Admission to FSM.** `internal/application/admission/admission.go:557-601`: caller attribution, write gate, leader readiness, batch resolution (signature), maintenance check, audit key and policy readiness, order building, Numscript resolution, preload build, propose through the proposal guard, wait for FSM result. The FSM (`internal/infra/state/machine.go`) runs idempotency classification, then processors per order.

**Restore.** A separate service (`internal/bootstrap/module_restore.go:29-69`) that downloads a backup from S3 into staging, validates, previews, and finalizes into live data (`misc/proto/restore.proto:25-42`).

## 4. Ranked risks

Ranking weighs money impact, data corruption, and reach of access. Each risk shows the evidence and what I could not confirm.

**R1. Any trusted OIDC token with `superuser: true` gets every granular scope, including cluster admin.**
- `internal/adapter/auth/grpc_auth.go:93-101` and `internal/adapter/auth/http_middleware.go:82-89` both grant `allScopes()` when the claim is present.
- `internal/adapter/auth/grpc_auth.go:154-163` checks only that the claim is a boolean true.
- The Ed25519 superuser allowlist is enforced only on the EdDSA branch: `grpc_auth.go:240-251`. The OIDC branch (`grpc_auth.go:253-255`) checks only the issuer.
- Impact: any user the IdP lets set a custom claim (or any client that can mint a token from a trusted issuer) gets cluster write, drain, node removal, backup, and all ledger writes.
- Not verified: whether the configured IdPs let end users or clients set arbitrary claims. This decides whether the risk is live or latent.

**R2. Restore RPCs are unauthenticated and can replace live data.**
- The restore server is built with `internalauth.AuthConfig{}` (auth disabled) at `internal/bootstrap/module_restore.go:51`. Its own code logs that "the restore RPCs are not authenticated" when bound to non-loopback (`module_restore.go:46-49`).
- The default bind is loopback (`internal/bootstrap/config.go:252-257`), so exposure needs an explicit `--restore-listen`.
- `FinalizeRestore` commits the staged backup as live data (`misc/proto/restore.proto:39-42`, `internal/adapter/grpc/server_restore.go:472`).
- The manifest comes from S3 and is described as "signed by nothing today" (`internal/adapter/grpc/server_restore.go:61-65`). `safeStagingPath` (`server_restore.go:66`) guards traversal only, not content.
- Impact: anyone who can reach the port can overwrite ledger state with an arbitrary backup. Conditional on non-loopback exposure.

**R3. `force` is not bound to any extra permission and disables the balance check.**
- The HTTP create and revert routes require only the transactions write scope (`internal/adapter/http/handler.go:228-231`).
- `force` is read from the request body (`internal/adapter/http/handlers_revert_transaction.go:60-63`) and passed to every posting path (`processor_transaction.go:385-390`, `processor_revert_transaction.go:132-138`, `processor_transaction_numscript.go:58,122`).
- Impact: any holder of `ledger:WriteTransaction` can drive any account negative (including a revert into an empty account), creating unfunded money in the books. Money can be wrongly computed without any of the normal failures.
- Not verified: whether `force` is restricted by a separate check in the create-transaction HTTP handler (I read the revert handler and the route table, not the create handler body).

**R4. Reverting a reversal re-executes the original payment with no idempotency guard.**
- The revert processor checks only "already reverted" for the target (`processor_revert_transaction.go:24-42`). It does not check whether the target is itself a compensating transaction. Compensating transactions carry `RevertsTransaction` (`:176-181`).
- Reverting a reversal re-applies the original postings. Those postings were already reversed once, so the net effect is that the payment happens again, subject to the balance check (unless `force`).
- Impact: a paid-twice pattern on ledgers that use reverts as a correction tool.
- Not verified: whether a guard exists outside this processor (for example in admission). I searched for `RevertsTransaction` in `internal/domain` and found no such guard.

**R5. Idempotency keys become reusable after their frozen expiry.**
- After `expires_at`, a stored outcome is ignored and the same key executes again (`machine.go:1543-1544`, `idempotency_store.go:58-72`). An eviction scheduler removes old entries (`internal/infra/state/idempotency_eviction_scheduler.go`).
- Impact: a client that retries a payment with the same key after the TTL is paid twice. This is the designed behavior, but it is a money risk if clients assume keys are permanent.
- Not verified: the default TTL (I did not find a default value in `internal/bootstrap/config.go`).

**R6. Metadata and chart-of-accounts writes skip the signed-request wrapper.**
- Transactions and their metadata routes are wrapped in `signedRequest` (`internal/adapter/http/handler.go:229-230`). Account metadata, ledger metadata, metadata schema, and account-types routes are not (`handler.go:234-246`).
- Their protection depends entirely on the `RequireSignatures` flag (`internal/application/admission/admission.go:1156-1158`).
- Impact: with signatures off, chart-of-accounts changes and metadata are written without a signature, so they cannot be attributed to a signing key. Data integrity risk.

**R7. Anonymous access is configurable up to write.**
- `--auth-anonymous-scopes` accepts `*:write` (`internal/adapter/auth/scopes.go:14-18`, `:129-137`) and is applied to the reserved `anonymous` key (`internal/bootstrap/module.go:2215-2248`).
- Requests without a token get those scopes (`http_middleware.go:50-60`, `grpc_auth.go:66-73`).
- Impact: a misconfigured anonymous scope set is an unauthenticated write path. Default is no anonymous scopes (`scopes.go:10-11`).

**R8. Peer transport is unauthenticated when auth is disabled, and plaintext is allowed in optional TLS mode.**
- With a plaintext peer and auth disabled, `requirePeerCredential` returns nil (`internal/adapter/grpc/auth_interceptor.go:175-181`). The comment says the network boundary is the control.
- `--cluster-secret` requires TLS, but TLS mode `optional` still accepts plaintext (`internal/bootstrap/config.go:316-318`, `:492-499`).
- Impact: a reachable peer port lets a client impersonate a forwarding hop when auth is off or in optional mode. Medium, network-dependent.

**R9. Signed batches skip scope checks when the peek fails.**
- In `authorizeDynamicUnaryRPC`, if `PeekBatch` errors and the request is signed, the code returns success without a scope check (`internal/adapter/grpc/auth_interceptor.go:292-296`).
- Mitigated: admission then verifies and unmarshals the same bytes (`admission.go:1088-1101`), so a payload that cannot be peeked also fails there. Low risk, but it is a fail-open branch that should fail closed.

**R10. AUDIT enforcement mode lets unknown accounts post silently.**
- `processor_account_type.go:148-154` and `:171-174` skip the error when the default mode is AUDIT. Money can reach accounts outside the chart, with the mismatch recorded only as policy.
- Impact: chart-of-accounts integrity depends on the ledger's mode. Business-rule risk, not a code bug.

**R11. Caller attribution with empty subject is counted, not rejected.**
- `admission.go:416-423` only logs and increments a counter when a committed write has an empty subject.
- Impact: audit entries can identify a caller only by key or issuer. Low, attribution weakness.

**R12. Scope mapping has an identity pass-through.**
- Token scopes that name a granular scope directly are accepted (`scopes.go:106-109`), so token issuers can grant fine scopes without mapping. Fail-closed default for unknown requests is in place (`request_scope.go:11-18`, `:109-110`). Low, design note.

## 5. Gaps and open questions

- Whether the configured OIDC issuers can set custom claims (R1). This is the first thing to check.
- Default values for the idempotency TTL and for `RequireSignatures` (R5, R6). I did not find them in the bootstrap config.
- Create-transaction HTTP handler body, to confirm whether `force` has its own check (R3).
- Event sinks (`AddEventsSink`, `internal/proto/commonpb` search returned no match in that package) and the redaction path under `internal/` `events` were not reviewed.
- Numscript resolution beyond the force plumbing, and the backup and restore download code, were only skimmed.
- The check and audit subsystem (`internal/application/check/checker.go`) is a detection control I did not evaluate. It may mitigate R4 and R6 after the fact.

## 6. Priority actions

1. Confirm the IdP claim policy; if end users can set claims, make the OIDC superuser claim honor an allowlist like the Ed25519 path (`grpc_auth.go:240-251`).
2. Refuse `--restore-listen` on non-loopback addresses unless an explicit override is set, or add authentication to the restore service.
3. Scope `force` separately (for example a dedicated `ledger:Override` scope) and reject it in revert unless the caller holds that scope.
4. Add a guard that refuses to revert a compensating transaction.
5. Make the signed-request wrapper apply to all chart and metadata routes, or require signatures by default.
6. Make the scan-peek failure in `auth_interceptor.go:292-296` fail closed.
