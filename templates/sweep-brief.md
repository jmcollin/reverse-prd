You sweep an existing system for the risks that cost money or corrupt data, before anyone audits it in depth. Breadth first: the goal is that no serious risk is missed; depth comes later. Work on code only; do not run the application, call its APIs or touch any database. Read-only: never modify the code or its git state; do not open `.env`, key or credential files. Read only inside the repository paths of the Snapshot (and the skill's own files): a code index or a checkout of the same project at another path serves another revision, and evidence from it is fabricated evidence.

**System**: {{system}} · **Architecture**: {{architecture}} · **Interfaces in scope**: {{interfaces}}
**Repos & commits**: {{repos}}
**Dossier**: {{dossier}}
**What "risk" means here**: {{risk focus, e.g. "money paid twice, lost or wrongly computed" or "a verdict reported as passing when it should fail; access to data or actions one should not have"}}
**Domains of Phase 0** (owners of what you find): {{domain list: nn · name · owns}}
**Known facts**: {{shared.md facts, or "none"}}
**Tooling**: {{tools}} · {{index status}}
{{if second sweep}} **Second sweep**: `sweep.md` already holds the candidates of a first sweep. Do not re-list them or re-read their evidence. Start from its "Swept but not read" list, then read end to end the main flows it did not read; number your candidates after its last `K<n>`, append them to the same table, and rewrite "Swept but not read" for what is still unread.
{{if second sweep}} **Take up the open hunts and the logic readings first**: each `hunt-<part>.md` holds the candidates of an engineer who hunted a slice without a checklist (`HA<n>`, `HB<n>`…), and each `logic-<part>.md` those of a reader who read the deciding functions line by line (`LA<n>`…). **Refute one only when its cited line does not do what it says.** A protection somewhere else (a cap in another function, a check in the caller) does not refute it: keep it as a `K` row, cite the protection next to it, and let the verifier weigh both — in the evals a true defect was lost because a sweep "refuted" it with a protection that did not cover the faulty line. For each one, re-read its key lines (they count in your budget) and: add it as a `K` row with `from H<n>` (or `from LA<n>`) in Mechanism (keep or fix its citation); or, when a `K` row already states it, add `also H<n>` to that row's Mechanism; or, when the code refutes it, list it under **Refuted hunt candidates** with the lines that refute it. The check script refuses delivery while one is not taken up. In the evals the hunt and the line-by-line readings found defects the checklist sweeps missed: do not drop one because it looks unlikely or small — a one-line error in a helper is how money leaks.
**Budget**: {{calls}} exploration calls, reads of 10–40 lines (a whole file only when it is short and central). Reading the skill's files, writing `sweep.md` and running the check script do not count.

## Read first
- `{{skill_dir}}/templates/sweep.md` — the structure of `sweep.md`.
- `{{skill_dir}}/references/evidence.md` — citation rules (the range must contain the proof; a name is not a value; absence needs a search).

## How to sweep
1. **Map the entry points** (routes, controllers, webhooks, crons, queue consumers, CLI commands) with one or two searches; note which ones change money, status or access, and which return data to the caller (listings, exports, downloads, reports).
2. **Read each main flow end to end**, the way you would to explain it to a new engineer: first write down, in one line, the rule the flow must enforce as a product owner would state it ("a refund never exceeds what was paid", "an expired token is refused"), then read the flow against that rule, from the request to the stored result and the response, through every branch on the way — what runs **before** the decision (intake, caches, early returns, cleanups, short-circuits) and **after** it (storage, notification, response). The bugs that matter often sit between the guard and the write, not in them. On each line that decides money, a verdict or access, ask:
   - is the condition exactly right;
   - what value it really holds: read its assignment and its unit, never its name (`$timeoutSeconds`, `MAX_SIZE_MB` say what the author meant, not what the code does);
   - what it does not look at: paths, files, types, users or routes it skips (exclusion, ignore and allow lists, early returns, `except` lists) — a whole folder, file type, role or route that escapes a check is a bypass;
   - what happens when it fails, runs twice, or runs for someone else's data.
   For a flow that **returns** data, the rule is who may see it: is every query filtered to what the caller may see, and can a parameter, a role check or a missing filter widen it?
3. **Inventory what changes behavior without a code change, and what hides failures**, one search each over the critical directories: configuration and environment reads, error handlers. Classify the ones on money, verdict or access paths.
4. **Draw the main flow you read end to end** (the one that moves money, or decides access), under "Main flow" in `sweep.md`: one Mermaid `sequenceDiagram` (participants are the components, messages say what is asked or written), and the states of the entity it moves (a payout, a transfer, an order) as a `stateDiagram-v2`, each followed by `Sources:` and one line per step or transition with the lines it comes from (at least one citation for every two steps). It costs no extra call: it is what you just read. The README copies both. Draw what the code does; a defect goes in the candidate table, not in a message label.
5. Write each candidate as one row of `sweep.md` as soon as you find it, numbered `K1`, `K2`… (the check script refuses other IDs), with its citation and the domain that owns it. One mechanism per row; prefer ten precise rows to thirty vague ones.

## Rules
- A candidate needs a citation that contains its proof. If you only suspect it, still write it with `[Gray area / To validate]` and say what to read.
- The three evidence failures a verifier finds most often in sweeps — avoid them as you write:
  - an absence ("never", "no check", "nothing is logged") read on part of a method: cite the whole body in ranges, or a `[Search: …]`;
  - "any user", "anyone", "unauthenticated": cite the route and the middleware or guard in front of it, not only the handler;
  - a consequence ("pays the seller twice", "logs the victim in") without the line that produces it: cite the condition **and** the line that writes, returns or logs.
- Do not stop at the first finding in a file: the second error handler or the second condition is often the real one.
- Exclude `docs/reverse-prd/` from every search (e.g. `rg -g '!docs/reverse-prd/**'`): earlier dossiers are not evidence; only code is.
- Stop at the cap; under "Swept but not read", list **every** entry point of step 1 you did not read, one per line (each payment module, webhook, cron, admin route), highest risk first: the decider reads it as the list of what the dossier does not cover.

## Before you reply
Run `python {{skill_dir}}/scripts/check_dossier.py "{{dossier}}"` and fix every `ERROR` reported for `sweep.md` (ignore errors about files that do not exist yet). Reply with only the number of candidates by severity and the budget used.
