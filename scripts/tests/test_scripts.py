"""Tests for check_dossier.py and diff_domains.py on a throwaway git repo.

Run: python -m unittest discover -s scripts/tests
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

CODE = "\n".join(
    ["<?php", "class PayoutService", "{"]
    + ["    // filler line %d" % i for i in range(4, 20)]
    + ["    public function payout($amount)", "    {",
       "        if ($amount <= 0) {", "            throw new \\InvalidArgumentException('Invalid amount');",
       "        }", "        return $this->stripe->createPayout($amount);", "    }"]
    + ["    // tail line %d" % i for i in range(27, 70)]
    + ["}"]
) + "\n"

DOMAIN = """# 01 — Payouts (P0)

_Snapshot: app @ {sha} · Budget tier: M · Pass: 1_

## Summary
Sellers are paid out. Main risk: a seller could be paid twice; impact unknown.

## Entities & state machines
\x60\x60\x60mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Paid : payout sent
\x60\x60\x60

## Actors & permissions
| Actor | Can do | Enforced by | Evidence |
|---|---|---|---|
| Worker | pay out | nothing | [Code: src/PayoutService.php:20-26 PayoutService::payout] |

## Critical flows
The amount is checked before the payout [Code: src/PayoutService.php:22-24 payout]
\x60\x60\x60php
        if ($amount <= 0) {
            throw new \\InvalidArgumentException('Invalid amount');
        }
\x60\x60\x60

\x60\x60\x60mermaid
sequenceDiagram
    participant W as Worker
    participant S as Stripe
    W->>S: create payout
\x60\x60\x60

## Business rules
| ID | Business formulation | Exact rule (thresholds, formulas, delays, values) | Dependencies | Source of truth | Code evidence | Integration evidence | Confidence & risk |
|---|---|---|---|---|---|---|---|
| R01.1 | A payout needs a positive amount | amount > 0 | none | input | [Code: PayoutService.php:22-24] | none | [Inferred from code (untested)] |

## Glossary terms
| Business term | Exposed as | Name in code / data | Definition (one sentence) |
|---|---|---|---|
| Payout | n/a | payout | Money sent to a seller. |

## Invariants (P0/P1)
| Invariant | Verdict | Mechanism | Evidence |
|---|---|---|---|
| I1 Double processing | ABSENT | none | [Code: src/PayoutService.php:25] |
| I2 Forbidden negative/zero | PROTECTED | check | [Code: src/PayoutService.php:22] |
| I3 Record ↔ audit log | ABSENT | none | [Search: audit in src → 0 hits] |
| I4 Cross-system divergence | ABSENT | none | [Search: reconcile in src → 0 hits] |
| I5 Orphans without FK | ABSENT | none | [Search: foreign in src → 0 hits] |

## Failure modes (P0)
1. Concurrency & double call: none.
2. Timeouts & orphan states: none.
3. Partial failure & async resilience: none.
4. Configuration & hidden flags: none.
5. Chaos scenario (lock / cache expiry): none.

## Operations
Nothing.

## Technical debt & gray areas
{questions}

## Exit contract
- **Status**: \x60[DOMAIN STATUS: {status}]\x60 — test.
- **Budget used**: \x60tier M · 10/35 exploration calls · 1/7 files in depth\x60
- **Key code evidence** (1–2): \x60[Code: src/PayoutService.php:25] — payout call\x60
- **Integration**:
  - C01.1 · staging · admin · pay out · expected: paid · side effects: payout · result: {result}
- **Diagrams**: 2 (1 state, 1 sequence)
- **Blocking questions**: {blocking}
- **Top risks**: double payout.
- **Continuation** (PARTIAL): none
"""

README = """# Reverse-PRD — sys

_Verification level: code only_

## Decisions to take
No risk below has been reproduced.

**Top three**: a seller paid twice (per occurrence: one payout; the product owner decides).

### How far to trust this
Code only. {checked} citations checked by a verifier, 0 failed before fixes. Not read: the ledger. Cost: triage, 0.2 M tokens.
- **What this tool misses**: "{misses}"

### Product decisions
| # | Risk or decision (business words) | Options | Default if nobody decides | Impact (amount, count, or \x60unknown (D<n>)\x60) | Owner |
|---|---|---|---|---|---|
{decision_rows}

### Engineering checks
| # | Question | Answer from | Owner | Estimate | Blocks |
|---|---|---|---|---|---|
{eng_rows}

> **How to read this dossier**: \x60[Gray area / To validate]\x60 = not proven, with a question.

# Part I — Product
## 0. Executive summary & risk matrix
{summary}

| Rank | Domain | Risk (business words) | IDs (R / I / S / Q / K) | Likelihood | Confidence | Who is affected | Impact (amount, count, or \x60unknown (D<n>)\x60) | Recommended action |
|---|---|---|---|---|---|---|---|---|
| 1 | 01 | Seller paid twice | R01.1, I1 | possible | Inferred | sellers | unknown (D1) | never pay twice |

**Coverage**
| Domain | Priority | Status | Passes | File |
|---|---|---|---|---|
| 01 Payouts | P0 | {status} | 1 | domains/01-payouts.md |

## 1. Glossary
Payout: money sent to a seller.
## 2. Actors, journeys & notifications
Worker pays out.
## 3. Business rules
| ID | Domain | Business formulation | Exact rule in business terms (thresholds, delays, amounts) | Code | Confidence & risk |
|---|---|---|---|---|---|
| R01.1 | 01 | A payout needs a positive amount | the amount is above zero | \x60src/PayoutService.php:22-24\x60 | Inferred from code |
# Part II — Engineering
## 4. Boundaries
\x60\x60\x60mermaid
flowchart LR
  Seller["Seller"] -->|asks| Worker["Payout worker"]
  Worker -->|pays| Bank["Bank API"]
  Worker -->|writes| Ledger[("Ledger")]
\x60\x60\x60
Sources:
- \x60src/PayoutService.php:25\x60 (worker to bank)
- \x60src/PayoutService.php:22-24\x60 (amount check before the write)

**Deployment**: none described in the repos.

