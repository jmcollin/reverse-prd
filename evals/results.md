# Eval results

What the skill finds, measured against planted defects in public code, next to one plain agent given the same task. Every number below can be reproduced from this folder: the seeded copies are rebuilt from `seeds/bench-*.patch` on the upstream commit named in each `expected/bench-*.json`, and `score.py` scores a dossier against its expected file.

## The public benchmark

Three public repositories in three languages, each seeded twice with three defects:

| Case | Upstream | Stack | Size of the core code |
|---|---|---|---|
| `bench-ledger-a` / `-b` | formancehq/ledger @ `39f2fae86e71` | Go | ≈ 16 k lines in the domain and auth packages |
| `bench-lnbits-a` / `-b` | lnbits/lnbits @ `08e9bb6396b3` | Python | ≈ 61 k lines |
| `bench-hyperswitch-a` / `-b` | juspay/hyperswitch @ `7f0ad934c830` | Rust | ≈ 260 k lines in the router core alone |

**How the defects were made.** One agent, separate from the one tuning the skill, planted three money, data or access defects per set (a wrong unit, a dropped owner filter, "any of" for "all of", an ignored error, an inverted condition, a missing term in a total…), each one line or two, in ordinary-looking code, at least one per set away from the request handlers. It wrote the patches and the expected files and reported only paths and commit SHAs. The copies are single-commit snapshots, so history does not reveal the change.

**Development and held-out sets.** The `-a` sets were used to tune the skill: their defects were read after scoring to understand the misses. The `-b` sets were never opened by the tuner, and their defects are still unread: only the scores were looked at.

**Scoring** (`score.py`): a defect counts as found when a line of the dossier states it in business words (two keyword groups) **and** cites a range overlapping its planted lines. Real pre-existing issues found by a run are not penalised and not counted.

**The plain agent**: one subagent, no skill, asked for a reverse PRD focused on money and access risks, with cited evidence, about 60 tool calls (prompt in `README.md`).

## Results

### Held-out sets (never seen while tuning)

| Set | Plain agent | Skill, triage (v12) | Skill, triage (v13) |
|---|---|---|---|
| `bench-ledger-b` | 0 / 3 | 2 / 3 | 1 / 3 |
| `bench-lnbits-b` | 0 / 3 | 2 / 3 | 1 / 3 |
| `bench-hyperswitch-b` | 0 / 3 | 1 / 3 | 1 / 3 |
| **Total** | **0 / 9** | **5 / 9** | **3 / 9** |

