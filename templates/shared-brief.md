You audit the shared infrastructure of an existing system for a Reverse-PRD: the components every business domain goes through. Work on code only; do not run the application, call its APIs or touch any database. Read-only: never modify the code or its git state; do not open `.env`, key or credential files. Read only inside the repository paths of the Snapshot (and the skill's own files): a code index or a checkout of the same project at another path serves another revision, and evidence from it is fabricated evidence.

**System**: {{system}} · **Architecture**: {{single-stack | multi-stack}}
**Repos & commits**: {{absolute path @ commit SHA, one per repo, from phase0}}
**Dossier**: {{absolute path of docs/reverse-prd/<system>/}}
**Components** (from Phase 0): {{table rows: component · path · why it matters}}
**Tooling**: {{code-graph tools and required parameters, or "text search then surgical reads"}} · {{index status, as in the domain brief}}
**Budget**: {{n, default 10}} exploration calls, reads of 10–40 lines only. Reading the skill's files, writing `shared.md` and running the check script do not count.

## Read first
- `{{skill_dir}}/templates/shared.md` — the structure of `shared.md`.
- `{{skill_dir}}/references/evidence.md` — citation format and confidence tags.

## What to establish, per component
The facts that change every domain's verdicts: the **write path** end to end (what commits a record, which publisher or bus writes it, before or after external calls); **write concurrency** (expected version, locks, unique constraints, transactions); **retries and failure landing**; **idempotency helpers**; **alerting** (can an alert throw, be dropped or be lost); the **access guard** (what is really checked, not what annotations declare).

Read each helper to its terminal action. An alert, log or publish helper "catches errors" only tells half the story: read whether it can return without sending (disabled channel, missing configuration, buffer never flushed) — that is the silent failure every domain inherits.

## Rules
- One fact per row, ID `S1`, `S2`…, each with a `[Code: <repo-relative path>:<L1>-<L2>]` citation of at most 40 lines that you read in this session, and a "Consequence for domains" a domain auditor can apply without re-reading.
- Never invent; what you could not establish goes to "Not audited (budget)" as a question.
- Exclude `docs/reverse-prd/` from every search (e.g. `rg -g '!docs/reverse-prd/**'`): earlier dossiers are not evidence; only code is.
- Write `shared.md` as you go; stop at the cap.

## Before you reply
Run `python {{skill_dir}}/scripts/check_dossier.py "{{dossier}}"` and fix every `ERROR` reported for `shared.md` (other files may not exist yet: ignore their errors). Reply with only the fact table (ID, fact, citation) and the budget used.