**Data model**:
\x60\x60\x60mermaid
erDiagram
  SELLER ||--o{ PAYOUT : receives
\x60\x60\x60
Sources: \x60src/PayoutService.php:22-24\x60 (the payout record).
## 5. Model
\x60\x60\x60mermaid
sequenceDiagram
  Worker->>Bank: payout
\x60\x60\x60
Sources: \x60src/PayoutService.php:25\x60 (the payout call).

\x60\x60\x60mermaid
stateDiagram-v2
  [*] --> Paid : payout sent
\x60\x60\x60
Sources: \x60src/PayoutService.php:25\x60 (the payout call).
## 6. Invariants
I1 absent.
# Part III — Operations & support
## 7. Automations
none.
## 8. Runbook
none.
## 9. Debt
none.
## Data requests
| ID | What to count or sum | Read-only query or source | Run by | Approver |
|---|---|---|---|---|
| D1 | Payouts sent twice | count payouts per wallet per day > 1, on a read replica | finance analyst | finance PO |
"""


VERIFY_HEAD = "| # in sheet | Verdict | Claim | Problem | Fix | Outcome |\n|---|---|---|---|---|---|\n"
VERIFY_PASS = VERIFY_HEAD + "| 1 | pass | | | | |\n| 2 | pass | | | | |\n| 3 | pass | | | | |\n"


def misses_quote() -> str:
    tpl = (SCRIPTS.parent / "templates" / "dossier.md").read_text(encoding="utf-8")
    return re.sub(r"\s+", " ", re.search(r"\*\*What this tool misses\*\*[^\"]*\"([^\"]+)\"", tpl).group(1)).strip()


def fill(template: str, **values) -> str:
    values.setdefault("misses", misses_quote())
    for k, v in values.items():
        template = template.replace("{" + k + "}", v)
    return template


def run(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8")


class DossierFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "app"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "PayoutService.php").write_text(CODE, encoding="utf-8")
        (self.repo / "src" / "Other.php").write_text("<?php\n// other\n", encoding="utf-8")
        self.git("init", "-q")
        self.commit("init")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.dossier = self.repo / "docs" / "reverse-prd" / "sys"
        (self.dossier / "domains").mkdir(parents=True)
        (self.dossier / "phase0.md").write_text(
            "# Phase 0\n\n| Repo | Path | Branch | Commit SHA | Uncommitted changes | Audit target |\n"
            "|---|---|---|---|---|---|\n"
            f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |\n\n"
            "| # | Slug | Domain | Priority | Why | Entry points / search leads | Owns (boundary) | Size signals | Budget tier |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
            "| 01 | payouts | Payouts | P0 | money | \x60src/PayoutService.php\x60 | payouts | 1 | M |\n",
            encoding="utf-8")
        for name in ("hunt-A", "hunt-B", "hunt-C", "logic-A", "logic-B"):  # the search passes of Step 2b found nothing
            (self.dossier / f"{name}.md").write_text(f"# {name}\n\nNo candidate.\n", encoding="utf-8")
        for name, titles in (("explain-product", ("Actors", "Journeys", "Business rules", "Glossary")),
                             ("explain-system", ("Components and stores", "Main flows", "Jobs and schedules", "Runbook"))):
            (self.dossier / f"{name}.md").write_text(  # the discovery readers of Step 2b
                f"# {name}\n\n" + "".join(f"## {t}\nSee \x60src/PayoutService.php:22-24\x60.\n\n" for t in titles), encoding="utf-8")
        self.write(status="COVERED (code only)")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args):
        out = run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args])
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def write(self, status="COVERED (code only)", questions="No open question.", blocking="none",
              result="pending", decision_rows="| R01.1 | Seller paid twice | accept · fix now (S, 2 engineer-days) | stays | unknown (D1) | PM |",
              summary="Sellers are paid.", domain_extra="", eng_rows="| — | none | | | | |", verify_readme=True):
        (self.dossier / "domains" / "01-payouts.md").write_text(
            fill(DOMAIN, sha=self.sha, status=status, questions=questions, blocking=blocking, result=result)
            + domain_extra, encoding="utf-8")
        readme = fill(README, status=status, decision_rows=decision_rows, summary=summary, eng_rows=eng_rows)
        (self.dossier / "README.md").write_text(readme, encoding="utf-8")
        checks = self.dossier / ".checks"
        shutil.rmtree(checks, ignore_errors=True)
        self.check("--extract-dir", ".checks")  # the sheet the verifier reads
        sheet = checks / "01-payouts.citations.md"
        self.n = len(re.findall(r"^## \d+\. ", sheet.read_text(encoding="utf-8"), re.M)) if sheet.is_file() else 0
        (checks / "01-payouts.verify.md").write_text(self.vrows(), encoding="utf-8")
        total, self.rn = self.n, 0
        rsheet = checks / "README.citations.md"
        if rsheet.is_file() and verify_readme:  # the README's own citations (the diagrams' sources) need their verdicts too
            k = len(re.findall(r"^## \d+\. ", rsheet.read_text(encoding="utf-8"), re.M))
            (checks / "README.verify.md").write_text(
                VERIFY_HEAD + "".join(f"| {i} | pass | | | | |\n" for i in range(1, k + 1)), encoding="utf-8")
            total += k
            self.rn = k
        self.total = total
        (self.dossier / "README.md").write_text(readme.replace("{checked}", str(total)), encoding="utf-8")

    def vrows(self, rows=None) -> str:
        """A verifier table with one row per sheet entry: pass, except the rows given."""
        rows = rows or {}
        return VERIFY_HEAD + "".join(rows.get(i, f"| {i} | pass | | | | |") + "\n" for i in range(1, self.n + 1))

    def check(self, *extra):
        out = run([sys.executable, str(SCRIPTS / "check_dossier.py"), str(self.dossier), "--json", *extra])
        data = json.loads(out.stdout)
        return data

    def errors(self, data, check=None):
        return [i for i in data["items"] if i["level"] == "ERROR" and (check is None or i["check"] == check)]

    def warnings(self, data, check):
        return [i for i in data["items"] if i["level"] == "WARN" and i["check"] == check]


class CheckDossierTests(DossierFixture):
    def test_design_doc_with_a_template_placeholder_left_is_an_error(self):
        self.write()
        design = self.dossier / "design"
        design.mkdir()
        doc = design / "01-payouts.md"
        doc.write_text('# Design Doc — 01 Payouts\n\n_Source: {{markdown link "domain file" to \x60../domains/01-payouts.md\x60}}_\n',
                       encoding="utf-8")
        errs = [e for e in self.errors(self.check(), "structure") if e["file"].startswith("design")]
        self.assertEqual([(e["line"], "placeholder" in e["msg"]) for e in errs], [(3, True)], errs)
        doc.write_text("# Design Doc — 01 Payouts\n\n_Source: [domain file](../domains/01-payouts.md)_\n", encoding="utf-8")
        errs = [e for e in self.errors(self.check(), "structure") if e["file"].startswith("design")]
        self.assertEqual(errs, [])

    def test_valid_dossier_has_no_error(self):
        data = self.check()
        self.assertEqual(self.errors(data), [], data["items"])
        for check in ("business-text", "decisions", "diagrams"):  # the demoted checks raise nothing on a valid dossier
            self.assertEqual(self.warnings(data, check), [], check)
        self.assertEqual(data["domains"][0]["computed"], "COVERED (code only)")
        self.assertEqual(data["citations"]["total"], data["citations"]["valid"])

    def test_bare_unique_file_name_is_resolved(self):
        data = self.check()
        self.assertGreaterEqual(data["citations"].get("bare_name", 0), 1)

    def test_citation_wider_than_40_lines_is_an_error(self):
        self.write(domain_extra="\nWide [Code: src/PayoutService.php:1-45]\n")
        errs = self.errors(self.check(), "citation")
        self.assertTrue(any("45 lines" in e["msg"] for e in errs), errs)

    def test_citation_past_end_of_file_or_missing_file(self):
        self.write(domain_extra="\nA [Code: src/PayoutService.php:200-201]\nB [Code: src/Missing.php:1]\n")
        msgs = [e["msg"] for e in self.errors(self.check(), "citation")]
        self.assertTrue(any("only" in m and "lines" in m for m in msgs), msgs)
        self.assertTrue(any("not found" in m for m in msgs), msgs)

    def test_ambiguous_bare_name_is_an_error(self):
        (self.repo / "lib").mkdir()
        (self.repo / "lib" / "PayoutService.php").write_text(CODE, encoding="utf-8")
        self.commit("dup")
        self.sha = self.git("rev-parse", "HEAD").strip()
        p0 = self.dossier / "phase0.md"
        lines = p0.read_text(encoding="utf-8").splitlines()
        lines[4] = f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |"
        p0.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errs = self.errors(self.check(), "citation")
        self.assertTrue(any("2 files match" in e["msg"] for e in errs), errs)

    def test_extract_that_does_not_match_code_is_an_error(self):
        self.write(domain_extra="\nCheck [Code: src/PayoutService.php:22-24]\n\x60\x60\x60php\n$fake = invented();\n$other = alsoInvented();\n\x60\x60\x60\n")
        errs = self.errors(self.check(), "citation")
        self.assertTrue(any("extract does not match" in e["msg"] for e in errs), errs)

    def test_symbol_absent_from_cited_lines_is_an_error_on_p0(self):
        self.write(domain_extra="\nX [Code: src/PayoutService.php:40-45 PayoutService::refund]\n")
        errs = self.errors(self.check(), "citation")
        self.assertTrue(any("'refund'" in e["msg"] for e in errs), errs)

    def test_open_money_path_code_question_makes_status_partial(self):
        q = "- Q01.1 — Is the payout retried? · Owner: dev · Answer from: code · Money path: yes · Blocks: no · Status: open"
        self.write(questions=q)
        data = self.check()
        self.assertEqual(data["domains"][0]["computed"], "PARTIAL")
        self.assertTrue(self.errors(data, "status"))

    def test_deployment_question_keeps_code_only_status(self):
        q = "- Q01.1 — Is the flag on in prod? · Owner: ops · Answer from: deployment · Money path: yes · Blocks: no · Status: open"
        self.write(questions=q)
        data = self.check()
        self.assertEqual(data["domains"][0]["computed"], "COVERED (code only)")
        self.assertEqual(self.errors(data, "status"), [])

    def test_observed_checks_with_rule_evidence_allow_covered(self):
        self.write(status="COVERED", result="observed")
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace(
            "| [Code: PayoutService.php:22-24] | none |",
            "| [Code: PayoutService.php:22-24] | [Integration: /payout · admin · P1 · 400 on amount 0] |"), encoding="utf-8")
        data = self.check()
        self.assertEqual(data["domains"][0]["computed"], "COVERED")
        self.assertEqual(self.errors(data, "status"), [])

    def test_observed_checks_without_rule_evidence_stay_code_only(self):
        self.write(status="COVERED", result="observed")
        data = self.check()
        self.assertEqual(data["domains"][0]["computed"], "COVERED (code only)")
        self.assertTrue(self.errors(data, "status"))

    def test_blocking_question_must_be_in_contract_and_decisions(self):
        q = "- Q01.1 — Who pays fees? · Owner: PM · Answer from: business · Money path: yes · Blocks: yes · Status: open"
        self.write(questions=q)
        errs = self.errors(self.check())
        self.assertTrue(any(e["check"] == "questions" and "Q01.1" in e["msg"] for e in errs), errs)
        self.assertTrue(any(e["check"] == "decisions" and "Q01.1" in e["msg"] for e in errs), errs)
        self.write(questions=q, blocking="Q01.1",
                   decision_rows="| Q01.1 | Who pays fees? | accept · fix now (M) | sellers pay | 3 sellers | PM |\n| R01.1 | Seller paid twice | accept · fix now (S) | stays | unknown (D1) | PM |")
        self.assertEqual(self.errors(self.check()), [])

    def test_question_without_required_fields_is_an_error(self):
        self.write(questions="- Q01.1 — Something unclear")
        self.assertTrue(self.errors(self.check(), "questions"))

    def test_sensitive_data_is_reported_but_placeholders_are_not(self):
        real_email = "jane.doe" + "@" + "shop.fr"
        self.write(domain_extra=f"\nContact {real_email}, key sk_live_abcdefghijklmnop, demo user@example.com\n")
        errs = self.errors(self.check(), "sensitive")
        kinds = " ".join(e["msg"] for e in errs)
        self.assertIn("email", kinds)
        self.assertIn("stripe-key", kinds)
        self.assertEqual(len([e for e in errs if "email" in e["msg"]]), 1)

    def test_mermaid_bad_state_id_is_an_error(self):
        self.write(domain_extra="\n\x60\x60\x60mermaid\nstateDiagram-v2\n    Pending --> Paid-Out : done\n\x60\x60\x60\n")
        self.assertTrue(self.errors(self.check(), "mermaid"))

    def test_code_words_in_part_one_are_errors(self):
        self.write(summary="The \x60expectedRevision\x60 flag and \x60CRONJOB=true\x60 disable checks; see payoutService too.")
        errs = self.errors(self.check(), "business-text")  # identifiers stay errors after the v14 demotions
        for term in ("expectedRevision", "CRONJOB=true", "payoutService"):
            self.assertTrue(any(term in e["msg"] for e in errs), (term, errs))

    def test_unknown_invariant_variants_keep_partial(self):
        for cell in ("**UNKNOWN**", "UNKNOWN (writer not read)", "\x60UNKNOWN\x60"):
            self.write()
            p = self.dossier / "domains" / "01-payouts.md"
            p.write_text(p.read_text(encoding="utf-8").replace(
                "| I3 Record ↔ audit log | ABSENT |", f"| I3 Record ↔ audit log | {cell} |"), encoding="utf-8")
            self.assertEqual(self.check()["domains"][0]["computed"], "PARTIAL", cell)

    def test_ids_match_exactly(self):
        q = "- Q01.1 — Who pays fees? · Owner: PM · Answer from: business · Money path: yes · Blocks: yes · Status: open"
        self.write(questions=q, blocking="Q01.10",
                   decision_rows="| Q01.10 | other | accept | stays | 2 sellers | PM |")
        errs = self.errors(self.check())
        self.assertTrue(any(e["check"] == "questions" and "Q01.1 " in e["msg"] for e in errs), errs)
        self.assertTrue(any(e["check"] == "decisions" and "Q01.1 " in e["msg"] for e in errs), errs)

    def test_domain_filter_accepts_one_digit_and_reports_no_match(self):
        self.assertEqual(self.check("--domain", "1")["domains"][0]["file"], "01-payouts.md")
        self.assertTrue(self.errors(self.check("--domain", "7"), "usage"))

    def test_cap_must_match_declared_tier(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace("tier M · 10/35", "tier S · 10/35"), encoding="utf-8")
        self.assertTrue(any("tier S" in e["msg"] for e in self.errors(self.check(), "budget")))

    def test_accented_file_names_resolve(self):
        (self.repo / "src" / "Paiement-\u00e9.php").write_text("<?php\n// a\n// b\n", encoding="utf-8")
        self.commit("accent")
        self.sha = self.git("rev-parse", "HEAD").strip()
        p0 = self.dossier / "phase0.md"
        lines = p0.read_text(encoding="utf-8").splitlines()
        lines[4] = f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |"
        p0.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.write(domain_extra="\nA [Code: src/Paiement-\u00e9.php:2-3]\n")
        self.assertEqual(self.errors(self.check(), "citation"), [])

    def test_code_answerable_blocking_question_is_an_engineering_check_and_blocks_delivery(self):
        q = "- Q01.1 — Is the payout locked? · Owner: dev · Answer from: code · Money path: no · Blocks: yes · Status: open"
        self.write(questions=q, blocking="Q01.1",
                   decision_rows="| Q01.1 | Is it locked? | accept | stays | 2 sellers | dev |")
        msgs = [e["msg"] for e in self.errors(self.check(), "decisions")]
        self.assertTrue(any("engineering check" in m for m in msgs), msgs)
        self.assertTrue(any("read the code before delivery" in m for m in msgs), msgs)

    def test_impact_needs_a_number_or_a_data_request(self):
        self.write(decision_rows="| R1 | Seller paid twice | accept | stays | unknown | PM |")
        self.assertTrue(self.errors(self.check(), "impact"))
        self.write(decision_rows="| R1 | Seller paid twice | accept | stays | unknown (D9) | PM |")
        self.assertTrue(any("D9" in e["msg"] for e in self.errors(self.check(), "impact")))

    def test_unknown_impact_should_state_its_exposure(self):
        self.write(decision_rows="| R1 | Seller paid twice | accept | stays | unknown (D1) | PM |")
        data = self.check()
        self.assertFalse(self.errors(data, "impact"))
        self.assertTrue(self.warnings(data, "impact"))
        self.write(decision_rows="| R1 | Seller paid twice | accept | stays | unknown (D1) · per occurrence: one payout | PM |")
        self.assertEqual(len(self.warnings(self.check(), "impact")), len(self.warnings(data, "impact")) - 1)

    def test_risk_matrix_must_be_ranked(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace(
            "| 1 | 01 | Seller paid twice |",
            "| 2 | 01 | Other risk | R01.1 | rare | Inferred | none | 3 orders | fix |\n| 1 | 01 | Seller paid twice |"),
            encoding="utf-8")
        self.assertTrue(any("sorted" in e["msg"] for e in self.errors(self.check(), "risk-matrix")))

    def test_verification_level_is_required_and_honest(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("_Verification level: code only_", ""), encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "verification"))
        r.write_text(r.read_text(encoding="utf-8").replace(
            "# Reverse-PRD — sys", "# Reverse-PRD — sys\n\n_Verification level: observed_"), encoding="utf-8")
        self.assertTrue(any("observed" in e["msg"] for e in self.errors(self.check(), "verification")))

    def test_duplicate_section_number_is_an_error(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("## 5. Model", "## 4. Model"), encoding="utf-8")
        self.assertTrue(any("4." in e["msg"] for e in self.errors(self.check(), "structure")))

    def test_verifier_failures_need_an_outcome_at_delivery(self):
        v = self.dossier / ".checks" / "01-payouts.verify.md"
        v.write_text(self.vrows({1: "| 1 | fail | x | y | z | |"}), encoding="utf-8")
        data = self.check()
        self.assertTrue(self.errors(data, "verifier"))
        self.assertEqual(data["verifier"]["failed"], 1)
        v.write_text(self.vrows({1: "| 1 | fail | x | y | z | fixed |"}), encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "verifier"))  # "fixed" alone does not say what was done
        v.write_text(self.vrows({1: "| 1 | fail | x | y | z | rejected: the guard is at L22-L24 |"}), encoding="utf-8")
        data = self.check()
        self.assertEqual(self.errors(data, "verifier"), [])
        self.assertEqual(data["verifier"]["rejected"], 1)
        self.assertTrue(any("rejected" in e["msg"] for e in self.errors(data, "trust")))  # the overrule is disclosed

    def test_every_sheet_entry_needs_a_verdict_row(self):
        self.check("--extract-dir", ".checks")
        sheet = (self.dossier / ".checks" / "01-payouts.citations.md").read_text(encoding="utf-8")
        n = len(re.findall(r"^## \d+\. ", sheet, re.M))
        rows = "".join(f"| {i} | pass | | | | |\n" for i in range(1, n))  # the last entry is dropped
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(VERIFY_HEAD + rows, encoding="utf-8")
        self.assertTrue(any("have no row" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_verifier_counts_are_derived_and_reconciled(self):
        self.check("--extract-dir", ".checks")
        sheet = (self.dossier / ".checks" / "01-payouts.citations.md").read_text(encoding="utf-8")
        n = len(re.findall(r"^## \d+\. ", sheet, re.M))
        rows = "| 1 | fail | x | y | z | downgraded: now a question |\n" + "".join(f"| {i} | pass | | | | |\n" for i in range(2, n + 1))
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(VERIFY_HEAD + rows + "\nChecked 99 citations · 0 fail\n", encoding="utf-8")
        data = self.check()
        self.assertEqual((data["verifier"]["checked"], data["verifier"]["failed"]), (n + self.rn, 1))
        self.assertTrue(any("counts line says 99" in e["msg"] for e in self.errors(data, "verifier")))

    def test_fixed_outcome_needs_a_changed_claim_line(self):
        self.check("--extract-dir", ".checks")
        sheet = (self.dossier / ".checks" / "01-payouts.citations.md").read_text(encoding="utf-8")
        n = len(re.findall(r"^## \d+\. ", sheet, re.M))
        rows = "| 1 | fail | x | y | z | fixed: narrowed to L22-L24 |\n" + "".join(f"| {i} | pass | | | | |\n" for i in range(2, n + 1))
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(VERIFY_HEAD + rows, encoding="utf-8")
        self.assertTrue(any("unchanged since the sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))
        line_no = int(re.search(r"^## 1\. 01-payouts\.md:(\d+) ", sheet, re.M).group(1))
        p = self.dossier / "domains" / "01-payouts.md"
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        lines[line_no - 1] += " narrowed"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertFalse(any("unchanged since the sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))
        rows = rows.replace("fixed: narrowed to L22-L24", "rejected: the cited lines do hold the check")
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(VERIFY_HEAD + rows, encoding="utf-8")
        p.write_text(text, encoding="utf-8")
        self.assertFalse(any("unchanged since the sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_readme_risk_row_needs_evidence_or_an_id(self):
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8")
        self.assertIn("| R01.1, I1 |", text)
        r.write_text(text.replace("| R01.1, I1 |", "| |"), encoding="utf-8")
        self.assertTrue(any("no evidence and no ID" in e["msg"] for e in self.errors(self.check(), "evidence")))

    def test_changed_citation_needs_a_delta_sheet_and_a_verdict(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nThe call follows the guard [Code: src/PayoutService.php:25 payout]\n",
                     encoding="utf-8")
        self.assertTrue(any("never verified" in e["msg"] for e in self.errors(self.check(), "verifier")))
        self.check("--extract-dir", ".checks")
        delta = self.dossier / ".checks" / "01-payouts.citations-2.md"
        self.assertTrue(delta.is_file())
        self.assertEqual(len(re.findall(r"^## \d+\. ", delta.read_text(encoding="utf-8"), re.M)), 1)  # only the new one
        self.assertTrue(any("delta sheet without" in e["msg"] for e in self.errors(self.check(), "verifier")))
        (self.dossier / ".checks" / "01-payouts.verify-2.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        data = self.check()
        self.assertFalse([e for e in self.errors(data, "verifier") if "never verified" in e["msg"] or "delta" in e["msg"]])
        self.assertEqual(data["verifier"]["checked"], self.total + 1)

    def test_edit_past_the_300th_character_is_seen(self):
        long_claim = "The call follows the guard " + "and keeps the amount unchanged " * 12
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + f"\n{long_claim}[Code: src/PayoutService.php:25 payout]\n", encoding="utf-8")
        self.check("--extract-dir", ".checks")
        (self.dossier / ".checks" / "01-payouts.verify-2.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        self.assertFalse(any("never verified" in e["msg"] for e in self.errors(self.check(), "verifier")))
        p.write_text(p.read_text(encoding="utf-8").replace(long_claim, long_claim + "except on retry "), encoding="utf-8")
        self.assertTrue(any("never verified" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_relative_snapshot_path_is_refused(self):
        phase0 = self.dossier / "phase0.md"
        phase0.write_text(phase0.read_text(encoding="utf-8").replace(self.repo.as_posix(), "app"), encoding="utf-8")
        self.assertTrue(any("absolute path" in e["msg"] for e in self.errors(self.check(), "snapshot")))

    def test_risk_matrix_outside_section_0_is_refused(self):
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8")
        start = text.index("| Rank | Domain |")
        end = text.index("**Coverage**")
        matrix = text[start:end]
        moved = text.replace(matrix, "").replace("# Part I — Product", "## Risk matrix ranked\n\n" + matrix + "\n# Part I — Product")
        r.write_text(moved, encoding="utf-8")
        self.assertTrue(any("section 0 must hold" in e["msg"] for e in self.errors(self.check(), "risk-matrix")))

    def test_part_headings_are_level_one(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("# Part I — Product", "## Part I — Product"), encoding="utf-8")
        self.assertTrue(any("level-1 heading" in e["msg"] for e in self.errors(self.check(), "structure")))

    def test_question_defined_in_sweep_counts_as_defined(self):
        (self.dossier / "sweep.md").write_text(
            "| ID | Candidate risk | Evidence |\n|---|---|---|\n| K1 | double payout | [Code: src/PayoutService.php:25] |\n\n"
            "- Q00.1 — Which pods run it? · Owner: Ops · Answer from: deployment · Money path: yes · Blocks: no · Status: open\n",
            encoding="utf-8")
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("| R01.1, I1 |", "| R01.1, I1, Q00.1 |").replace(
            "| never pay twice |", "| never pay twice (Q00.1 does not block) |"), encoding="utf-8")
        self.assertFalse(any("Q00.1" in e["msg"] and "defines" in e["msg"] for e in self.errors(self.check(), "risk-matrix")))

    def test_gray_area_line_still_needs_a_verdict(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n[Gray area / To validate] Every payout runs as root [Code: src/PayoutService.php:25 payout]\n",
                     encoding="utf-8")
        self.assertTrue(any("never verified" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_claim_cut_by_an_old_sheet_covers_no_longer_line(self):
        long_claim = "The call follows the guard " + "and keeps the amount unchanged " * 12
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + f"\n{long_claim}[Code: src/PayoutService.php:25 payout]\n", encoding="utf-8")
        self.check("--extract-dir", ".checks")
        delta = self.dossier / ".checks" / "01-payouts.citations-2.md"
        text = delta.read_text(encoding="utf-8")
        claim = next(l for l in text.splitlines() if l.startswith("Claim: "))
        delta.write_text(text.replace(claim, claim[:len("Claim: ") + 300]), encoding="utf-8")  # as an old sheet wrote it
        (self.dossier / ".checks" / "01-payouts.verify-2.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        self.assertTrue(any("never verified" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_extensionless_build_files_are_citations(self):
        (self.repo / "Makefile").write_text("build:\n\tgo build ./...\ndeploy:\n\t./deploy.sh\n", encoding="utf-8")
        self.commit("makefile")
        phase0 = self.dossier / "phase0.md"
        phase0.write_text(phase0.read_text(encoding="utf-8").replace(self.sha, self.git("rev-parse", "HEAD").strip()), encoding="utf-8")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.write(domain_extra="\nDeploy runs a script [Code: Makefile:3-4]\nPast the end \x60Makefile:40-41\x60\n")
        data = self.check()
        msgs = [e["msg"] for e in self.errors(data, "citation")]
        self.assertTrue(any("Makefile:40-41" in m for m in msgs), msgs)
        self.assertFalse(any("Makefile:3-4" in m for m in msgs), msgs)

    def test_prose_citation_with_l_numbers_is_refused(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("Worker pays out.", "Worker pays out (PayoutService.php, L20-L26)."),
                     encoding="utf-8")
        self.assertTrue(any("cannot resolve" in e["msg"] for e in self.errors(self.check(), "citation")))

    def test_default_is_the_status_quo_and_the_page_is_finished(self):
        self.write(decision_rows="| R01.1 | Seller paid twice | accept · fix now (S, 2 engineer-days) | fix later | unknown (D1) | PM |")
        self.assertTrue(any("status quo" in e["msg"] for e in self.errors(self.check(), "decisions")))
        self.write()
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("No risk below has been reproduced.",
                                                            "No risk below has been reproduced. This page is final once the check passes."),
                     encoding="utf-8")
        self.assertTrue(any("not finished" in e["msg"] for e in self.errors(self.check(), "structure")))
        r.write_text(r.read_text(encoding="utf-8").replace("> **How to read this dossier**", "> **Notes**"), encoding="utf-8")
        self.assertTrue(any("legend" in e["msg"] for e in self.errors(self.check(), "structure")))

    def test_verify_table_without_its_sheet_is_refused(self):
        (self.dossier / ".checks" / "01-payouts.citations.md").unlink()
        self.assertTrue(any("without its citation sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_verdicts_are_exactly_pass_or_fail_and_pass_rows_are_empty(self):
        v = self.dossier / ".checks" / "01-payouts.verify.md"
        v.write_text(self.vrows({1: "| 1 | ❌ fail | x | y | z | |"}), encoding="utf-8")
        data = self.check()
        self.assertTrue(any("exactly pass or fail" in e["msg"] for e in self.errors(data, "verifier")))
        self.assertEqual(data["verifier"]["failed"], 1)  # counted as a failure, never as a pass
        v.write_text(self.vrows({1: "| 1 | pass | wrong range | | | downgraded: now gray |"}), encoding="utf-8")
        self.assertTrue(any("pass row carries no problem" in e["msg"] for e in self.errors(self.check(), "verifier")))
        v.write_text(self.vrows({1: "| 1 | fail | x | y | z | rejected: the claim is right as written |"}), encoding="utf-8")
        self.assertTrue(any("cites the lines" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_citation_the_gate_cannot_resolve_is_refused(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("Worker pays out.", "Worker pays out (PayoutService.php, lines 20-26)."),
                     encoding="utf-8")
        self.assertTrue(any("cannot resolve" in e["msg"] for e in self.errors(self.check(), "citation")))

    def test_absolute_claim_on_the_decisions_page_is_refused(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("No risk below has been reproduced.",
                                                            "No risk below has been reproduced. Every payout is checked twice."),
                     encoding="utf-8")
        self.assertTrue(any("decisions page" in e["msg"] for e in self.errors(self.check(), "evidence")))

    def test_code_vocabulary_in_product_text_is_a_warning_unless_the_glossary_defines_it(self):
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8")
        r.write_text(text.replace("Worker pays out.", "Worker pays out from the queue."), encoding="utf-8")
        data = self.check()  # a vocabulary word is a warning: the reviewer judges it, the gate does not block on it
        self.assertTrue(any("'queue'" in e["msg"] for e in self.warnings(data, "business-text")))
        self.assertFalse(any("'queue'" in e["msg"] for e in self.errors(data, "business-text")))
        r.write_text(text.replace("Worker pays out.", "Worker pays out from the queue.").replace(
            "## 1. Glossary\nPayout: money sent to a seller.",
            "## 1. Glossary\n| Business term | Name in code / data | Definition |\n|---|---|---|\n"
            "| Payout | payout | Money sent to a seller. |\n| Queue | jobs | The waiting line of payouts to send. |"), encoding="utf-8")
        self.assertFalse(any("'queue'" in e["msg"] for e in self.warnings(self.check(), "business-text")))

    def test_question_on_a_matrix_row_is_an_engineering_check_or_does_not_block(self):
        q = "- Q01.2 — Which pods run it? · Owner: Ops · Answer from: deployment · Money path: yes · Blocks: no · Status: open"
        self.write(questions=q)
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8").replace("| never pay twice |", "| never pay twice once Q01.2 is answered |")
        r.write_text(text, encoding="utf-8")
        self.assertTrue(any("waits for Q01.2" in e["msg"] for e in self.errors(self.check(), "decisions")))
        r.write_text(text.replace("once Q01.2 is answered", "(Q01.2 does not block)"), encoding="utf-8")
        self.assertFalse(any("Q01.2" in e["msg"] for e in self.errors(self.check(), "decisions")))

    def test_trust_block_states_the_cost(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace(" Cost: triage, 0.2 M tokens.", ""), encoding="utf-8")
        self.assertTrue(any("cost of this dossier" in e["msg"] for e in self.errors(self.check(), "trust")))

    def test_table_without_verdict_column_is_refused(self):
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(
            "| # in sheet | Claim | Problem | Fix | Outcome |\n|---|---|---|---|---|\n", encoding="utf-8")
        self.assertTrue(any("Verdict column" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_extra_range_with_trailing_symbol_is_checked(self):
        self.write(domain_extra="\nGuard and call [Code: src/PayoutService.php:22-24, 25-25 PayoutService::payout]\n")
        sys.path.insert(0, str(SCRIPTS))
        from dossier_lib import iter_citations, load_dossier
        d = load_dossier(self.dossier)
        cites = list(iter_citations(self.dossier / "domains" / "01-payouts.md", d.repos))
        last = max(c.line for c in cites)
        self.assertEqual([(c.l1, c.l2, c.symbol) for c in cites if c.line == last],
                         [(22, 24, ""), (25, 25, "PayoutService::payout")])
        self.write(domain_extra="\nBad second range [Code: src/PayoutService.php:22-24, 900-901 PayoutService::payout]\n")
        self.assertTrue(self.errors(self.check(), "citation"))

    def test_sweep_candidates_need_a_disposition(self):
        (self.dossier / "sweep.md").write_text(
            "| ID | Candidate risk | Evidence |\n|---|---|---|\n| K1 | double payout | [Code: src/PayoutService.php:25] |\n",
            encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "sweep"))
        self.write(domain_extra="\nK1 confirmed as R01.1.\n")
        self.assertEqual(self.errors(self.check(), "sweep"), [])

    def test_sweep_candidate_ids_are_k_numbers_used_once(self):
        (self.dossier / "sweep.md").write_text(
            "| ID | Candidate risk | Evidence |\n|---|---|---|\n"
            "| K1 | double payout | [Code: src/PayoutService.php:25] |\n"
            "| S01 | other | [Code: src/PayoutService.php:25] |\n"
            "| K1 | again | [Code: src/PayoutService.php:25] |\n", encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "sweep")]
        self.assertTrue(any("'S01'" in m for m in msgs))
        self.assertTrue(any("K1 used twice" in m for m in msgs))

    def test_sweep_questions_are_checked_and_reach_the_decisions_page(self):
        sweep = self.dossier / "sweep.md"
        sweep.write_text(
            "| ID | Candidate risk | Evidence |\n|---|---|---|\n| K1 | double payout | [Code: src/PayoutService.php:25] |\n\n"
            "- Q01.9 — Which pods run the payout cron? · Owner: Ops · Answer from: deployment · Money path: yes · Blocks: yes · Status: open\n"
            "- Q01.8 — Is it retried? · Owner: Ops · Answer from: guess · Money path: no · Blocks: no · Status: open\n",
            encoding="utf-8")
        self.write(domain_extra="\nK1 confirmed as R01.1.\n")
        data = self.check()
        self.assertTrue(any("Q01.9" in e["msg"] for e in self.errors(data, "decisions")))
        self.assertTrue(any("Q01.8" in e["msg"] for e in self.errors(data, "questions")))

    def test_budget_over_cap_is_an_error(self):
        self.write()
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace("10/35", "40/35"), encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "budget"))

    def test_stopping_early_with_own_leads_is_warned(self):
        p = self.dossier / "domains" / "01-payouts.md"
        text = p.read_text(encoding="utf-8").replace(
            "- **Continuation** (PARTIAL): none",
            "- **Continuation** (PARTIAL):\n  - L1 · PayoutService.php · is it locked · step 3 · owner: 01\n"
            "  - L2 · Ledger.php · who writes · step 2 · owner: 02 Ledger")
        p.write_text(text.replace("COVERED (code only)]", "PARTIAL]"), encoding="utf-8")
        warns = self.warnings(self.check(), "budget")
        self.assertTrue(any("1 own lead" in w["msg"] for w in warns), warns)

    def test_external_dependency_citation_is_counted_not_resolved(self):
        self.write(domain_extra="\nLibrary checks expiry after the signature [Code: firebase/php-jwt@v6.10.0:src/JWT.php:120-135]\n")
        data = self.check()
        self.assertEqual(self.errors(data, "citation"), [])
        self.assertEqual(data["citations"].get("external"), 1)

    def test_absent_verdict_without_evidence_is_refused(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace(
            "| I3 Record ↔ audit log | ABSENT | none | [Search: audit in src → 0 hits] |",
            "| I3 Record ↔ audit log | ABSENT | none | none |"), encoding="utf-8")
        data = self.check()
        self.assertTrue(self.warnings(data, "absence"))
        self.assertTrue(any("Invariants" in e["msg"] for e in self.errors(data, "evidence")))

    def test_uncited_rule_and_sweep_rows_are_refused(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace(
            "| input | [Code: PayoutService.php:22-24] | none |", "| input | trust me | none |"), encoding="utf-8")
        (self.dossier / "sweep.md").write_text(
            "| ID | Candidate risk | Evidence |\n|---|---|---|\n| K1 | double payout | read it somewhere |\n", encoding="utf-8")
        errs = self.errors(self.check(), "evidence")
        self.assertTrue(any("Business rules" in e["msg"] for e in errs), errs)
        self.assertTrue(any("K1" in e["msg"] for e in errs), errs)

    def test_pending_readme_cannot_be_delivered(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8") + "\n## 10. Design Docs\n_pending_\n", encoding="utf-8")
        (self.dossier / ".checks" / "01-payouts.verify.md").write_text(self.vrows({1: "| 1 | fail | x | y | z | |"}), encoding="utf-8")
        data = self.check()
        self.assertTrue(any("_pending_" in e["msg"] for e in self.errors(data, "structure")))
        r.write_text(r.read_text(encoding="utf-8").replace("## 10. Design Docs\n_pending_\n", "Note: **Pending:** _pending_ later\n"),
                     encoding="utf-8")
        self.assertTrue(any("_pending_" in e["msg"] for e in self.errors(self.check(), "structure")))  # inline too
        self.assertTrue(self.errors(data, "verifier"))  # the open failure still counts

    def test_p0_file_without_verifier_table_cannot_be_delivered(self):
        (self.dossier / ".checks" / "01-payouts.verify.md").unlink()
        self.assertTrue(any("not verified" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_trust_block_states_the_verifier_counts(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace(f"{self.total} citations checked", "some citations checked"), encoding="utf-8")
        self.assertTrue(any("citations checked" in e["msg"] for e in self.errors(self.check(), "trust")))
        r.write_text(r.read_text(encoding="utf-8").replace("### How far to trust this", "### Notes"), encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "trust"))

    def test_top_risks_need_a_decision_row_and_options_a_cost(self):
        self.write(decision_rows="| Q9 | Something else | accept · fix now | stays | unknown (D1) | PM |")
        msgs = [e["msg"] for e in self.errors(self.check(), "decisions")]
        self.assertTrue(any("R01.1" in m and "rank 1" in m for m in msgs), msgs)
        self.assertTrue(any("needs a cost" in m for m in msgs), msgs)

    def test_engineering_checks_are_defined_questions_not_code_reads(self):
        self.write(eng_rows="| Q3 | Is the route behind a login? | code | Eng | S | row 2 |")
        msgs = [e["msg"] for e in self.errors(self.check(), "decisions")]
        self.assertTrue(any("'Q3' must be a question ID" in m for m in msgs), msgs)
        self.assertTrue(any("answerable from code" in m for m in msgs), msgs)
        self.write(eng_rows="| Q01.7 | Which pods run it? | deployment | Ops | S | row 1 |")
        self.assertTrue(any("Q01.7 has no question line" in e["msg"] for e in self.errors(self.check(), "decisions")))

    def test_production_data_request_must_name_the_data_owner(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace(
            "| D1 | Payouts sent twice | count payouts per wallet per day > 1, on a read replica | finance analyst | finance PO |",
            "| D1 | Payouts sent twice | check the production host folders | audit | yes |"), encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "data-request")]
        self.assertTrue(any("never runs a request" in m for m in msgs), msgs)
        self.assertTrue(any("read replica or a copy" in m for m in msgs), msgs)

    def test_option_naming_a_mechanism_is_a_warning(self):
        self.write(decision_rows="| R01.1 | Seller paid twice | fix now: add an idempotency key on the call (S) | stays | unknown (D1) | PM |")
        data = self.check()
        self.assertTrue(any("names a mechanism" in e["msg"] for e in self.warnings(data, "decisions")))
        self.assertFalse(any("names a mechanism" in e["msg"] for e in self.errors(data, "decisions")))

    def test_decision_waiting_for_a_question_lists_it_as_engineering_check(self):
        q = "- Q01.2 — Which pods run it? · Owner: Ops · Answer from: deployment · Money path: yes · Blocks: no · Status: open"
        self.write(questions=q, decision_rows="| R01.1 | Seller paid twice, once Q01.2 is answered | fix now (S) | stays | unknown (D1) | PM |")
        self.assertTrue(any("waits for Q01.2" in e["msg"] for e in self.errors(self.check(), "decisions")))

    def test_empty_required_section_is_refused(self):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("## 9. Debt\nnone.\n", "## 9. Debt\n\n"), encoding="utf-8")
        self.assertTrue(any("is empty" in e["msg"] for e in self.errors(self.check(), "structure")))

    def test_evidence_exemption_is_only_in_the_verdict_cell(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace(
            "| I3 Record ↔ audit log | ABSENT | none | [Search: audit in src → 0 hits] |",
            "| I3 Record ↔ audit log | ABSENT | unknown mechanism | none |"), encoding="utf-8")
        self.assertTrue(any("Invariants" in e["msg"] for e in self.errors(self.check(), "evidence")))

    def test_missing_section_is_an_error(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8").replace("## Failure modes (P0)", "## Something else"), encoding="utf-8")
        self.assertTrue(any("Failure modes" in e["msg"] for e in self.errors(self.check(), "structure")))

    def test_coverage_table_must_match_domain_status(self):
        self.write()
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("| P0 | COVERED (code only) |", "| P0 | COVERED |"), encoding="utf-8")
        self.assertTrue(self.errors(self.check(), "coverage"))

    def test_extract_sheets_are_written(self):
        out = self.dossier / ".checks"
        self.check("--extract-dir", str(out))
        sheet = out / "01-payouts.citations.md"
        self.assertTrue(sheet.is_file())
        self.assertIn("createPayout", sheet.read_text(encoding="utf-8"))
        self.assertEqual((out / ".gitignore").read_text(encoding="utf-8").strip(), "*.citations*.md")

    def test_extract_dir_relative_is_under_the_dossier(self):
        self.check("--extract-dir", ".checks")
        self.assertTrue((self.dossier / ".checks" / "01-payouts.citations.md").is_file())

    def test_extract_dir_outside_the_dossier_is_refused(self):
        out = self.tmp / "sheets"
        data = self.check("--extract-dir", str(out))
        self.assertTrue(self.errors(data, "usage"))
        self.assertFalse(out.exists())

    def test_extract_sheets_mask_secrets_from_code(self):
        p = self.repo / "src" / "PayoutService.php"
        p.write_text(p.read_text(encoding="utf-8").replace(
            "    // filler line 5", "    $key = 'sk_live_abcdefghijklmnopqrst'; $row = ['token' => 'Zq8vT2mLx9Pw4Rk7'];"), encoding="utf-8")
        self.commit("secret")
        self.sha = self.git("rev-parse", "HEAD").strip()
        p0 = self.dossier / "phase0.md"
        lines = p0.read_text(encoding="utf-8").splitlines()
        lines[4] = f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |"
        p0.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.write(domain_extra="\nKey [Code: src/PayoutService.php:5-6]\n")
        out = self.dossier / ".checks"
        self.check("--extract-dir", str(out))
        text = (out / "01-payouts.citations.md").read_text(encoding="utf-8")
        self.assertNotIn("sk_live_abcdefghijklmnopqrst", text)
        self.assertNotIn("Zq8vT2mLx9Pw4Rk7", text)
        self.assertIn("[masked]", text)


class OtherLanguagesTests(DossierFixture):
    """Citations are file and line ranges at a commit: the checks hold for any language."""

    def add_sources(self):
        files = {"pay/service.go": 'package payout\n\nimport "errors"\n\nfunc (s *Service) Pay(amount int) error {\n\tif amount <= 0 {\n\t\treturn errors.New("invalid amount")\n\t}\n\treturn s.client.Send(amount)\n}\n', "ledger/src/lib.rs": 'pub struct Ledger;\n\nimpl Ledger {\n    pub fn record(&self, amount: i64) -> Result<(), String> {\n        if amount <= 0 {\n            return Err("invalid".into());\n        }\n        let _ = self.flush();\n        Ok(())\n    }\n}\n', "refunds/refunds.py": 'class Refunds:\n    def refund(self, amount):\n        if amount <= 0:\n            raise ValueError("invalid amount")\n        try:\n            self.gateway.send(amount)\n        except Exception:\n            pass\n'}
        for rel, code in files.items():
            f = self.repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(code, encoding="utf-8")
        self.commit("other languages")
        phase0 = self.dossier / "phase0.md"
        phase0.write_text(phase0.read_text(encoding="utf-8").replace(self.sha, self.git("rev-parse", "HEAD").strip()),
                          encoding="utf-8")
        self.sha = self.git("rev-parse", "HEAD").strip()

    def test_go_rust_python_citations_resolve_with_their_symbols(self):
        self.add_sources()
        self.write(domain_extra=(
            "\nA payout needs a positive amount [Code: pay/service.go:5-8 Service.Pay]\n"
            "The ledger drops the flush error [Code: ledger/src/lib.rs:4-8 Ledger::record]\n"
            "A failed refund call is swallowed [Code: refunds/refunds.py:5-8 Refunds.refund]\n"))
        data = self.check()
        self.assertEqual(self.errors(data, "citation"), [])
        self.assertEqual(data["citations"]["valid"], data["citations"]["total"])

    def test_wrong_symbol_or_range_is_caught_in_any_language(self):
        self.add_sources()
        self.write(domain_extra=("\nWrong symbol [Code: pay/service.go:5-8 Service.Refund]\n"
                                 "Past the end [Code: ledger/src/lib.rs:40-41 Ledger::record]\n"))
        msgs = [e["msg"] for e in self.errors(self.check(), "citation")]
        self.assertTrue(any("Refund" in m for m in msgs), msgs)
        self.assertTrue(any("only" in m and "lines" in m for m in msgs), msgs)

    def test_test_files_of_each_language_are_told_apart(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            import diff_domains as dd
        finally:
            sys.path.pop(0)
        for path, kind in [("pay/service_test.go", "test"), ("refunds/test_refunds.py", "test"), ("refunds/refunds_test.py", "test"),
                           ("ledger/tests/record.rs", "test"), ("src/test/java/PayTest.java", "test"), ("spec/pay_spec.rb", "test"),
                           ("pay/service.go", "code"), ("ledger/src/lib.rs", "code"), ("Cargo.lock", "code"), ("go.sum", "code")]:
            self.assertEqual(dd.kind_of(path), kind, path)
            self.assertTrue(dd.CODE_EXT.search(path), path)
        self.assertFalse(dd.CODE_EXT.search("docs/architecture.md"))


class DiffDomainsTests(DossierFixture):
    def diff(self):
        out = run([sys.executable, str(SCRIPTS / "diff_domains.py"), str(self.dossier), "--json"])
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_no_change_keeps_every_domain(self):
        data = self.diff()
        self.assertFalse(data["domains"]["01-payouts.md"]["reaudit"])

    def test_changed_cited_file_triggers_reaudit(self):
        p = self.repo / "src" / "PayoutService.php"
        p.write_text(p.read_text(encoding="utf-8").replace("filler line 5", "changed"), encoding="utf-8")
        self.commit("change")
        data = self.diff()
        self.assertTrue(data["domains"]["01-payouts.md"]["reaudit"])
        self.assertIn("src/PayoutService.php", data["domains"]["01-payouts.md"]["cited_files_changed"])

    def test_absence_search_over_a_changed_scope_must_be_rerun(self):
        self.write(domain_extra="\nNo lock [Search: \x60lock\x60 in src → 0 hits]\n")
        (self.repo / "src" / "Other.php").write_text("<?php\n// lock added\n", encoding="utf-8")
        self.commit("other")
        data = self.diff()
        self.assertIn("\x60lock\x60 in src", data["domains"]["01-payouts.md"]["searches_to_rerun"])

    def test_change_outside_every_domain_is_listed_as_uncovered(self):
        (self.repo / "tools").mkdir()
        (self.repo / "tools" / "Extra.php").write_text("<?php\n// new\n", encoding="utf-8")
        self.commit("other")
        data = self.diff()
        self.assertFalse(data["domains"]["01-payouts.md"]["reaudit"])
        unc = {u["file"]: u for u in data["uncovered_changes"]}
        self.assertEqual(unc["app/tools/Extra.php"]["kind"], "code")
        self.assertEqual(unc["app/tools/Extra.php"]["near"], [])

    def test_uncovered_tests_and_ci_are_told_apart_from_code(self):
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "PayoutTest.php").write_text("<?php\n", encoding="utf-8")
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        (self.repo / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
        self.commit("tests")
        kinds = {u["file"]: u["kind"] for u in self.diff()["uncovered_changes"]}
        self.assertEqual(kinds.get("app/tests/PayoutTest.php"), "test")
        self.assertEqual(kinds.get("app/.github/workflows/ci.yml"), "ci")

    def test_domain_next_to_uncited_changed_code_must_be_checked(self):
        (self.repo / "src" / "pay").mkdir()
        (self.repo / "src" / "pay" / "Retry.php").write_text("<?php\n// retry\n", encoding="utf-8")
        self.commit("retry")
        other = (self.dossier / "domains" / "01-payouts.md").read_text(encoding="utf-8")
        other = (other.replace("# 01 — Payouts (P0)", "# 02 — Retries (P1)").replace("R01.1 |", "R02.1 |")
                 .replace("PayoutService.php", "pay/Retry.php").replace(" in src ", " in lib "))
        (self.dossier / "domains" / "02-retries.md").write_text(other, encoding="utf-8")
        phase0 = self.dossier / "phase0.md"
        sha = run(["git", "rev-parse", "HEAD"], cwd=self.repo).stdout.strip()
        old = re.search(r"\b[0-9a-f]{40}\b", phase0.read_text(encoding="utf-8")).group(0)
        phase0.write_text(phase0.read_text(encoding="utf-8").replace(old, sha), encoding="utf-8")
        (self.repo / "src" / "pay" / "Backoff.php").write_text("<?php\n// new\n", encoding="utf-8")
        self.commit("backoff")
        d = self.diff()["domains"]["02-retries.md"]
        self.assertFalse(d["reaudit"], d)
        self.assertTrue(d["check"], d)
        self.assertIn("src/pay/Backoff.php", d["changed_code_nearby"])

    def test_nearest_domain_needs_a_directory_the_domains_do_not_all_share(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            import diff_domains as dd
        finally:
            sys.path.pop(0)
        dirs = {"01-pay.md": [["r", "src", "ctx", "pay", "domain"]], "02-ledger.md": [["r", "src", "ctx", "ledger"]]}
        self.assertEqual(dd.nearest_domains("r/src/ctx/pay/domain/Wallet.ts", dirs), [("01-pay.md", "src/ctx/pay/domain")])
        self.assertEqual(dd.nearest_domains("r/src/ctx/Shared.ts", dirs), [])  # src/ctx is shared by both
        self.assertEqual(dd.nearest_domains("r/tools/x.ts", dirs), [])
        self.assertEqual(dd.kind_of("src/a.spec.ts"), "test")
        self.assertEqual(dd.kind_of("src/a.ts"), "code")

    def test_domain_relying_on_a_reaudited_rule_must_be_checked(self):
        other = (self.dossier / "domains" / "01-payouts.md").read_text(encoding="utf-8")
        other = (other.replace("# 01 — Payouts (P0)", "# 02 — Ledger (P1)").replace("R01.1 |", "R02.1 |")
                 .replace("PayoutService.php", "Other.php").replace(" in src ", " in lib "))
        other += "\nThe ledger trusts R01.1 (positive amount) [Code: src/Other.php:2]\n"
        (self.dossier / "domains" / "02-ledger.md").write_text(other, encoding="utf-8")
        p = self.repo / "src" / "PayoutService.php"
        p.write_text(p.read_text(encoding="utf-8").replace("filler line 5", "changed"), encoding="utf-8")
        self.commit("change")
        data = self.diff()
        self.assertTrue(data["domains"]["01-payouts.md"]["reaudit"])
        ledger = data["domains"]["02-ledger.md"]
        self.assertFalse(ledger["reaudit"], ledger)  # it cites no changed file
        self.assertTrue(ledger["check"], ledger)
        self.assertIn("R01.1", ledger["depends_on_changed"])


class CitationFormTests(DossierFixture):
    """Every citation the reader sees is either checkable or refused; nothing slips through as prose."""

    def readme_line(self, text):
        r = self.dossier / "README.md"
        r.write_text(r.read_text(encoding="utf-8").replace("Worker pays out.", text), encoding="utf-8")

    def test_prose_and_bare_citation_forms_are_refused(self):
        for form in ("Worker pays out (PayoutService.php, 22-24).", "Worker pays out, PayoutService.php (22-24).",
                     "Worker pays out, PayoutService.php:22 to 24.", "Worker pays out, lines 22 to 24 of PayoutService.php.",
                     "Worker pays out, src/PayoutService.php:22-24.", "Worker pays out, PayoutService.php#L22-L24.",
                     "Worker pays out, \x60PayoutService.php\x60:22-24.", "Worker pays out, PayoutService.php: 22-24.",
                     "Worker pays out, \x60src/PayoutService.php\x60 22-24.",
                     "Worker pays out, \x60src/PayoutService.php:L22-L24\x60.", "Worker pays out [Code: PayoutService.php:L22 payout]."):
            with self.subTest(form=form):
                self.write()
                self.readme_line(form)
                self.assertTrue(any("cannot resolve" in e["msg"] for e in self.errors(self.check(), "citation")), form)

    def test_ids_versions_and_urls_are_not_citations(self):
        self.readme_line("Worker pays out (see R02.1 line 4, version v2.0 L3, PHP 7.4-8.1, 2 to 3 days and "
                         "https://example.com/a.php:12).")
        self.assertEqual([e for e in self.errors(self.check(), "citation") if "cannot resolve" in e["msg"]], [])

    def test_backtick_citation_with_l_prefixed_extra_range_is_parsed(self):
        base = self.check()["citations"]["total"]
        self.write(domain_extra="\nThe check and the call \x60src/PayoutService.php:20-21, L22-24\x60\n")
        self.assertEqual(self.check()["citations"]["total"], base + 2)

    def test_extensionless_path_with_a_directory_is_a_citation_and_a_url_is_not(self):
        self.write(domain_extra="\nDeploy step \x60bin/deploy:3-5\x60\nBroker \x60nats://localhost:4222/x\x60 and \x60http://host/a:80\x60\n")
        msgs = [e["msg"] for e in self.errors(self.check(), "citation")]
        self.assertTrue(any("bin/deploy" in m and "not found" in m for m in msgs), msgs)
        self.assertFalse(any("nats" in m or "host/a" in m for m in msgs), msgs)

    def test_absolute_path_header_of_the_template_is_read(self):
        phase0 = self.dossier / "phase0.md"
        text = phase0.read_text(encoding="utf-8").replace("| Repo | Path |", "| Repo | Absolute path |")
        phase0.write_text(text, encoding="utf-8")
        self.assertEqual(self.errors(self.check(), "snapshot"), [])
        phase0.write_text(text.replace(self.repo.as_posix(), "app"), encoding="utf-8")
        self.assertTrue(any("absolute path" in e["msg"] for e in self.errors(self.check(), "snapshot")))

    def test_readme_citation_needs_a_verdict(self):
        self.write(summary="Sellers are paid after an amount check [Code: src/PayoutService.php:22-24 payout].", verify_readme=False)
        never = [e for e in self.errors(self.check(), "verifier") if "never verified" in e["msg"]]
        self.assertTrue(never, "a README citation without a verdict must block delivery")
        sheet = self.dossier / ".checks" / "README.citations.md"
        n = len(re.findall(r"^## \d+\. ", sheet.read_text(encoding="utf-8"), re.M))
        (self.dossier / ".checks" / "README.verify.md").write_text(
            VERIFY_HEAD + "".join(f"| {i} | pass | | | | |\n" for i in range(1, n + 1)), encoding="utf-8")
        never = [e for e in self.errors(self.check(), "verifier") if "never verified" in e["msg"]]
        self.assertEqual(never, [])

    def test_unknown_status_word_is_an_error_not_a_crash(self):
        self.write(status="ABSENT")
        out = run([sys.executable, str(SCRIPTS / "check_dossier.py"), str(self.dossier)])
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("Traceback", out.stderr)
        self.assertTrue(any("status missing" in e["msg"] for e in self.errors(self.check(), "status")))

    def test_upper_case_code_only_status_is_read(self):
        self.write(status="COVERED (CODE ONLY)")
        self.assertEqual(self.errors(self.check(), "status"), [])

    def test_exit_code_follows_the_errors(self):
        gate = [sys.executable, str(SCRIPTS / "check_dossier.py"), str(self.dossier)]
        self.assertEqual(run(gate).returncode, 0)
        self.write(domain_extra="\nWide [Code: src/PayoutService.php:1-45]\n")
        self.assertEqual(run(gate).returncode, 1)

    def test_final_after_a_pending_check_is_a_draft(self):
        self.readme_line("Worker pays out. This page is final after the pending citation check.")
        self.assertTrue(any("not finished" in e["msg"] for e in self.errors(self.check(), "structure")))


class RenamedFileTests(DiffDomainsTests):
    def test_renamed_cited_file_triggers_reaudit(self):
        self.git("mv", "src/PayoutService.php", "src/Payouts.php")
        self.commit("rename")
        data = self.diff()
        self.assertTrue(data["domains"]["01-payouts.md"]["reaudit"], data["domains"]["01-payouts.md"])


class RenderBriefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def render(self, template, *args):
        t = self.tmp / "t.md"
        t.write_text(template, encoding="utf-8")
        out = self.tmp / "out.md"
        r = run([sys.executable, str(SCRIPTS / "render_brief.py"), str(t), "--out", str(out), *args])
        return r, (out.read_text(encoding="utf-8") if out.exists() else None)

    def test_fills_by_prefix_and_conditions(self):
        r, text = self.render("A {{nn}} {{long path, with detail}}\n{{if multi}} keep\n{{if other}} drop\n",
                              "--set", "nn=03", "--set", "long path=C:/x/{{nn}}", "--if", "multi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(text, "A 03 C:/x/03\nkeep\n")

    def test_refuses_leftover_placeholders(self):
        r, text = self.render("A {{nn}} {{missing}}\n", "--set", "nn=03")
        self.assertEqual(r.returncode, 1)
        self.assertIn("{{missing}}", r.stderr)
        self.assertIsNone(text)

    def test_values_with_braces_are_inserted_verbatim_and_cannot_loop(self):
        r, text = self.render("Tooling: {{tools}} · {{nn}}\n", "--set", "tools=Blade echoes {{ $user->name }}",
                              "--set", "nn=a{{nn}}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(text, "Tooling: Blade echoes {{ $user->name }} · a{{nn}}\n")

    def test_an_empty_value_is_inserted_not_left_as_a_placeholder(self):
        r, text = self.render("path={{a}}\n", "--set", "a={{x}}/y", "--set", "x=")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(text, "path=/y\n")

    def test_skill_briefs_render_completely(self):
        """Every placeholder of the shipped briefs can be filled; none is a typo."""
        for name in ("subagent-brief.md", "verifier-brief.md", "consolidator-brief.md", "shared-brief.md", "hunt-brief.md",
                     "sweep-brief.md", "logic-brief.md", "explain-product-brief.md", "explain-system-brief.md"):
            text = (SCRIPTS.parent / "templates" / name).read_text(encoding="utf-8")
            holders = set(re.findall(r"\{\{([^{}]+)\}\}", text))
            sets = []
            for h in holders:
                if not h.startswith("if "):
                    sets += ["--set", f"{h}=X"]
            r, out = self.render(text, *sets)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

    def test_discovery_briefs_render_with_the_keys_orchestration_documents(self):
        """A placeholder renamed in a brief, or a key renamed or dropped in orchestration.md, fails here; each brief
        asks for its own file only."""
        orch = (SCRIPTS.parent / "references" / "orchestration.md").read_text(encoding="utf-8")
        listed = re.search(r"Discovery brief keys: ([^(\n]*)", orch).group(1)
        keys = sorted(set(re.findall(r"\x60([^\x60]+)\x60", listed)))
        self.assertEqual(keys, sorted(["system", "repos", "one-line", "domain list", "dossier", "tools", "index status", "calls"]))
        for part, other in (("product", "system"), ("system", "product")):
            text = (SCRIPTS.parent / "templates" / f"explain-{part}-brief.md").read_text(encoding="utf-8")
            r, out = self.render(text, *[a for k in keys for a in ("--set", f"{k}=X")])
            self.assertEqual(r.returncode, 0, f"{part}: {r.stderr}")
            self.assertIn(f"explain-{part}.md", out)
            self.assertNotIn(f"explain-{other}.md", out)
            r, _ = self.render(text, *[a for k in keys if k != "dossier" for a in ("--set", f"{k}=X")])
            self.assertEqual(r.returncode, 1, f"{part}: a missing key must leave a placeholder")

    def test_set_file_value_is_read_and_stripped(self):
        v = self.tmp / "v.txt"
        v.write_text("  from file\n", encoding="utf-8")
        r, text = self.render("x={{facts}}\n", "--set-file", f"facts={v}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(text, "x=from file\n")

    def test_bad_input_exits_2_without_traceback_or_output(self):
        cases = {
            "set without =": ("--set", "nn"),
            "set with empty prefix": ("--set", "=03"),
            "set-file without =": ("--set-file", "facts"),
            "missing set-file": ("--set-file", f"facts={self.tmp / 'nope.txt'}"),
        }
        for label, args in cases.items():
            with self.subTest(label):
                r, text = self.render("A {{nn}} {{facts}}\n", *args)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIsNone(text)

    def test_missing_template_or_unwritable_out_exits_2(self):
        script = str(SCRIPTS / "render_brief.py")
        r = run([sys.executable, script, str(self.tmp / "nope.md"), "--out", str(self.tmp / "o.md")])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("cannot read", r.stderr)
        t = self.tmp / "t.md"
        t.write_text("plain\n", encoding="utf-8")
        r = run([sys.executable, script, str(t), "--out", str(self.tmp / "no-dir" / "o.md")])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("cannot write", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class DiagramTests(DossierFixture):
    """The dossier is a picture of the system: a system map, a deployment view and the main flows,
    each drawn from cited code."""

    def edit_readme(self, old, new):
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8")
        self.assertIn(old, text)
        r.write_text(text.replace(old, new, 1), encoding="utf-8")

    def diag_errors(self):
        return [e["msg"] for e in self.errors(self.check(), "diagrams")]

    def test_valid_dossier_has_no_diagram_error(self):
        self.assertEqual(self.diag_errors(), [])

    MAP = ("flowchart LR\n  Seller[\"Seller\"] -->|asks| Worker[\"Payout worker\"]\n  Worker -->|pays| Bank[\"Bank API\"]\n"
           "  Worker -->|writes| Ledger[(\"Ledger\")]")

    def test_system_map_is_required(self):
        self.edit_readme(self.MAP, "sequenceDiagram\n  Worker->>Bank: pays")
        self.assertTrue(any("system map" in m for m in self.diag_errors()))

    def test_a_token_system_map_is_a_warning(self):
        self.edit_readme(self.MAP, "flowchart LR\n  A --> B")
        self.assertTrue(any("fewer than 4 nodes" in e["msg"] for e in self.warnings(self.check(), "diagrams")))
        self.assertFalse(any("fewer than 4 nodes" in m for m in self.diag_errors()))

    def test_sources_with_few_citations_are_a_warning(self):
        self.edit_readme("- \x60src/PayoutService.php:22-24\x60 (amount check before the write)\n", "")
        self.edit_readme(self.MAP, self.MAP + "\n  Worker -->|alerts| Ops[\"Operations\"]\n  Ops -->|retries| Worker")
        self.assertTrue(any("cite at least" in e["msg"] for e in self.warnings(self.check(), "diagrams")))
        self.assertFalse(any("cite at least" in m for m in self.diag_errors()))

    def test_data_model_is_required_in_full_mode_only(self):
        self.edit_readme("erDiagram\n  SELLER ||--o{ PAYOUT : receives", "flowchart LR\n  S --> P")
        self.assertTrue(any("Data model" in m for m in self.diag_errors()))
        p0 = self.dossier / "phase0.md"
        p0.write_text("_Mode: triage_\n\n" + p0.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertFalse(any("Data model" in m for m in self.diag_errors()))

    def test_deployment_part_is_required(self):
        self.edit_readme("**Deployment**: none described in the repos.", "Runs somewhere.")
        self.assertTrue(any("Deployment" in m for m in self.diag_errors()))

    def test_main_flow_and_states_are_required_in_full_mode(self):
        self.edit_readme("sequenceDiagram\n  Worker->>Bank: payout", "flowchart LR\n  W --> B")
        self.edit_readme("stateDiagram-v2\n  [*] --> Paid : payout sent", "flowchart LR\n  P --> Q")
        msgs = self.diag_errors()
        self.assertTrue(any("sequenceDiagram" in m for m in msgs), msgs)
        self.assertTrue(any("stateDiagram" in m for m in msgs), msgs)

    def test_states_are_required_in_triage_too(self):
        p0 = self.dossier / "phase0.md"
        p0.write_text("_Mode: triage_\n\n" + p0.read_text(encoding="utf-8"), encoding="utf-8")
        self.edit_readme("stateDiagram-v2\n  [*] --> Paid : payout sent", "flowchart LR\n  P --> Q")
        self.assertTrue(any("stateDiagram" in m for m in self.diag_errors()))

    def test_diagram_needs_a_sources_line_with_a_citation(self):
        self.edit_readme("Sources: \x60src/PayoutService.php:25\x60 (the payout call).\n\n\x60\x60\x60mermaid\nstateDiagram",
                         "Drawn from memory.\n\n\x60\x60\x60mermaid\nstateDiagram")
        self.assertTrue(any("Sources" in m for m in self.diag_errors()))

    def test_flowchart_labels_that_break_rendering_are_refused(self):
        self.write(domain_extra="\n\x60\x60\x60mermaid\nflowchart LR\n  A[Pay (twice)] --> end\n  A -->|a;b| B\n\x60\x60\x60\n")
        msgs = [e["msg"] for e in self.errors(self.check(), "mermaid")]
        self.assertTrue(any("must be quoted" in m for m in msgs), msgs)
        self.assertTrue(any("edge label" in m for m in msgs), msgs)
        self.write(domain_extra="\n\x60\x60\x60mermaid\nflowchart LR\n  A[\"Pay (twice)\"] --> B[(Ledger DB)]\n  end[x] --> A\n\x60\x60\x60\n")
        msgs = [e["msg"] for e in self.errors(self.check(), "mermaid")]
        self.assertFalse(any("must be quoted" in m for m in msgs), msgs)
        self.assertTrue(any("'end'" in m for m in msgs), msgs)


class HuntTests(DossierFixture):
    def test_every_hunt_candidate_is_taken_up_in_the_sweep(self):
        (self.dossier / "hunt.md").write_text(
            "# Open hunt\n\n| ID | Candidate risk | Mechanism | Evidence |\n|---|---|---|---|\n"
            "| H1 | Paid twice | retry | \x60src/PayoutService.php:25\x60 |\n| H2 | Lost refund | swallow | \x60src/PayoutService.php:22-24\x60 |\n",
            encoding="utf-8")
        (self.dossier / "sweep.md").write_text(
            "# Risk sweep\n\n| ID | Candidate risk (business words) | Mechanism (one line) | Evidence | Confidence | Severity guess | Owning domain |\n"
            "|---|---|---|---|---|---|---|\n| K1 | Paid twice | retry, from H1 | \x60src/PayoutService.php:25\x60 | [Inferred from code (untested)] | high | 01 |\n",
            encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "hunt")]
        self.assertTrue(any(m.startswith("H2 ") for m in msgs), msgs)
        self.assertFalse(any(m.startswith("H1 ") for m in msgs), msgs)


class LogicAndPrefixTests(DossierFixture):
    def test_every_logic_candidate_is_taken_up_in_the_sweep(self):
        (self.dossier / "logic-A.md").write_text(
            "# Logic reading A\n\n| ID | Candidate risk | Mechanism | Evidence |\n|---|---|---|---|\n"
            "| LA1 | Paid twice | check ignores amount | \x60src/PayoutService.php:22-24\x60 |\n"
            "| LA2 | Wrong fee | unit | \x60src/PayoutService.php:25\x60 |\n", encoding="utf-8")
        (self.dossier / "sweep.md").write_text(
            "# Risk sweep\n\n| ID | Candidate risk (business words) | Mechanism (one line) | Evidence | Confidence | Severity guess | Owning domain |\n"
            "|---|---|---|---|---|---|---|\n| K1 | Paid twice | from LA1 | \x60src/PayoutService.php:22-24\x60 | [Inferred from code (untested)] | high | 01 |\n",
            encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "hunt")]
        self.assertTrue(any(m.startswith("LA2 ") for m in msgs), msgs)
        self.assertFalse(any(m.startswith("LA1 ") for m in msgs), msgs)

    def test_folder_named_like_the_repo_is_kept_when_only_the_full_path_exists(self):
        (self.repo / "app").mkdir()
        (self.repo / "app" / "Wallet.php").write_text("<?php\n// wallet\nfunction pay() {}\n", encoding="utf-8")
        (self.repo / "src" / "Wallet.php").write_text("<?php\n// other wallet\nfunction pay() {}\n", encoding="utf-8")
        self.commit("pkg")  # 'Wallet.php' alone would now match two files
        self.sha = self.git("rev-parse", "HEAD").strip()
        p0 = self.dossier / "phase0.md"
        lines = p0.read_text(encoding="utf-8").splitlines()
        lines[4] = f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |"
        p0.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.write(domain_extra="\nThe wallet pays [Code: app/Wallet.php:3]\n")
        msgs = [e["msg"] for e in self.errors(self.check(), "citation")]
        self.assertFalse(any("Wallet.php" in m for m in msgs), msgs)


class RankFunctionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "app").mkdir()
        (self.tmp / "tests").mkdir()
        (self.tmp / "app" / "wallet.py").write_text(
            "def has_scope(effective, required):\n    for s in required:\n        if s in effective:\n            return True\n    return False\n\n"
            "def render_banner(text):\n    return text.upper()\n\n"
            "def refundable_amount(captured, refunds):\n    total = sum(r.amount for r in refunds)\n    return captured - total\n",
            encoding="utf-8")
        (self.tmp / "app" / "ledger.go").write_text(
            "package app\n\nfunc CheckBalance(balance int, amount int) bool {\n\tif balance < 0 {\n\t\treturn false\n\t}\n\treturn true\n}\n",
            encoding="utf-8")
        (self.tmp / "tests" / "test_wallet.py").write_text("def test_has_scope():\n    assert True\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"]):
            self.assertEqual(run(["git", "-C", str(self.tmp), *args]).returncode, 0)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rank(self, *extra):
        out = run([sys.executable, str(SCRIPTS / "rank_functions.py"), str(self.tmp), *extra])
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_deciding_functions_rank_above_others_and_tests_are_skipped(self):
        out = self.rank("--top", "10")
        names = re.findall(r"\| \d+ \| \x60(\w+)\x60 \|", out)
        self.assertIn("has_scope", names)
        self.assertIn("CheckBalance", names)
        self.assertIn("refundable_amount", names)
        self.assertNotIn("test_has_scope", names)
        if "render_banner" in names:
            self.assertLess(names.index("has_scope"), names.index("render_banner"))
        self.assertIn("app/wallet.py:1-5", out)

    def test_parts_share_the_top_of_the_list(self):
        prefix = self.tmp / "out" / "functions"
        prefix.parent.mkdir()
        self.rank("--top", "3", "--parts", "2", "--out-prefix", str(prefix))
        a = (self.tmp / "out" / "functions-A.md").read_text(encoding="utf-8")
        b = (self.tmp / "out" / "functions-B.md").read_text(encoding="utf-8")
        self.assertIn("| 1 |", a)
        self.assertIn("| 2 |", b)
        self.assertIn("| 3 |", a)
        self.assertIn("not listed", a)


class DeploymentViewTests(DossierFixture):
    def test_deployment_files_require_a_drawn_view(self):
        self.assertEqual([e for e in self.errors(self.check(), "diagrams") if "deployment files" in e["msg"]], [])
        (self.repo / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        self.commit("docker")
        self.sha = self.git("rev-parse", "HEAD").strip()
        p0 = self.dossier / "phase0.md"
        lines = p0.read_text(encoding="utf-8").splitlines()
        lines[4] = f"| app | {self.repo.as_posix()} | main | {self.sha} | none | commit |"
        p0.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.write()
        msgs = [e["msg"] for e in self.errors(self.check(), "diagrams")]
        self.assertTrue(any("deployment files (Dockerfile)" in m for m in msgs), msgs)


class CandidateTakeUpTests(DossierFixture):
    """Every hunt and logic candidate (and any v15 reader file present) is disposed of in a sweep row or a refuted
    line that cites its lines; the search passes and the discovery readers exist in triage and full."""
    SWEEP_HEAD = ("# Risk sweep\n\n| ID | Candidate risk (business words) | Mechanism (one line) | Evidence | Confidence | "
                  "Severity guess | Owning domain |\n|---|---|---|---|---|---|---|\n")

    def files(self, sweep_rows="", refuted="", hunt_header="| ID | Candidate risk | Mechanism | Evidence |"):
        for name, prefix in (("hunt-A", "HA"), ("hunt-B", "HB"), ("hunt-C", "HC"), ("logic-A", "LA"), ("logic-B", "LB")):
            (self.dossier / f"{name}.md").write_text(
                f"# {name}\n\n{hunt_header}\n|---|---|---|---|\n| {prefix}1 | Paid twice | retry | \x60src/PayoutService.php:25\x60 |\n",
                encoding="utf-8")
        (self.dossier / "sweep.md").write_text(self.SWEEP_HEAD + sweep_rows + "\n**Refuted hunt candidates**:\n" + refuted,
                                               encoding="utf-8")

    def hunt_errors(self):
        return [e["msg"] for e in self.errors(self.check(), "hunt")]

    def set_mode(self, mode):
        p0 = self.dossier / "phase0.md"
        text = re.sub(r"^Mode: \w+\n\n", "", p0.read_text(encoding="utf-8"))
        p0.write_text(f"Mode: {mode}\n\n" + text, encoding="utf-8")

    def test_all_disposed_of_gives_no_error(self):
        self.files("| K1 | Paid twice | retry, from HA1, also HB1, HC1 and LA1 | \x60src/PayoutService.php:25\x60 | "
                   "[Inferred from code (untested)] | high | 01 |\n",
                   "- LB1 — the amount is checked first \x60src/PayoutService.php:22-24\x60\n")
        self.assertEqual(self.hunt_errors(), [])

    def test_search_passes_and_discovery_readers_are_required_in_triage_and_full_not_in_diff(self):
        self.files()
        (self.dossier / "hunt-C.md").unlink()
        (self.dossier / "explain-system.md").unlink()
        for mode, required in (("triage", True), ("full", True), ("diff", False), ("update", False)):
            with self.subTest(mode=mode):
                self.set_mode(mode)
                msgs = self.hunt_errors()
                self.assertEqual(any("hunt-C.md is missing" in m for m in msgs), required, msgs)
                self.assertEqual(any("explain-system.md is missing" in m for m in msgs), required, msgs)

    def test_missing_files_are_reported_even_without_sweep(self):
        self.files()
        (self.dossier / "sweep.md").unlink()
        (self.dossier / "logic-B.md").unlink()
        self.assertTrue(any("logic-B.md is missing" in m for m in self.hunt_errors()))

    def test_an_id_mentioned_in_prose_is_not_disposed_of(self):
        self.files("| K1 | Paid twice | retry | \x60src/PayoutService.php:25\x60 | [Inferred from code (untested)] | high | 01 |\n",
                   "Seen: HA1 HB1 HC1 LA1 LB1.\n")
        self.assertEqual(len([m for m in self.hunt_errors() if "not disposed of" in m]), 5)

    def test_a_bold_id_in_a_refutation_counts(self):
        self.files("| K1 | Paid twice | retry, from HA1, also HB1, HC1 and LA1 | \x60src/PayoutService.php:25\x60 | "
                   "[Inferred from code (untested)] | high | 01 |\n",
                   "- **LB1** — the amount is checked first \x60src/PayoutService.php:22-24\x60\n")
        self.assertEqual(self.hunt_errors(), [])

    def test_a_discovery_file_without_its_sections_is_an_error(self):
        self.files()
        (self.dossier / "explain-system.md").write_text("# explain-system\n\n## Main flows\n\n## Not read\nall\n", encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "discovery")]
        for title in ("Components and stores", "Main flows", "Jobs and schedules", "Runbook"):
            self.assertTrue(any(f"'## {title}'" in m for m in msgs), (title, msgs))
        self.assertFalse(any("explain-product" in e.get("file", "") for e in self.errors(self.check(), "discovery")))

    def test_a_blank_or_repeated_candidate_id_is_an_error(self):
        self.files()
        (self.dossier / "hunt-C.md").write_text(
            "# hunt-C\n\n| ID | Candidate risk | Mechanism | Evidence |\n|---|---|---|---|\n"
            "|  | Lost refund | swallow | \x60src/PayoutService.php:22-24\x60 |\n"
            "| HC12 | Paid twice | retry | \x60src/PayoutService.php:25\x60 |\n| HC12 | Paid again | retry | \x60src/PayoutService.php:25\x60 |\n",
            encoding="utf-8")
        msgs = self.hunt_errors()
        self.assertTrue(any("candidate ID '' must be HC<n>" in m for m in msgs), msgs)
        self.assertTrue(any("HC12 used twice" in m for m in msgs), msgs)
        self.assertTrue(any(m.startswith("HC12 is not disposed of") for m in msgs), msgs)  # two-digit IDs are read

    def test_discovery_notes_are_not_checked_as_citations_or_diagrams(self):
        self.files()
        note = ("# notes\n\n## Business rules\n- A payout needs a positive amount \x60src/PayoutService.php:L22-L24\x60\n\n"
                "\x60\x60\x60mermaid\nflowchart LR\n  A -->|pays; twice| B\n\x60\x60\x60\n")
        (self.dossier / "explain-product.md").write_text(note, encoding="utf-8")
        data = self.check()
        self.assertEqual([e for e in self.errors(data, "citation") + self.errors(data, "mermaid") if "explain" in e.get("file", "")], [])
        (self.dossier / "hunt-A.md").write_text(note + "\nNo candidate.\n", encoding="utf-8")  # the same text in a hunt is checked
        data = self.check()
        self.assertTrue([e for e in self.errors(data, "mermaid") if "hunt-A" in e.get("file", "")])

    def test_a_refutation_without_lines_does_not_count(self):
        self.files(refuted="- HA1 — not a problem\n")
        self.assertTrue(any(m.startswith("HA1 ") for m in self.hunt_errors()))

    def test_a_renamed_id_column_is_an_error_not_a_silent_pass(self):
        self.files(hunt_header="| Ref | Candidate risk | Mechanism | Evidence |")
        self.assertTrue(any("no candidate table" in m for m in self.hunt_errors()))


class RankFunctionsEdgeTests(RankFunctionsTests):
    def test_long_function_lists_its_true_range(self):
        body = "".join(f"    total = amount + {i}\n" for i in range(230))
        (self.tmp / "app" / "long.py").write_text("def refund_total(amount, owner):\n" + body + "    return owner\n",
                                                  encoding="utf-8")
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "long"]):
            self.assertEqual(run(["git", "-C", str(self.tmp), *args]).returncode, 0)
        out = self.rank("--top", "20")
        self.assertIn("app/long.py:1-232", out)
        self.assertIn("read it in windows", out)

    def test_dot_slash_dirs_are_accepted_and_an_empty_scope_fails(self):
        self.assertIn("has_scope", self.rank("--dir", "./app", "--top", "5"))
        out = run([sys.executable, str(SCRIPTS / "rank_functions.py"), str(self.tmp), "--dir", "nowhere"])
        self.assertEqual(out.returncode, 1)
        self.assertIn("no source file", out.stderr)


class PageOneTests(DossierFixture):
    def edit_readme(self, old, new):
        r = self.dossier / "README.md"
        text = r.read_text(encoding="utf-8")
        self.assertIn(old, text)
        r.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_a_stale_copy_of_what_the_tool_misses_is_refused(self):
        self.assertFalse([e for e in self.errors(self.check(), "trust") if "word for word" in e["msg"]])
        self.edit_readme(misses_quote()[:40], "The agent cost about a fifth as much")
        self.assertTrue(any("word for word" in e["msg"] for e in self.errors(self.check(), "trust")))

    def test_the_page_opens_with_the_top_three(self):
        self.edit_readme("**Top three**", "**Main points**")
        self.assertTrue(any("Top three" in e["msg"] for e in self.errors(self.check(), "decisions")))

    def test_section_3_maps_rules_to_their_code(self):
        rules = lambda: self.errors(self.check(), "rules")
        self.assertEqual(rules(), [])
        self.edit_readme("| \x60src/PayoutService.php:22-24\x60 | Inferred from code |", "| none | Inferred from code |")
        self.assertTrue(any("links no business rule" in e["msg"] for e in rules()))
        self.edit_readme("| Exact rule in business terms (thresholds, delays, amounts) | Code |",
                         "| Exact rule in business terms (thresholds, delays, amounts) | Where |")
        self.assertTrue(any("Code column" in e["msg"] for e in rules()))

    def test_an_empty_code_tag_is_not_a_link_and_a_table_without_code_is_refused(self):
        self.edit_readme("| \x60src/PayoutService.php:22-24\x60 | Inferred from code |", "| [Code: none] | Inferred from code |")
        data = self.check()
        self.assertTrue(any("links no business rule" in e["msg"] for e in self.errors(data, "rules")))
        self.assertTrue(any("rule without its code" in w["msg"] for w in self.warnings(data, "rules")))
        self.edit_readme("| [Code: none] | Inferred from code |", "| [Code: src/PayoutService.php:22-24] | Inferred from code |")
        self.assertFalse(self.errors(self.check(), "rules"))
        self.edit_readme("## 3. Business rules\n", "## 3. Business rules\n| ID | Rule |\n|---|---|\n| R01.2 | refunds wait a day |\n\n")
        self.assertTrue(any("without its Code column" in e["msg"] for e in self.errors(self.check(), "rules")))

    def test_a_code_citation_in_the_rules_table_is_not_code_in_product_text(self):
        self.assertFalse([e for e in self.errors(self.check(), "business-text") if "PayoutService" in e["msg"]])

    def test_every_option_has_a_size_class_and_a_lone_s_is_not_one(self):
        self.write(decision_rows="| R01.1 | Seller paid twice | accept · fix later, sized by the seller's team | stays | unknown (D1) | PM |")
        self.assertTrue(any("needs a cost" in e["msg"] for e in self.errors(self.check(), "decisions")))


class RoundCapTests(DossierFixture):
    def add_round(self, k):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + f"\nRound {k} claim: the call follows the guard [Code: src/PayoutService.php:25 payout]\n",
                     encoding="utf-8")
        self.check("--extract-dir", ".checks")

    def test_no_fifth_sheet_and_the_gate_names_the_way_out(self):
        cdir = self.dossier / ".checks"
        for k in (2, 3, 4):
            self.add_round(k)
            self.assertTrue((cdir / f"01-payouts.citations-{k}.md").is_file(), k)
            (cdir / f"01-payouts.verify-{k}.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        self.add_round(5)
        self.assertFalse((cdir / "01-payouts.citations-5.md").exists())
        msgs = [e["msg"] for e in self.errors(self.check(), "verifier") if "never verified" in e["msg"]]
        self.assertTrue(msgs and "last check" in msgs[0], msgs)

    def test_a_failure_of_the_last_round_is_told_how_to_close(self):
        cdir = self.dossier / ".checks"
        for k in (2, 3, 4):
            self.add_round(k)
            row = "| 1 | fail | x | y | z | |\n" if k == 4 else "| 1 | pass | | | | |\n"
            (cdir / f"01-payouts.verify-{k}.md").write_text(VERIFY_HEAD + row, encoding="utf-8")
        msgs = [e["msg"] for e in self.errors(self.check(), "verifier") if "without an outcome" in e["msg"]]
        self.assertTrue(msgs and "last round" in msgs[0], msgs)

    def test_rendered_briefs_are_not_read_as_claims(self):
        b = self.dossier / ".briefs"
        b.mkdir()
        (b / "brief-sweep-1.md").write_text("Example: \x60machine.go:998-1008\x60 or file.php lines 3-4\n", encoding="utf-8")
        self.assertFalse([e for e in self.errors(self.check(), "citation") if ".briefs" in e.get("file", "")])
        self.assertFalse([e for e in self.errors(self.check(), "citation") if "machine.go" in e["msg"]])


class CloseDossierTests(RoundCapTests):
    def close(self, *extra):
        out = run([sys.executable, str(SCRIPTS / "close_dossier.py"), str(self.dossier), *extra])
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def domain(self):
        return self.dossier / "domains" / "01-payouts.md"

    def rounds(self, last_row="| 1 | fail | x | not proven | narrow | |\n", extra_line=None):
        """Rounds 2-4 each add one claim; round 4's verifier table holds 'last_row' (one entry,
        or two when 'extra_line' adds a second cited line before the last sheet)."""
        cdir = self.dossier / ".checks"
        for k in (2, 3, 4):
            if k == 4 and extra_line:
                p = self.domain()
                p.write_text(p.read_text(encoding="utf-8") + "\n" + extra_line + "\n", encoding="utf-8")
            self.add_round(k)
            row = last_row if k == 4 else "| 1 | pass | | | | |\n"
            (cdir / f"01-payouts.verify-{k}.md").write_text(VERIFY_HEAD + row, encoding="utf-8")
        return cdir

    def stall_after_last_round(self):
        """Last round with one open failure, then a rule row reworded after it: the v13 stall."""
        self.rounds()
        p = self.domain()
        p.write_text(p.read_text(encoding="utf-8").replace("[Code: PayoutService.php:22-24] | none |",
                                                           "[Code: PayoutService.php:22-25] | none |"), encoding="utf-8")
        return p

    def sync_trust(self):
        """The orchestrator copies the counts into the trust block, as after any round."""
        v = self.check()["verifier"]
        r = self.dossier / "README.md"
        text = re.sub(r"\d+ citations checked by a verifier, \d+ failed",
                      f"{v['checked']} citations checked by a verifier, {v['failed']} failed", r.read_text(encoding="utf-8"))
        r.write_text(text, encoding="utf-8")

    def test_close_settles_the_last_round_and_the_gate_passes(self):
        p = self.stall_after_last_round()
        before = self.errors(self.check(), "verifier")
        self.assertTrue(any("without an outcome" in e["msg"] for e in before), before)
        self.assertTrue(any("never verified" in e["msg"] for e in before), before)
        self.close()
        self.sync_trust()
        data = self.check()
        self.assertEqual(self.errors(data), [], data["items"])
        text = p.read_text(encoding="utf-8")
        self.assertIn("| [Gray area / To validate] | none |", text)  # the rule row keeps evidence: a gray tag
        self.assertIn("Round 4 claim: the call follows the guard [Gray area / To validate]", text)
        self.assertIn("Round 3 claim: the call follows the guard [Code: src/PayoutService.php:25 payout]", text)  # verified: untouched
        table = (self.dossier / ".checks" / "01-payouts.verify-4.md").read_text(encoding="utf-8")
        self.assertIn("| downgraded: citation removed, claim kept as [Gray area / To validate]", table)

    def test_a_mixed_line_keeps_its_verified_citation(self):
        self.rounds(last_row="| 1 | pass | | | | |\n")
        p = self.domain()
        line = "Round 2 claim: the call follows the guard [Code: src/PayoutService.php:25 payout]"
        # a citation added with no other word keeps the claim's words: the first verdict still holds
        p.write_text(p.read_text(encoding="utf-8").replace(line, line + " \x60src/PayoutService.php:22-24\x60"), encoding="utf-8")
        self.close()
        text = p.read_text(encoding="utf-8")
        self.assertIn(line, text)  # only the unverified citation is gone; no gray tag
        self.assertNotIn(line + " \x60src", text)
        self.sync_trust()
        self.assertEqual(self.errors(self.check()), [])

    def test_a_failed_citation_next_to_a_passing_one_is_removed_alone(self):
        cdir = self.rounds(last_row="| 1 | pass | | | | |\n| 2 | fail | x | not proven | narrow | |\n",
                           extra_line="Both checks run [Code: src/PayoutService.php:25 payout] and \x60src/PayoutService.php:22-24\x60")
        sheet = (cdir / "01-payouts.citations-4.md").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"^## \d+\. ", sheet, re.M)), 3, sheet)  # round-4 claim + both citations
        heads = re.findall(r"^## \d+\. .*$", sheet, re.M)  # entries follow the file's order
        (cdir / "01-payouts.verify-4.md").write_text(VERIFY_HEAD + "".join(
            f"| {i} | fail | x | not proven | narrow | |\n" if ":22-24" in h else f"| {i} | pass | | | | |\n"
            for i, h in enumerate(heads, 1)), encoding="utf-8")
        self.close()
        text = self.domain().read_text(encoding="utf-8")
        self.assertIn("Both checks run [Code: src/PayoutService.php:25 payout] and ", text)
        self.assertNotIn("and \x60src/PayoutService.php:22-24\x60", text)
        self.assertIn("the claim keeps its other verified citations", (cdir / "01-payouts.verify-4.md").read_text(encoding="utf-8"))
        self.sync_trust()
        self.assertEqual(self.errors(self.check()), [])

    def test_a_round_without_its_verifier_table_is_not_closed(self):
        self.rounds()
        (self.dossier / ".checks" / "01-payouts.verify-4.md").unlink()
        text = self.domain().read_text(encoding="utf-8")
        out = self.close("--all")
        self.assertIn("no verifier table yet", out)
        self.assertEqual(self.domain().read_text(encoding="utf-8"), text)

    def test_a_failed_external_citation_is_closed(self):
        cdir = self.rounds(extra_line="Library checks expiry [Code: firebase/php-jwt@v6.10.0:src/JWT.php:120-135]")
        n = len(re.findall(r"^## \d+\. ", (cdir / "01-payouts.citations-4.md").read_text(encoding="utf-8"), re.M))
        rows = {i: "| %d | pass | | | | |\n" % i for i in range(1, n + 1)}
        ext = [i for i, l in enumerate(re.findall(r"^## \d+\. .*$", (cdir / "01-payouts.citations-4.md").read_text(encoding="utf-8"), re.M), 1)
               if "php-jwt" in l][0]
        rows[ext] = "| %d | fail | x | not proven | narrow | |\n" % ext
        (cdir / "01-payouts.verify-4.md").write_text(VERIFY_HEAD + "".join(rows[i] for i in sorted(rows)), encoding="utf-8")
        self.close()
        self.assertIn("Library checks expiry [Gray area / To validate]", self.domain().read_text(encoding="utf-8"))
        self.sync_trust()
        self.assertEqual(self.errors(self.check()), [])

    def test_identical_claims_are_closed_on_the_entry_own_line(self):
        sys.path.insert(0, str(SCRIPTS))
        from close_dossier import close
        from dossier_lib import load_dossier
        dup = "Same claim twice [Code: src/PayoutService.php:25 payout]"
        cdir = self.rounds()
        p = self.domain()
        lines = p.read_text(encoding="utf-8").split("\n")
        r4 = next(i for i, l in enumerate(lines) if l.startswith("Round 4 claim"))
        lines[r4] = dup  # the round-4 entry now reads as `dup`, as does an earlier line
        lines.insert(r4 - 3, dup)
        p.write_text("\n".join(lines), encoding="utf-8")
        sheet = cdir / "01-payouts.citations-4.md"
        st = sheet.read_text(encoding="utf-8")
        claim = next(l for l in st.splitlines() if l.startswith("Claim: "))
        sheet.write_text(st.replace(claim, "Claim: Same claim twice").replace(
            re.search(r"01-payouts\.md:(\d+)", st).group(0), f"01-payouts.md:{r4 + 2}"), encoding="utf-8")
        close(load_dossier(self.dossier), False, False)
        text = p.read_text(encoding="utf-8").split("\n")
        self.assertEqual(text[r4 - 3], dup)  # the earlier copy is untouched
        self.assertEqual(text[r4 + 1], "Same claim twice [Gray area / To validate]")

    def test_a_failure_whose_line_was_reworded_gets_the_gone_outcome(self):
        cdir = self.rounds()
        p = self.domain()
        p.write_text(p.read_text(encoding="utf-8").replace("Round 4 claim: the call follows", "Round 4 claim: the call now follows"),
                     encoding="utf-8")
        self.close()
        self.assertIn("reworded or removed after this check", (cdir / "01-payouts.verify-4.md").read_text(encoding="utf-8"))
        self.assertIn("Round 4 claim: the call now follows the guard [Gray area / To validate]", p.read_text(encoding="utf-8"))
        self.sync_trust()
        self.assertEqual(self.errors(self.check()), [])

    def test_an_escaped_pipe_in_a_fail_row_survives(self):
        cdir = self.rounds(last_row="| 1 | fail | a \\| b claim | not proven | narrow | |\n")
        self.close()
        row = [l for l in (cdir / "01-payouts.verify-4.md").read_text(encoding="utf-8").splitlines() if l.startswith("| 1 ")][0]
        self.assertIn("a \\| b claim", row)
        self.assertTrue(row.rstrip().endswith("(closed after the last check) |"), row)

    def test_an_earlier_note_in_the_outcome_is_kept(self):
        cdir = self.rounds(last_row="| 1 | fail | x | not proven | narrow | fixed |\n")
        self.close()
        self.assertIn("; earlier note: fixed", (cdir / "01-payouts.verify-4.md").read_text(encoding="utf-8"))

    def test_dry_run_writes_nothing_and_a_second_run_finds_nothing(self):
        p = self.stall_after_last_round()
        table = self.dossier / ".checks" / "01-payouts.verify-4.md"
        text, ttext = p.read_text(encoding="utf-8"), table.read_text(encoding="utf-8")
        self.assertIn("would close 2 line(s)", self.close("--dry-run"))
        self.assertEqual(p.read_text(encoding="utf-8"), text)
        self.assertEqual(table.read_text(encoding="utf-8"), ttext)
        self.close()
        self.assertIn("nothing to close", self.close())

    def test_a_file_before_its_last_round_is_left_to_the_verifiers(self):
        self.add_round(2)
        (self.dossier / ".checks" / "01-payouts.verify-2.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        p = self.domain()
        p.write_text(p.read_text(encoding="utf-8") + "\nLate claim [Code: src/PayoutService.php:25 payout]\n", encoding="utf-8")
        self.assertIn("nothing to close", self.close())  # a third sheet is still due
        self.assertIn("closed 1 line(s)", self.close("--all"))

    def test_rewrite_line_drops_only_what_it_must(self):
        sys.path.insert(0, str(SCRIPTS))
        from close_dossier import rewrite_line
        both = {"?/a.py:1-2", "?/b.py:3-4"}
        self.assertEqual(rewrite_line("Paid twice (\x60a.py:1-2\x60, \x60b.py:3-4\x60).", 1, [], both), "Paid twice ([Gray area / To validate]).")
        self.assertEqual(rewrite_line("| R1 | rule | [Code: a.py:1-2], [Code: b.py:3-4] | x |", 1, [], both),
                         "| R1 | rule | [Gray area / To validate] | x |")
        self.assertEqual(rewrite_line("[Gray area / To validate] guess \x60a.py:1-2\x60", 1, [], both), "[Gray area / To validate] guess")
        self.assertEqual(rewrite_line("Calls \x60save()\x60 once [Code: a.py:1-2]", 1, [], both), "Calls \x60save()\x60 once [Gray area / To validate]")
        self.assertEqual(rewrite_line("A [Code: a.py:1-2] and \x60b.py:3-4\x60 here", 1, [], {"?/b.py:3-4"}), "A [Code: a.py:1-2] and  here")
        self.assertEqual(rewrite_line("no citation here", 1, [], both), "no citation here")


class GateUnchangedLineTests(RoundCapTests):
    def test_a_fixed_outcome_on_an_unchanged_line_is_refused_after_a_delta_sheet(self):
        p = self.dossier / "domains" / "01-payouts.md"
        line = "Two sources [Code: src/PayoutService.php:25 payout]"
        p.write_text(p.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")
        self.check("--extract-dir", ".checks")
        cdir = self.dossier / ".checks"
        (cdir / "01-payouts.verify-2.md").write_text(VERIFY_HEAD + "| 1 | pass | | | | |\n", encoding="utf-8")
        p.write_text(p.read_text(encoding="utf-8").replace(line, line + " and \x60src/PayoutService.php:22-24\x60"), encoding="utf-8")
        self.check("--extract-dir", ".checks")  # the delta holds only the new citation
        (cdir / "01-payouts.verify-3.md").write_text(VERIFY_HEAD + "| 1 | fail | x | y | z | fixed: narrowed to L22-L24 |\n",
                                                    encoding="utf-8")
        self.assertTrue(any("unchanged since the sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))

    def test_a_fixed_outcome_on_an_unchanged_external_citation_is_refused(self):
        p = self.dossier / "domains" / "01-payouts.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nLibrary checks expiry [Code: firebase/php-jwt@v6.10.0:src/JWT.php:120-135]\n",
                     encoding="utf-8")
        self.check("--extract-dir", ".checks")
        (self.dossier / ".checks" / "01-payouts.verify-2.md").write_text(
            VERIFY_HEAD + "| 1 | fail | x | y | z | fixed: narrowed to L120-L125 |\n", encoding="utf-8")
        self.assertTrue(any("unchanged since the sheet" in e["msg"] for e in self.errors(self.check(), "verifier")))


class ScannerFriendlySourceTests(unittest.TestCase):
    def test_no_literal_backtick_in_string_literals(self):
        """Skill security scanners parse Python like shell: a backtick in a string literal opens a command
        substitution they cannot close. Write it as \\x60 (see check_dossier.py)."""
        import io
        import tokenize
        kinds = {tokenize.STRING} | {getattr(tokenize, n) for n in ("FSTRING_MIDDLE", "TSTRING_MIDDLE") if hasattr(tokenize, n)}
        for path in (SCRIPTS / "check_dossier.py", Path(__file__)):
            src = path.read_text(encoding="utf-8")
            hits = [t.start[0] for t in tokenize.generate_tokens(io.StringIO(src).readline)
                    if t.type in kinds and chr(96) in t.string]
            self.assertEqual(hits, [], f"{path.name}: literal backtick in a string at lines {hits}")


if __name__ == "__main__":
    unittest.main()