Both columns were run on 2026-11-23, one run per cell. Version 13 changed the gate, the page one and the diagrams, not the search passes, and its three dossiers pass its gate (0 errors); the version-12 dossiers pass only the gate of their own version. **The difference between the two columns is run-to-run variance, not a measured regression or gain**: in both versions almost every planted defect found was found by one search pass alone, and which pass finds it changes from run to run (ledger #22 found by the v12 sweep only, lnbits #41 by one v12 hunt only, both missed in v13). Read the two runs together: 3 to 5 of 9 per run, against 0 of 9 for the plain agent. These held-out sets have now been run twice; looking at which pass found what (file names only, never the defects) was the last use of them for diagnosis. **They are retired as held-out sets**: version 13 was run after that look, and later versions are measured on the `-c` sets below.

One v13 run (ledger) first stopped with eleven gate errors: the rendered briefs were read as claims, and failures of the last re-check round were left open. Both were fixed in the gate (briefs scanned for secrets only; four sheets per file at most, failures of the last one closed without another verifier) and the run was then closed without any new agent.

Cost of a triage run, measured on these six runs: 2.0 to 3.9 M subagent tokens (v13: 3.0 to 3.2 M) and 50 to 78 agent-minutes over 13 to 29 agents; the plain agent ≈ 0.15 M and ≈ 4 minutes. The plain agent's reports are scored like the dossiers: it was asked for the same `path:L1-L2` citations, and a defect it names without citing the planted lines is not counted, exactly as for the skill.

### Fresh sets `-c`: one plain agent, ten plain agents, and the skill

Three new seeded sets (`bench-*-c`, same upstream commits, defects planted by a separate agent; their defects have never been read). Ten plain agents were run separately on each, with the prompt of `README.md`; their reports are in `baselines/bench-*-c/`.

| Set | One plain agent (mean of 10) | Ten plain agents together | Skill, triage (v14), three runs | Skill v14, the three runs together |
|---|---|---|---|---|
| `bench-ledger-c` | 0.3 / 3 | 2 / 3 | 1, 1, 0 / 3 | 1 / 3 |
| `bench-lnbits-c` | 1.0 / 3 | 2 / 3 | 0, 1, 0 / 3 | 1 / 3 |
| `bench-hyperswitch-c` | 0.1 / 3 | 1 / 3 | 2, 2, 1 / 3 | 2 / 3 |
| **Total** | **1.4 / 9** | **5 / 9** | **3, 4, 1 / 9 (mean 2.7)** | **4 / 9** |

The ten plain agents cost about 2.4 M tokens per set in all, as recorded by the runner, about what one triage costs (2.0 to 3.9 M). **At that cost the plain agents together found as many planted defects as the skill's triage found on the `-b` sets (3 to 5 of 9)**: the skill's gain over one plain agent comes from running many searches. What it adds on top is checked evidence, merged findings, the decision page and the owners. Counted with `score.py` on the concatenated reports. The v14 columns are three runs per set (2026-11-27/28): all nine ended at 0 gate errors on their own (2.3 to 3.3 M subagent tokens, 61 to 76 agent-minutes, 16 to 24 agents each; two used `close_dossier.py --all`). The skill beats one plain agent (2.7 against 1.4 of 9 per run) and beat the ten plain agents on the largest code base (hyperswitch, 2 of 3 in two runs out of three), but over the three sets ten plain agents at about 2.4 M per set found more (5 of 9) than three skill runs at about 9 M per set (4 of 9).

**Precision, blind** (first wave): every risk row of each v14 README and the distinct risks of the ten plain reports (merged by mechanism and place, then a random 40 when more) were rewritten in one neutral form, shuffled together, and judged against the code by two agents that did not know the source (`real` / `not-real` / `unsure`); only the counts were read.

| Set | Skill: real / judged | Ten plain agents: real / judged | Distinct plain risks |
|---|---|---|---|
| `bench-ledger-c` | 5 / 16 (31 %) | 14 / 38 (37 %) | 49 |
| `bench-lnbits-c` | 9 / 11 (82 %) | 29 / 37 (78 %) | 73 |
| `bench-hyperswitch-c` | 5 / 9 (56 %) | 11 / 36 (31 %) | 55 |
| **Total** | **19 / 36 (53 %)** | **54 / 111 (49 %)** | 177 |

The three v14 READMEs held 43 risk rows (19, 13 and 11), against 177 distinct risks for the ten plain agents.

`unsure` verdicts are left out (7 skill, 9 plain). The judges differ in severity from set to set (lnbits was judged leniently for both sources), so compare columns within a row. A second judge on the ledger items agreed on 51 of 59 verdicts and gave 41 % against 32 %: a difference of a few verdicts moves these figures by ten points. **Reading**: at a comparable cost the ten plain agents report about four times more distinct risks than the skill, with the same share of real ones (about half), and find more planted defects (5 against 3 of 9). In this wave the skill's orchestration bought no detection and no precision; what it still brings is a deduplicated, cited and verified deliverable with a decision page.

### Version 15: acceptance bar, written before its runs

Version 15 replaces the hunts, logic readers and two sweeps by ten readers over the whole system (the plain agents' prompt, unchanged) and one merge into `sweep.md`; verification, gate and closing step are unchanged. It is chosen from the curve of the ten plain reports on the `-c` sets: the mean number of planted defects found by k of them together is 1.4, 2.1, 2.7, 3.1, 3.6, 3.9, 4.3, 4.6, 4.8 and 5.0 for k = 1 … 10 (every subset averaged; counts only), still rising at ten. Version 15 is kept only if, on three triage runs per `-c` set:
- planted defects found in the delivered dossier (README, `sweep.md`, `shared.md`, domains; never the reader files): at least 4.5 of 9 on average;
- blind precision of its risk rows (two judges, same protocol as above) not below the ten plain agents';
- at most about 4 M subagent tokens per run, and every run delivered at 0 gate errors without help;
- product discovery: section 3 of the README holds at least ten business rules, each with a verified citation, and the diagrams the gate requires.

### Version 15, first run per `-c` set (2026-11-28): bar not met

| Set | Dossier | The ten readers' files | Readers who found one | Rules linked to code (section 3) | Subagent tokens |
|---|---|---|---|---|---|
| `bench-ledger-c` | 0 / 3 | 0 / 3 | 0 of 10 | 25 of 25 | 4.2 M |
| `bench-lnbits-c` | 1 / 3 | 1 / 3 | 6 of 10, all the same defect | 29 of 29 | 4.1 M |
| `bench-hyperswitch-c` | 0 / 3 | 0 / 3 | 0 of 10 | 21 of 21 | 4.6 M |
| **Total** | **1 / 9** | **1 / 9** | | | |

All three delivered at 0 gate errors on their own; the merge lost nothing (dossier = readers). But the ten readers found far less than the ten plain agents (1 against 5 of 9), one by one (6 hits in 30 reader reports against 14 in 30 plain reports) and above all in diversity (the lnbits readers all found the same defect). The likely cause is the brief, not the number: the orchestrator gave every reader the same Phase 0 description and a risk focus extended with domain hints, so the ten looked at the same places; the plain agents had a short generic line. Not tested yet. The product-discovery criterion was met (21 to 29 business rules, each linked to its code); the recall and cost criteria were not.

### Version 16: version 14's search plus two discovery readers

Version 16 keeps the search passes measured on nine version-14 runs (three hunts, two logic readers, two sweeps: 2.7 of 9 on average, better than ten plain agents on the largest code base) and adds two discovery readers in parallel (`templates/explain-product-brief.md`, `templates/explain-system-brief.md`), new in this version: one for the product (actors, journeys, business rules each with the line that enforces it, notifications, glossary), one for the system and its operations (components, flows, states, jobs, configuration, failures, runbook). README section 3 is the business-rules-to-code table version 15 introduced, copied from the product reader's table. Its detection is expected to be version 14's; one control run checks that it delivers on its own and that the rule table is filled.

Control run, `bench-ledger-c`, triage (2026-11-28): delivered at 0 gate errors on its own (35 warnings: technical words in product text, absolute claims); 0 of 3 planted defects (version 14 on this set: 1, 1, 0); README section 1 holds 25 glossary terms, section 2 17 actors, section 3 **24 business rules with 33 code citations**, section 8 a 16-row runbook; 3.98 M subagent tokens, about 80 agent-minutes, 24 agents (version 14: 2.3 to 3.3 M; the discovery readers add about 1 M, not 0.5 M as estimated).

### Development sets (used for tuning)

| Set | Plain agent | v10 triage | v10 full | v11 triage | v12 search passes only |
|---|---|---|---|---|---|
| `bench-ledger-a` | 1 / 3 | 1 / 3 | 2 / 3 | 1 / 3 | 3 / 3 |
| `bench-lnbits-a` | 1 / 3 | 1 / 3 | 1 / 3 | 1 / 3 | 1 / 3 |
| `bench-hyperswitch-a` | 1 / 3 | 1 / 3 | 1 / 3 | 0 / 3 | 1 / 3 |
| **Total** | **3 / 9** | **3 / 9** | **4 / 9** | **2 / 9** | **5 / 9** |

"v12 search passes only" scores the files of the three open hunts and the two logic readings before any sweep, verification or consolidation (≈ 0.85 M tokens per set); the full v12 pipeline was then run on the held-out sets above.

What changed between versions, and why:
- **v10** added the open hunt (one plain agent inside the method). On `ledger-a` in full mode it found a defect no other pass found.
- **v11** added two line-by-line readers of the deciding functions, each choosing what to read: no gain. They read the right files but not the right functions (one read only the bottom of the file holding the defect).
- **v12** gives the readers a mechanical reading list (`scripts/rank_functions.py`, functions ranked by the words of their name, body and path) and one analysis row per function, runs three hunts on three slices of the system instead of one, and forbids "refuting" a candidate with a protection that does not cover its cited line: in a v11 run a true defect was found by the hunt and then lost that way.

### What is still missed

- **Large code bases**: on hyperswitch (≈ 260 k lines in one crate) every method found at most one defect in three, and two defects of the development set were never found by any run. A defect in a query helper of the data-access layer is ranked in the hundreds by the reading list.
- **Variance**: two runs of the same version on the same set differ by one defect in three; the totals above come from one run per cell.
- **Not measured on the public held-out sets**: full mode v12 (it costs about twice a triage). On the development sets the v10 full mode found 4 of 9, against 3 of 9 for the v10 triage.

## Private code bases

The skill was also tuned and measured on three private code bases of its author (a NestJS payment platform, a legacy PHP marketplace back end, a Laravel service with seeded defects). Their dossiers and expected files hold findings about live systems, so they are kept out of this repository (`evals/private/`, git-ignored). Each run audited a local clone at the reference commit:

| System | v2 full | v3 full | v9 triage | v12 triage | v12 full |
|---|---|---|---|---|---|
| Payment platform (NestJS), 10 known issues | 9 / 10 | 8 / 10 | 7 / 10 | **8 / 10** | not delivered (see below) |
| Legacy back end (PHP), 2 known facts | — | 2 / 2 | 0 / 2 | **1 / 2** | **1 / 2** (the other one) |

The v12 full run on the payment platform is not counted: one of its agents read four files from the original checkout instead of the audited clone (through a code index registered for that path), and its verification loop had not converged after four rounds (12 errors left, ≈ 7.3 M tokens). Its unfinished dossier held all ten known issues; that number proves nothing. Two rules came out of it: every brief now forbids reading outside the Snapshot's paths, and re-check rounds stop at three (a third-round failure becomes a question, never a rewrite).

Costs of the v12 private runs: triage 3.0 M (payment platform) and 4.1 M (legacy back end); full 7.1 M on the legacy back end.

Version 13 private runs: payment platform, full: 8 of 10 (6.9 M tokens, 169 agent-minutes, 39 agents; 225 of 1 180 citations failed their first check); legacy back end, triage: 0 of 2. Three of the five version-13 runs (`bench-ledger-b`, these two) stopped with cited lines edited after their last re-check round and were closed by hand: version 14 adds `scripts/close_dossier.py` for that.

## Evidence and impacts of the version-12 and -13 runs

| Run | Citations checked | Failed before fixes | Impacts left as a data request |
|---|---|---|---|
| `bench-ledger-b`, triage | 298 | 51 (17 %) | all |
| `bench-lnbits-b`, triage | 323 | 60 (19 %) | all |
| `bench-hyperswitch-b`, triage | 155 | 24 (15 %) | all |
| `bench-ledger-b`, triage, v13 | 306 | 67 (22 %) | all |
| `bench-lnbits-b`, triage, v13 | 368 | 44 (12 %) | all |
| `bench-hyperswitch-b`, triage, v13 | 177 | 36 (20 %) | all |
| payment platform, triage | 235 | 52 (22 %) | all |
| legacy back end, triage | 437 | 88 (20 %) | all |
| legacy back end, full | 1 069 | 223 (21 %) | all |

No impact in any dossier is a number: a code-only audit cannot count occurrences, so every impact points to a data request, and each states the exposure the code bounds (one full payout per occurrence, every API user…). The decider can rank by exposure, not by money, until the data requests run; each dossier says so above its decision table.

## Known limits of the method

- The gate checks that every citation has a verdict and that the verdict tables are complete and agree with the page, not who wrote a verdict.
- A verdict is keyed on the cited range and the claim's whole line, not on the commit: re-auditing a new commit needs fresh sheets.
- The gate checks citations, not sentences without one: an uncited claim in prose passes.
- The reading list is lexical: a deciding function with an unusual name ranks low.

## Test logs

Last run, 2026-12-01, on the working tree of version 16:
- Python 3.15.2 (Windows): `python -m unittest discover -s scripts/tests` → `Ran 176 tests … OK`; `python -m unittest discover -s evals/tests` → `Ran 13 tests … OK`.
- Python 3.8 (`python:3.8-slim`, Docker): the same two commands → `Ran 176 tests … OK` and `Ran 13 tests … OK`.
