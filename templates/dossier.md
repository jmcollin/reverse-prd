# Reverse-PRD — {{system}}

_Date: {{YYYY-MM-DD}} · Architecture: {{single-stack | multi-stack}} · Interfaces: {{UI | API only | both | none}} · Plan: [phase0.md](phase0.md) · Shared infrastructure: [shared.md](shared.md) (if any)_
_Snapshot: {{repo @ commit SHA, one per repo}} · Integration env: {{name · deployed version or "unknown"}}_
_Verification level: {{observed | reproduced | code only}} — `observed`: at least one risk seen on an environment; `reproduced`: at least one risk executed in isolation; `code only`: nothing was run._

_Every section below holds `_pending_` until Step 6 fills it._

---

## Decisions to take

One page. {{When the verification level is "code only": "No risk below has been reproduced or observed: each is read in the code, not seen happening."}}

**Top three**: the three decisions that matter most, one line each — the risk in business words, what doing nothing exposes (`per occurrence: one full payout`), and who decides. They are rows 1–3 of the table below.

### How far to trust this
Short lines in plain words (no "verifier table", "delta sheet", "round"): Evidence, Not read and Cost are about **this** dossier and come from its own files (the check script requires the counts and a cost figure); What this tool misses is about the tool and is copied exactly as written below (the check script compares it with this template).
- **Evidence**: verification level; `<n>` citations checked by a second reader; `<k>` were wrong at first and were fixed, narrowed, turned into open questions or removed; `<j>` were kept after a second look at the lines (rejected); every citation on this page and its sources passed that check, and a claim without a citation is written as a question. When a check listed only its failures, say how many passes were not recorded one by one. Open questions: how many, and how many an engineer could answer from the code — the decision rows that depend on those are provisional: name them. Impacts: how many are a number and how many wait on a data request.
- **Not read**: the five highest-risk entry points or areas the readers or domains did not reach, one per line, then `<m> more: see "Not read (full list)" at the end`. A risk there is not in the list.
- **Known from earlier dossiers** (only when `docs/reverse-prd/` holds an earlier dossier of this system): each risk an earlier dossier found in an area this run did not read, one line each, in that dossier's own words, with its name and date and `not checked in this run`. A money or data risk listed here also gets a row in Product decisions (`# earlier: <dossier> <ID>`), with its default and owner.
- **What this tool misses**: "Measured on public code with planted defects (evals/results.md), on sets never used to tune it: one engineer-like agent working alone found 1.4 of 9 on average, and ten of them working separately found 5 of 9 between them; the previous version of this tool, with its own search passes, found 2.7 of 9 on average at about the same cost. This version searches with ten such agents, then merges, checks and verifies what they report; its own detection is not measured yet. A blind second reader judged about half of the listed risks real, for the previous version and for the plain agents alike. On two of the author's own systems earlier versions found 8 of 10 and 1 of 2 known problems. Expect about half of what matters to be missed, more on very large code bases. Not measured: a comparison with an engineer reading the code. Treat the list as a first pass, not as complete." Then `**On this system**: detection was not measured on this system` — or, when the system has a list of known problems, how many were found and the missed ones in business words.
- **Cost of this dossier**: mode, subagent tokens, agent time and number of agents of this run (the orchestrator adds up what each agent reports); when they were not recorded, the mode's measured range — triage: `2.0 to 4.1 M subagent tokens, 13 to 29 agents (seventeen runs of versions 12 to 14; version 15 not measured; this run's cost was not recorded)`; full: `about 7 M subagent tokens, about 3 agent-hours, about 40 agents (two runs; this run's cost was not recorded)`.

### Product decisions
What a product owner decides: accept, fix now or fix later, for **every risk ranked 1–10 and every risk that happens today** in section 0 (the check script refuses a top risk without a row). Lower risks: one line each under the table, with default and owner. Business words only. When most impacts are `unknown`, say so above the table: "Rows are ranked by what one occurrence costs and who it hits, not by total money: the counts stay unknown until the data requests run." 

| # | Risk or decision (business words) | Options and their cost | Default if nobody decides | Impact (amount, count, or `unknown (D<n>)`) | Owner |
|---|---|---|---|---|---|

- **#**: the risk's rank and its IDs as in section 0 (`1 (K3, R02.1)`), or the question ID (`Q<nn>.x`) of a blocking question answerable only by `business` or `deployment`.
- **Options**: accept · fix now · fix later, each with what changes for the business and its cost: a size class (`S` ≤ 2 engineer-days, `M` ≤ 2 weeks, `L` more, labelled `estimate`; engineer time, not money), always, even when rough; add `to be confirmed by <owner>` when the dossier cannot size it well (never write a date nobody gave). Accept is `no spend; exposure as in Impact`, never "no cost". Fix later says when, and the exposure until then. Never the mechanism (keys, headers, locks, queries…): the check script flags it; the fix is in Part II.
- **Default if nobody decides**: what happens if nobody acts — the status quo (`accept: the risk stays`), not the recommendation.
- **Impact**: money, sellers, orders or users affected — or `unknown (D<n>)` pointing at the data request that would size it. Never a guess. When the count is unknown, still give the exposure the code bounds, so the row can be ranked: `unknown (D2) · per occurrence: one full payout` or `unknown (D3) · who: every API user`.

### Engineering checks
Questions that a decision above waits for: every open `Q<nn>.<k>` that a row of this page or of the risk matrix mentions is listed here, or that row says `does not block` (the check script refuses it otherwise). Blocking questions engineers must answer before the product decision is final. **#** is the question's ID `Q<nn>.<k>`, written as a question line in a domain file or, in triage, under "Open questions" in `sweep.md` with the number `00` (`Q00.<k>`) (the check script refuses other IDs). A question answerable from the code is not here: it was read before delivery.

| # | Question | Answer from | Owner | Estimate | Blocks |
|---|---|---|---|---|---|

---

> **How to read this dossier**
> - **Decisions to take** and **Part I (sections 0–3)** are for product and management: business words only, no code. **Part II (4–6)** is for engineering. **Part III (7–9)** is for operations and support.
> - `[Verified UI/Code]` — read in the code **and** seen working on a test environment (UI or API). Safe to rely on.
> - `[Inferred from code (untested)]` — read in the code, never observed. Likely true; confirm before a decision that costs money.
> - `[Gray area / To validate]` — not proven. Each one comes with a question.
> - `[CODE / OBSERVATION CONFLICT DETECTED]` — code and observed behavior disagree; the observed behavior is described as the product.
> - IDs: `R<nn>.x` = business rule of domain `<nn>`; `I1`–`I5` = integrity invariants (double processing, forbidden amounts, audit log, cross-system divergence, orphans); `S<n>` = shared-infrastructure fact; `Q<nn>.x` = open question.

# Part I — Product

Business words only: no class, method, table, column, flag or file names, no code. Say what happens to whom (`the seller is paid twice`), not how (`no idempotency key on the payout call`). A technical word a product owner would not know (queue, webhook, lock, cron, handler, route…) is replaced by what it means for the business or defined once in the glossary's "Business term" column; the check script flags it otherwise, here and on the decisions page, and refuses code identifiers (names in backticks, camelCase words). Engineering detail lives in Part II and in the domain files; link to it.

Citations are always `path:L1-L2` (or `[Code: path:L1-L2 Symbol]`): prose such as "file.php lines 3-4" is refused, because nothing could check it. Every citation of this page, of `sweep.md`, `shared.md` and the P0 domain files has been checked by a second reader.

## 0. Executive summary & risk matrix

**Summary** (6–10 lines): the product at the audited commit — who uses it, for what, the main journeys and how money or access moves — whether it is multi-stack, and the 3–5 major risks in business terms (money, users, data). The system map is in section 4.

| Rank | Domain | Risk (business words) | IDs (R / I / S / Q / K) | Likelihood | Confidence | Who is affected | Impact (amount, count, or `unknown (D<n>)`) | Impact if broken | Recommended action |
|---|---|---|---|---|---|---|---|---|---|

Rows sorted by **Rank** (1 = act first): money or data at stake first, then likelihood, then how cheap the fix is. Say in one line why the top three come first.

- **Likelihood**: `happens today` (the code path runs in normal use), `possible` (needs a concurrent call, a retry, a misconfiguration), `rare` (needs several failures at once), or `unknown`.
- **Confidence**: one of the tags above.
- **Impact**: consequence today, with the current protections — amount, number of sellers, orders or users when known; otherwise `unknown (D<n>)` followed by the exposure the code bounds (`per occurrence: …`, `who: …`).
- **Impact if broken**: worst case if the protecting mechanism fails.
- **Recommended action**: the business outcome to reach (`a payout can never be sent twice`), never the fix (`key the cache on…`); the technical fix goes in Part II.

**Coverage**
| Domain | Priority | Status (`COVERED` / `COVERED (code only)` / `PARTIAL` / `BLOCKED`) | Passes | File |
|---|---|---|---|---|

**Out of scope**:

## 1. Glossary
Merged from the domain files (triage: from the readers' reports); one row per business term. The "Name in code / data" column is the only place where code names appear in Part I.

| Business term | Exposed as | Name in code / data | Definition (one sentence) | Domain |
|---|---|---|---|---|

**Exposed as**: screen label (`UI`), API / webhook value (`API only`), `label / API value` (`both`), or `n/a` (internal term, or scope `none`). The column is always kept.

## 2. Actors, journeys & notifications
Merged from the domains' "Actors & permissions" tables (triage: from the readers' rules and main flows). Permissions are what the system really enforces, never what documentation declares.

| Actor (user, admin, external system, worker) | Business objective | What they can really do |
|---|---|---|

**Journeys**: one line per end-to-end journey, chaining the domain flows it crosses (links only, no new analysis), with the business delays proven along the way.

**Notifications catalog** — merged from the domain files (triage: from the readers' main flows).

| Notification | Channel (email, webhook, UI) | Trigger | Recipient role | Domain |
|---|---|---|---|---|

## 3. Business rules
The map from the product to the code: one row per rule the system enforces, merged from all domain files (triage: from the readers' `## Business rules`, the rules several readers state first, merged when they state the same rule), sorted by domain then risk. Business terms in every column but **Code**, which holds the line that enforces the rule (`path:L1-L2` in backticks, read once): it is verified like every citation of this page. The check script requires the section and at least one rule with its code; aim for every rule a product owner would ask about.

| ID | Domain | Business formulation | Exact rule in business terms (thresholds, delays, amounts) | Code | Confidence & risk |
|---|---|---|---|---|---|

---

# Part II — Engineering

## 4. System boundaries, contracts & bridges
**System map** — the picture of the system at the audited commit, from Phase 0's map corrected by what the audit read: a Mermaid `flowchart LR` of the actors, components (apps, services, workers, schedules), data stores, queues and external services (at least 4 nodes), each edge labelled with what flows on it, and the trust boundaries as subgraphs (internet, gateway, internal, third parties): the access risks sit on those lines. The diagram draws what is, not what is wrong: a risk goes in a `note` carrying its ID, never in an edge label. Right after it, `Sources:` and one line per node or edge, `- <node or edge>: \`path:L1-L2\`` (at least one citation for every two nodes; the check script counts them, and the verifier reads each one like any citation).

**Deployment** — the runtime units from the repos' deployment files (each deployable, its schedules and workers, the stores and queues it uses) as a Mermaid `flowchart` with its `Sources:` lines, or `none described in the repos` (the check script refuses that when the repos hold container, compose, Helm, Terraform or similar files). Name boxes by what they do (`payout worker`, `orders database`); chart and CI file names go in the sources, not in the boxes.

**Data model** (`full`; optional in `triage`) — the entities that hold money or access as a Mermaid `erDiagram`: what each stores, how they relate, and which one is the money record, with its `Sources:` lines.

- Contact points and protocols: one line per interface (HTTP API, webhooks in and out, queues, files, schedules), with its authentication.
- Real permissions matrix: what each role can do and the guard that enforces it (from the domains' "Actors & permissions"); with a UI in scope, UI vs API side by side.
- Key data mapping for P0: source vs target tables/entities (from the domains' "Data mapping").
- Write path and shared facts: how writes are committed and published, and the `S` facts every domain relies on.
- Technical cause and fix of each risk-matrix row (row → mechanism → fix).
- _(Multi-stack)_ bridge map between stacks: shared tables, sessions, queues, hooks, sync scripts, and the owner of each shared entity.

### Backend vs Frontend boundaries (consolidated — only when a UI is in scope)
- What lives only in the backend
- What is duplicated or validated on both sides
- What is purely frontend (with no backend guarantee)
- Main risks coming from this split

## 5. Business model, state machines & critical flows
**Main flow** — the money or access flow read end to end, as a Mermaid `sequenceDiagram` with its `Sources:` lines (triage: copied from `sweep.md`, "Main flow"; full: the top P0 flow of its domain file; add one per other money flow the audit read, e.g. payout and refund). **Main entity** (every mode): the states of the entity money or access hangs on (a payout, a transfer, an order), as a Mermaid `stateDiagram-v2` with its `Sources:` lines (triage: from `sweep.md`; full: from its domain file).
- Per critical entity: one line + link to the domain file holding the state diagram.
- Per P0 flow: one line + link to the domain file holding the sequence diagram.

## 6. Invariants & failure modes audit (P0/P1)

| Domain | I1 | I2 | I3 | I4 | I5 |
|---|---|---|---|---|---|

Verdicts `PROTECTED` / `PARTIAL` / `ABSENT` / `UNKNOWN`. Below the table: the worst failure-mode findings across domains, one line each, linked to the domain file.

---

# Part III — Operations & support

## 7. Automations & reconciliation
- Inventory: crons, workers, queues, webhooks — trigger, retry policy, where failures land (retry queue, DLQ, log only, nowhere).
- Reconciliation mechanisms per bridge or external system, and gaps.

## 8. Observability & recovery runbook

| Stuck or failed state | How it shows (log, alert, nothing) | How to unblock (tool, command, back-office action) | Who can do it | Domain |
|---|---|---|---|---|

**Silent failures**: errors swallowed on a money path, with `[Code: …]` — each one is also a risk-matrix candidate.

**Degraded mode**: per external dependency, what happens when it is down (from the domains' "Degraded mode").

## 9. Technical debt, legacy pitfalls & gray areas
- Dead vs active code, hardcoded values, hidden configuration, integrity risks without constraints.
- `[CODE / OBSERVATION CONFLICT DETECTED]` items.
- _(Multi-stack)_ cross-system consistency risks.
- Open questions not listed in "Decisions to take": one line each with its ID and owner.

---

## Data requests
Read-only counts or sums that would turn an `unknown` impact into a number. The audit never runs them: each names who runs it and who approves it. A request on production data runs on a read replica or on a copy the data owner holds — never on a production host. If the code records nothing that could answer it, say so instead of listing the request.

| ID | What to count or sum | Read-only query or source (and where: read replica / owner's copy / non-production) | Run by (role) | Approver (role) |
|---|---|---|---|---|

## 10. Design Docs
_Only if requested in Phase 0._ One line per Design Doc: domain, decision needed, link to `design/<nn>-<slug>.md`.

## Not read (full list)
Every entry point and area the readers or domains did not reach ("Swept but not read", domains `PARTIAL` and why), one per line, in business words, highest risk first.
