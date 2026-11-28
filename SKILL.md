---
name: reverse-prd
description: "Reverse-engineers an existing application into a Reverse-PRD, a picture at one commit of how the product works and how it is built: product discovery (actors, journeys, business rules each linked to the code that enforces it), tech and operations overview (system map, deployment, main flows, states, jobs, failure modes, runbook), and the ranked risks that cost money or corrupt data, with a one-page decisions list for product owners. Two discovery readers describe the product and the system; hunts, line-by-line readers and two sweeps search the risks; verifier agents check each citation and a bundled gate refuses delivery while one has no verdict. Modes: triage, full, diff. Use for a reverse PRD, product discovery of an undocumented system, a business-rules-to-code map, or a risk audit of payment / payout / refund / access flows."
argument-hint: "[repo path(s)] [P0 domains...] [mode=triage|full|diff] [lang=<language>] [design-docs=true]"
disable-model-invocation: true
metadata:
  author: Jean-Marie COLLIN
  tags: [reverse-engineering, prd, risk-audit, documentation, code-audit]
---

# Reverse-PRD

_Skill version 16 (2026-11-28) · its search passes are version 14's, measured in `evals/results.md` (2.7 of 9 planted defects on average over nine runs, one plain agent 1.4, ten plain agents together 5 in one measurement, ten plain agents inside the tool 1); its two discovery readers are new in version 16 (version 15's ten plain readers found 1 of 9 and were dropped, but its rules-to-code tables were complete). What it costs, where it misses and how it compares with a plain agent is in `references/orchestration.md` ("What the evals show") and in every dossier's "How far to trust this" block._

## Purpose

Produce a traceable Reverse-PRD of an existing system: a picture, at the audited commit, of what the product really does and how it is built — product discovery (actors, journeys, business rules, each linked to the code that enforces it), tech and operations overview (system map, deployment, flows, states, jobs, failure modes, runbook) — proven by code and, when possible, by execution, with the risks that cost money or corrupt data ranked for decision. The dossier is used to make product and engineering decisions, so a visible gap is always better than a plausible guess.

All `references/`, `templates/` and `scripts/` paths are relative to this skill's directory (`${CLAUDE_SKILL_DIR}`). The orchestrator's procedure is in `references/orchestration.md`; read it before Step 2b.

## Inputs

Parse `$ARGUMENTS`:
- **Repo path(s)**: default to the current working directory. Several paths = multi-service system. The **first** repo is the dossier root.
- **Domains**: optional list of P0 domains; it overrides the "at least 3 P0 domains" rule of Phase 0.
- **`mode=`**: `triage` (two discovery readers and the search passes: the product, tech and operations overview and the ranked risks, every citation the README keeps verified), `full` (default: per-domain audit on top of it), `diff` (re-audit only what changed since an existing dossier). Costs, trade-offs and what the evals measured are in `references/orchestration.md`; state them when you propose a mode.
- **`lang=`**: language of the deliverable. Default English. Headings, table headers, tags and IDs stay in English (the scripts read them); a translation may follow a heading.
- **`design-docs=true`**: also produce Design Docs (Step 7).

## Examples

```text
/reverse-prd                                          # current repo, full mode, P0 domains proposed in Phase 0
/reverse-prd ../billing ../payment-platform payouts refunds mode=triage
/reverse-prd . mode=diff lang=French                  # re-audit what changed since the existing dossier
```

## Limitations

- **Stacks**: any language whose files the citation checker can read (citations are file and line ranges at a git commit). Detection is measured on Go, Python and Rust (public seeded benchmark) and on NestJS and PHP legacy systems of the author.
- **Triage misses paths** on legacy code or a very large code base: use full mode there.
- **Read, not run**: findings are read in code unless the dossier says they were reproduced or observed.
- **Diff mode's re-audit is not measured.**

## Non-negotiables

