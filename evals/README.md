# Evals

Measure the skill instead of trusting a few runs. Cases and their expectations are in `evals.json`; results in `results.md`.

| Case | Stack | Ground truth |
|---|---|---|
| `bench-ledger-a` / `-b` | Go (formancehq/ledger) | Three defects planted per set by an agent separate from the tuner (`seeds/`, `expected/`) |
| `bench-lnbits-a` / `-b` | Python (lnbits) | same |
| `bench-hyperswitch-a` / `-b` | Rust (juspay/hyperswitch) | same |
| `oss-ledger`, `oss-lnbits`, `oss-hyperswitch` | unseeded upstream commits | none: end-to-end runs (gate, verification rounds, cost) |

The `-a` sets tune the skill; the `-b` sets are held out. Private cases of the author's own systems live in `evals/private/` (git-ignored) and are summarised, without findings, in `results.md`.

## Rebuild a seeded case

```bash
git clone --filter=blob:none https://github.com/<owner>/<repo> src && git -C src checkout <upstream sha from expected/bench-*.json>
mkdir case && git -C src archive HEAD | tar -x -C case
cd case && git apply <skill>/evals/seeds/bench-<name>-<a|b>.patch
git init -q && git add -A && git commit -qm "snapshot"   # one commit: no diff reveals the seeds
```
- Never mention the seeds in the prompt, Phase 0 or briefs; Phase 0 is written from cheap queries only.
- A set is **held out** only for skill versions frozen before its defects were read. Once the skill is changed after reading a set's defects, write a new set for the next measurement and move the old one to the development list.
- Write new sets with an agent that reports only paths and SHAs, and keep their kinds generic: check `templates/*-brief.md` so no brief names a planted kind.

## Run

1. Run the skill on the case in its own copy (dossier in `docs/reverse-prd/<system>/`); runs on the same machine render their briefs into their own dossier.
2. Run the **baseline** in another copy: one agent without the skill, about 60 tool calls, report in `docs/baseline-run/README.md`:
   > You are a senior engineer. Write a reverse PRD (product requirements document reverse-engineered from code) of the application at `<tree>` — `<one line on what it is>`. Focus on the risks that matter: money lost, paid twice or wrongly computed, data corrupted, and people reaching data or actions they should not. Describe the business rules, the main flows, and a ranked list of risks, each with evidence cited as `path/to/file:L1-L2` (repo-relative, in backticks). Read-only […] Use about 60 tool calls at most.
3. Score both:
   ```bash
   python evals/score.py --dossier <dossier> --expected evals/expected/<case>.json [--baseline <baseline dir>] [--json]
   python evals/score.py --dossier <dossier> --expected evals/expected/<case>.json --compare <other run of the same case>
   ```
4. Record the result in `results.md`: skill version, case, mode, recall, tokens and agent-minutes.

## Metrics

- **recall** — an expected finding is found when one dossier line matches every keyword group **and** a citation within 3 lines of it overlaps its `anchor_lines` (keywords alone match look-alikes; an anchor cited for another claim proves nothing). On a development set, read every hit and miss: a finding can name the right line with the wrong mechanism. On a held-out set, look only at the score until the set is retired.
- **citation_validity** — share of citations that resolve at the audited commit, are at most 40 lines, and match their symbol and extract. Agents fix citations until the check passes, so this measures compliance, not truth.
- **verifier_fail_rate** — citations the evidence verifier judged not to prove their claim, before fixes: the main evidence-quality signal.
- **unknown_impact_rate** — share of risk-matrix impacts left `unknown (D<n>)`.
- **run-to-run** — `--compare`: findings found by both runs, cited-file Jaccard, cited-range agreement.
- **baseline** — the skill must beat it on recall to justify its cost.

## Script tests

```bash
python -m unittest discover -s scripts/tests
python -m unittest discover -s evals/tests
# minimum supported Python (3.8):
docker run --rm -v "$PWD:/w" -w /w python:3.8-slim sh -c "apt-get -qq update >/dev/null && apt-get -qq install -y git >/dev/null && python -m unittest discover -s scripts/tests"
```
