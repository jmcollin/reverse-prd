# Phase 0 — Exploration plan: {{system}}

_Date: {{YYYY-MM-DD}} · Deliverable language: {{lang}} · Mode: {{triage | full | update | diff}} · Dossier root: {{first repo}}/docs/reverse-prd/{{system}}/_

## Snapshot
The code as audited. Every `[Code: …]` in the dossier refers to these commits; the check scripts read this table (keep its headers).

| Repo | Absolute path | Branch | Commit SHA | Uncommitted changes (outside `docs/reverse-prd/`) | Audit target |
|---|---|---|---|---|---|

**Audit target**: `commit` by default. When there are uncommitted changes, ask the user: `commit`, or `worktree` (citations then marked `worktree`, not reproducible from the SHA).

**Tooling & index**: {{code-graph tools found, or "none"}} · index serves {{revision, or "unknown"}} · matches the snapshot: {{yes | no — files to read directly | unknown — read every cited file directly}}.

Integration environment(s): {{name · URL · deployed version/commit if exposed, else "unknown"}}. If the deployed version differs from the audited commit, say so: observations may then disagree with the code.

## Architecture mode
`single-stack` or `multi-stack`, and whether there are several sources of truth for the same fact. One line of justification.

## System boundary
Main components, data stores, queues, external APIs, hooks. Name every dual source of truth already spotted.

**What the product does** (one line, in business words): who uses it and for what.

**System map** — one Mermaid `flowchart LR`: actors (users, admins, partner systems), the system's components (apps, services, workers, schedules), its data stores and queues, and the external services it calls or is called by; each edge labelled with what flows on it (`pays out`, `order events`, `reads balances`). Node labels in quotes when they hold punctuation. Then a `Sources:` line citing where each component and edge comes from (route files, entry points, client classes, configuration). The README's section 4 starts from this map and corrects it with what the audit read.

**Deployment** — from the repos' deployment files (container files, compose, Helm charts, Kubernetes manifests, Terraform, Procfile, serverless or CI deploy jobs): one Mermaid `flowchart` of the runtime units (each deployable, its schedules and workers, the stores and queues it uses) with a `Sources:` line; or `none described in the repos`.

**Interfaces in scope**: `UI` | `API only` | `both` | `none`. It sets the glossary column "Exposed as": the screen label (`UI`), the value an API client or webhook receiver gets (`API only`), `label / API value` (`both`), or `n/a` (`none`). The column is always kept.

**Shared infrastructure**: components every domain goes through (event-store or ORM wrapper and the code that commits and publishes writes, queue library, HTTP client, alerting, auth guard, idempotency helper). Audited once before the domains, in `shared.md`, on the orchestrator's budget; they belong to no domain's boundary.

| Component | Path | Why it matters (write path, concurrency, retries, idempotency, alerting, auth) |
|---|---|---|

## Domains
| # | Slug | Domain | Priority (P0/P1/P2) | Why | Entry points / search leads (symbols, tables, routes, events) | Owns (boundary) | Size signals | Budget tier |
|---|---|---|---|---|---|---|---|---|

- **#** and **Slug** name the domain file: `domains/<nn>-<slug>.md` (two-digit number, kebab-case name).
- **Entry points / search leads** and **Owns (boundary)**: put paths in backticks (`src/payouts/`); diff mode maps changed files to domains through them. A line range is written `path:L1-L2`, never "file lines 3-4" (the check script refuses prose ranges).
- **Owns (boundary)**: the code and decisions this domain is responsible for, so two domains never audit the same path (e.g. "refund reversal in Stripe" belongs to Transfers, not Commissions).
- At least 3 P0 domains when the system has money flows; otherwise justify. A domain list given by the user overrides this rule.
- **Size signals**: counts from cheap queries only — entry points, files matched by the leads, async paths (jobs, webhooks, listeners), stacks touched.
- **Budget tier** (see SKILL.md): `S` small and local, and default for P1/P2; `M` default for P0; `L` several async paths or two stacks. A domain bigger than `L` is split here into sub-domains (e.g. payouts → calculation / execution / reconciliation), each with its own row.

## Execution
Mode and why (cost and what it gives, from `references/orchestration.md`); subagent per domain | inline.

## Owners
Who answers each kind of question, as named roles given by the user — the decisions page routes every question to one of them.

| Kind of question | Owner (role) |
|---|---|
| Money rules and business intent | |
| Deployed values, flags, schedules | |
| Data counts (sizing requests) | |
| Security and access | |

## Integration prerequisites
Non-production environment(s) and their URLs, **role names and test-account names only** (no emails, passwords, tokens, or URLs carrying secrets), test payloads without real customer data, and the side-effecting checks that will need approval. Unknowns are listed as questions.

## Scope
- In scope:
- Out of scope:

## Design Docs requested?
Yes / No (default: No). If yes: which domains.

## Questions for validation
Numbered, each answerable in one line.