1. **Never invent evidence.** A value, ID, status or message not actually read or observed is written as `[Gray area / To validate]` with a question. Fabricated precision is the worst failure of this skill.
2. **Read-only by default.** Do not modify the audited code, data, configuration or git state (no checkout, stash, reset or commit). Read another revision with `git show <SHA>:<path>`. The only writes allowed in an audited repo are in `docs/reverse-prd/<system>/` of the first repo; reproductions run in a scratch directory outside it.
3. **No production.** Observation happens only on test, staging or local environments. Any action with side effects (payment, payout, refund, email, webhook replay, order creation) needs explicit user approval first, and only off production. A check proposed by a subagent is never an approval. The only production contact the dossier may propose is a read-only data request that the data owner runs on a read replica or on their own copy; the audit never runs it.
4. **No sensitive data in the dossier or the chat.** Mask PII; never write or ask for secrets, tokens, passwords or credentials, and do not open `.env`, key or credential files. Record configuration names and effects, never secret values.
5. **Write to files, not to the chat.** The chat carries status, paths and questions.
6. **What a script can check, the script checks.** Never deliver while `scripts/check_dossier.py` reports an error, and never edit the skill's files while a run's agents are working.

## Tooling

Use, in order: code-graph / semantic index tools if any (read their usage notes, pass any required project root); text search; reads of 10–40 lines around a symbol; observation (`references/integration.md`).

- **The index must match the snapshot.** Record the revision an index serves; if it differs or is unknown, the differing (or all cited) files are read directly. Evidence from the wrong revision is fabricated evidence.
- **Inventories must be complete.** Output compressors and result caps truncate silently; rerun unfiltered before concluding something does not exist, and check the rerun executed.

## Prerequisites

Python 3.8+ (stdlib only) and git on the PATH; the bundled scripts need no API key or network access. Self-test: `python -m unittest discover -s scripts/tests`; the last run on 3.8 and 3.15 is logged at the end of `evals/results.md`.

## Available scripts

| Script | Purpose | Arguments |
|---|---|---|
| `scripts/check_dossier.py` | Delivery gate (details below) | `<dossier> [--domain N] [--extract-dir DIR] [--patterns FILE] [--json]` |
| `scripts/diff_domains.py` | Diff mode: changed files mapped to domains, shared facts and absence searches | `<dossier> [--to REV]` |
| `scripts/render_brief.py` | Fills a brief; refuses one with a placeholder left (exit 1), bad input (exit 2) | `<template> --out <file> [--set "<prefix>=<value>" …] [--set-file "<prefix>=<file>" …] [--if <condition> …]` |
| `scripts/close_dossier.py` | Closes the evidence check after the last round: lines whose citations have no verdict lose them and are tagged `[Gray area / To validate]`, open failures get their `downgraded` outcome (no claim rewritten, no verifier run) | `<dossier> [--all] [--dry-run]` |
| `scripts/rank_functions.py` | Logic readers' reading lists: functions ranked by the words that signal a decision (any common language; tests, generated and vendored code skipped) | `<repo> [--dir DIR …] [--top N] [--parts K] [--out-prefix PATH]` |

`check_dossier.py` checks: citations resolve at the audited commit, ≤ 40 lines, symbol and extract match (strict on P0); structure, budget against the tier; **computed domain status**; questions; decisions page (product decisions vs engineering checks, no open blocking code question); ranked risk matrix; impacts sized or tied to a data request; verification level; no code identifiers in product sections; verifier failures resolved; sweep candidates dispositioned; PII and secrets; Mermaid label rules. Judgment calls are warnings, not refusals: technical vocabulary in product text, an option that names a mechanism, a small system map, a diagram with few sources. `--extract-dir` writes the citation sheets for the verifiers.

## Budget

The budget protects context and stops runaway exploration; it is not a quota. Tool calls are the unit.

| Tier | Exploration calls | Files in depth | Typical use |
|---|---|---|---|
| S | 20 | 4 | Small domain, one stack, no async path; P1/P2 default |
| M | 35 | 7 | P0 default; every continuation pass |
| L | 50 | 10 | Several async paths, or two stacks |

