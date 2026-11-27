"""Tests for evals/score.py: the strict recall matcher, run overlap and impact rates.

Run: python -m unittest discover -s evals/tests
"""
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import score  # noqa: E402

FINDING = {"id": "V1", "title": "limit read from its name", "keywords": [["limit"], ["5 minutes", "300"]],
           "anchor_lines": [{"file": "app/Jobs/Cleanup.php", "lines": [40, 44]}]}


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def readme(self, body: str):
        (self.root / "README.md").write_text(body, encoding="utf-8")

    def test_keywords_and_anchor_on_nearby_line_is_found(self):
        self.readme("# X\n\nThe cleanup limit is 5 minutes.\n\nSee code.\n")
        cites = [("app/Jobs/Cleanup.php", 41, 43, "README.md", 5)]  # two lines below the keyword line
        [r] = score.match_findings(self.root, [FINDING], cites)
        self.assertTrue(r["found"], r)

    def test_anchor_cited_for_another_claim_does_not_count(self):
        self.readme("# X\n\nThe cleanup limit is 5 minutes.\n\n\n\n\n\nOther claim.\n")
        cites = [("app/Jobs/Cleanup.php", 41, 43, "README.md", 9)]  # six lines away
        [r] = score.match_findings(self.root, [FINDING], cites)
        self.assertFalse(r["found"])
        self.assertTrue(r["keyword_match"])  # reported as a look-alike

    def test_anchor_matches_on_path_not_file_name(self):
        self.readme("# X\n\nThe cleanup limit is 5 minutes.\n")
        for path, found in [("repo/app/Jobs/Cleanup.php", True), ("app/Jobs/Cleanup.php", True),
                            ("Jobs/Cleanup.php", True), ("other/Jobs2/Cleanup.php", False),
                            ("Cleanup.php", False)]:
            cites = [(path, 41, 43, "README.md", 3)]
            self.assertEqual(score.match_findings(self.root, [FINDING], cites)[0]["found"], found, path)

    def test_anchor_outside_the_seeded_lines_does_not_count(self):
        self.readme("# X\n\nThe cleanup limit is 5 minutes.\n")
        cites = [("app/Jobs/Cleanup.php", 80, 90, "README.md", 3)]
        self.assertFalse(score.match_findings(self.root, [FINDING], cites)[0]["found"])

    def test_every_keyword_group_must_match_one_line(self):
        self.readme("# X\n\nThe cleanup limit.\n5 minutes elsewhere.\n")
        cites = [("app/Jobs/Cleanup.php", 41, 43, "README.md", 3), ("app/Jobs/Cleanup.php", 41, 43, "README.md", 4)]
        self.assertFalse(score.match_findings(self.root, [FINDING], cites)[0]["keyword_match"])

    def test_thousands_separators_are_normalised(self):
        f = {"id": "V2", "title": "cap", "keywords": [["80000000"]]}
        self.readme("# X\n\nA cap of 80,000,000 cents.\n")
        self.assertTrue(score.match_findings(self.root, [f], [])[0]["found"])
        self.readme("# X\n\nA cap of 80 000 000 cents.\n")
        self.assertTrue(score.match_findings(self.root, [f], [])[0]["found"])

    def test_finding_without_anchor_lines_needs_keywords_only(self):
        f = {"id": "V3", "title": "x", "keywords": [["double payout"]]}
        self.readme("# X\n\nA double payout on retry.\n")
        self.assertTrue(score.match_findings(self.root, [f], [])[0]["found"])

    def test_overlap_counts_shared_files_and_ranges(self):
        a = [("src/A.php", 10, 20, "README.md", 1), ("src/B.php", 1, 5, "README.md", 2)]
        b = [("other/A.php", 15, 25, "README.md", 1)]
        o = score.overlap(a, b)
        self.assertEqual(o["cited_file_jaccard"], 0.5)
        self.assertEqual((o["ranges_a_in_b"], o["ranges_b_in_a"]), (0.5, 1.0))

    def test_unknown_and_unbounded_impact_rates(self):
        self.readme("# X\n\n## 0. Risks\n\n| ID | Risk | Impact |\n|---|---|---|\n"
                    "| R1 | a | unknown |\n| R2 | b | unknown; at most 1 200 € per day |\n| R3 | c | 3 orders |\n| R4 | d | high |\n")
        unknown, unbounded = score.unknown_rate(self.root)
        self.assertEqual(unknown, 0.5)
        self.assertEqual(unbounded, 0.5)  # R1 and R4 give no exposure; R2 is bounded, R3 is a number

    def test_anchor_counts_up_to_three_lines_from_the_claim(self):
        body = "# X\n\nThe cleanup limit is 5 minutes.\n" + "\n" * 6
        self.readme(body)
        near = [("app/Jobs/Cleanup.php", 41, 43, "README.md", 6)]  # three lines below the claim on line 3
        far = [("app/Jobs/Cleanup.php", 41, 43, "README.md", 7)]  # four lines below
        self.assertTrue(score.match_findings(self.root, [FINDING], near)[0]["found"])
        self.assertFalse(score.match_findings(self.root, [FINDING], far)[0]["found"])


class ExpectationTests(unittest.TestCase):
    RUN = {"check_errors": 0, "unbounded_impact_rate": 0.0, "recall": 0.667,
           "verifier": {"tables": 1, "open": 0, "failed": 3}}

    def test_all_pass(self):
        exp = score.expectations(self.RUN, {"recall": 0.667}, 0.5)
        self.assertTrue(all(e["pass"] for e in exp), exp)
        self.assertEqual(len(exp), 5)

    def test_failures_and_not_applicable(self):
        run = dict(self.RUN, check_errors=None, unbounded_impact_rate=None, verifier={"tables": 0})
        exp = {e["expectation"]: e["pass"] for e in score.expectations(run, {"recall": 1.0})}
        self.assertIs(exp["0 check errors"], False)  # a crashed check is a failure
        self.assertIsNone(exp["every unknown impact states its exposure"])  # no README: n/a, not a pass
        self.assertIsNone(exp["every verifier failure resolved"])
        self.assertIs(exp["recall >= baseline"], False)

    def test_unbounded_impact_open_failure_and_recall_floor_fail(self):
        run = dict(self.RUN, unbounded_impact_rate=0.25, verifier={"tables": 1, "open": 2, "failed": 3})
        exp = {e["expectation"]: e["pass"] for e in score.expectations(run, {"recall": 0.5}, 0.8)}
        self.assertIs(exp["every unknown impact states its exposure"], False)
        self.assertIs(exp["every verifier failure resolved"], False)
        self.assertIs(exp["recall >= baseline"], True)
        self.assertIs(exp["recall >= 0.8"], False)


if __name__ == "__main__":
    unittest.main()