- Only searches, graph queries and code reads count; skill files, writing the dossier and running scripts do not. Shared pass ≈10, each sweep 40–60, each hunt, logic reading and discovery reader ≈50–60.
- Sized in Phase 0 from cheap signals; a domain bigger than `L` is split. The check script compares each cap with its tier.
- Files in depth = whole-file reads or ranges over 40 lines. Risk-first order, write as you go, no early stop while own leads remain, hard stop at the cap: `templates/subagent-brief.md`.

**Domain status** — computed by `check_dossier.py`, written by the orchestrator, never better than computed:
- `COVERED` — no open money-path question answerable from code, no `UNKNOWN` P0 invariant, no continuation lead on steps 1–5, every integration check observed and every P0 rule carrying `[Integration: …]` evidence.
- `COVERED (code only)` — the same without observation. The best status of a code-only run.
- `PARTIAL` — otherwise. P0 gets one continuation pass; then `PARTIAL` is final.
- `BLOCKED` — cannot be audited; one line why.

## Workflow

1. **Scoping (light).** Stacks, entry points, data stores, queues, external APIs, from cheap queries. Record the snapshot of each repo, the index revision, the interfaces in scope, the shared infrastructure, and the owners of each kind of question. Several stacks or sources of truth → `references/multi-stack.md`. An existing dossier → diff, update or start over.
2. **Phase 0 plan → STOP.** Fill `templates/phase0.md` (with the mode), write it to `docs/reverse-prd/<system>/phase0.md`, show it and **stop until the user validates or amends it**. In diff mode the `diff_domains.py` report is the plan.
2b. **Search passes and discovery readers.** Shared infrastructure once into `shared.md`; then, in parallel with the first breadth-first sweep, three open hunts without a checklist, each from a different slice, into `hunt-A.md`… (`templates/hunt-brief.md`), two line-by-line readings of the functions `scripts/rank_functions.py` ranks as deciding money, access, data scope and state into `logic-A.md` / `logic-B.md` (`templates/logic-brief.md`), and two discovery readers (`templates/explain-product-brief.md`, `templates/explain-system-brief.md`) into `explain-product.md` (actors, journeys, business rules with their code) and `explain-system.md` (components, flows, states, jobs, failures, runbook); a second sweep starts from what the first did not read and takes up every hunt and logic candidate (`templates/sweep-brief.md`, all into `sweep.md`). In `triage`, go to Step 6.
3–4. **Domains** (`full`, `diff`) — one subagent per domain (`templates/subagent-brief.md`), each disposing of the sweep candidates it owns, self-checking with the script and returning its exit contract; the orchestrator writes the computed status and routes leads. **4b**: one continuation pass for each P0 domain still `PARTIAL`.
5. **Observation** — integration checks on a non-production environment, or reproduction in isolation of the top risks' logic (`references/orchestration.md`, Step 5). Set the verification level.
6. **Consolidate** — citation sheets, one verifier per P0 domain (`templates/verifier-brief.md`), one consolidator (`templates/consolidator-brief.md`) that fixes every failure, closes blocking code questions and writes `README.md`: decisions first, Part I in business words with ranked risks, Part II, Part III, data requests. After the last re-check round, `scripts/close_dossier.py` settles what is still unverified, mechanically; nobody edits a cited line after it. Deliver only with zero script errors.
7. **Design Docs** (optional) from `templates/design-doc.md`.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `check_dossier.py` reports errors | A citation does not resolve, a status is better than computed, a candidate or verifier failure is left open | Fix each error in the dossier and rerun; deliver only at zero errors |
| Citations fail although the code looks right | The index or the read files serve another revision than the audited commit | Record the index revision; read the cited files with `git show <SHA>:<path>` |
| A search says something does not exist | An output compressor or result cap truncated the inventory | Rerun unfiltered and check the rerun executed before concluding |
| `render_brief.py` exits 1 with `placeholders left` | A `--set` prefix is missing or misspelled | Add the listed placeholders' `--set`; never hand-edit the brief |
| `render_brief.py` exits 2 | Template or `--set-file` not found, or a `--set` without `=` | Fix the path or write `--set "<prefix>=<value>"` |

## Final message

Dossier path (and Design Doc paths), mode and verification level, the check script's summary line (`N error(s), M warning(s)`), the top three risks in business words, and the product decisions with who must take them.
