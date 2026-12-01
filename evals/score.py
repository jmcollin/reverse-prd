#!/usr/bin/env python3
"""Score a reverse-prd dossier for the skill evals.

Usage:
  python evals/score.py --dossier D --expected evals/expected/<case>.json [--compare D2] [--baseline B] [--json]

Every run is checked against the case's expectations (see `expectations()`): 0 check errors,
every unknown impact bounded, every verifier failure resolved, and, when given, recall at least
the no-skill baseline's (--baseline) or a floor (--min-recall). The exit code is 1 when one fails.

Metrics
  citation_validity   share of citations that resolve at the audited commit, are at most
                      40 lines wide and match their symbol / extract (scripts/check_dossier.py)
  check_errors        errors reported by check_dossier.py (structure, status, PII, Mermaid…)
  recall              expected findings matched: every keyword group of a finding must
                      match one line of the dossier (README + domain files + shared.md);
                      `anchor_cited` says whether its anchor file is cited anywhere
  overlap (--compare) run-to-run agreement with another dossier of the same case:
                      cited-file Jaccard, cited-range agreement, findings found by both
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from dossier_lib import FileSource, iter_citations, load_dossier, read_text, suffix_matches  # noqa: E402


def dossier_files(root: Path) -> list[Path]:
    files = [root / "README.md", root / "shared.md", root / "sweep.md", *sorted((root / "domains").glob("*.md"))]
    return [f for f in files if f.is_file()]


def dossier_lines(root: Path) -> list[tuple[str, int, str]]:
    """(file name, 1-based line, text) for every line of the dossier."""
    return [(f.name, i, line) for f in dossier_files(root) for i, line in enumerate(read_text(f).splitlines(), 1)]


def same_file(cited: str, anchor: str) -> bool:
    """Same file when one path ends with the other, whole segments only: `repo/app/x.py` is
    `app/x.py`, a different `other/x.py` is not. A bare file name on the dossier side is not enough."""
    c, a = cited.strip("./").split("/"), anchor.strip("./").split("/")
    if len(c) >= len(a):
        return c[-len(a):] == a
    return len(c) >= 2 and a[-len(c):] == c


def match_findings(root: Path, expected: list[dict], cites: list[tuple]) -> list[dict]:
    """A finding is found when one dossier line matches every keyword group and, when the finding
    gives `anchor_lines`, a citation overlapping those lines sits on that line or within 3 lines of
    it (keywords alone match look-alikes, and an anchor cited for another claim proves nothing)."""
    norm = lambda s: re.sub(r"(?<=\d)[,.\s\u202f\u00a0](?=\d{3}\b)", "", s.lower())  # 80,000,000 = 80000000
    lines = [(f, n, norm(text)) for f, n, text in dossier_lines(root)]
    cited_files = {c[0] for c in cites}
    results = []
    for e in expected:
        groups = [[k.lower() for k in g] for g in e["keywords"]]
        hits = [(f, n, l) for f, n, l in lines if all(any(k in l for k in g) for g in groups)]
        anchors = e.get("anchors", [])
        anchor_cited = any(any(c.endswith(a) for c in cited_files) for a in anchors) if anchors else None
        found_line, lines_hit = (hits[0] if hits else None), None
        if e.get("anchor_lines"):
            def near(f, n):
                return any(cf == f and abs(cn - n) <= 3 and same_file(p, a["file"])
                           and l1 <= a["lines"][1] and a["lines"][0] <= l2
                           for a in e["anchor_lines"] for p, l1, l2, cf, cn in cites)
            good = [h for h in hits if near(h[0], h[1])]
            lines_hit = bool(good)
            found_line = good[0] if good else found_line
        found = bool(hits) and lines_hit is not False
        results.append({"id": e["id"], "title": e["title"], "found": found,
                        "keyword_match": bool(hits), "anchor_cited": anchor_cited,
                        "anchor_lines_cited": lines_hit,
                        "evidence": found_line[2][:200] if found_line else None})
    return results


def citations(root: Path) -> list[tuple]:
    d = load_dossier(root)
    files = [x for x in dossier_files(root)]  # README too: a triage README cites the code it states
    out = []
    for f in files:
        found = list(iter_citations(f, d.repos))
        out += [(c.path, c.l1, c.l2, f.name, c.line) for c in found]
        # free-form reports (the baseline) write "`a.php:47-49`, `:97-103`": the bare range reuses the last path
        last_path = {}
        for c in found:
            last_path.setdefault(c.line, c.path)
        for n, line in enumerate(read_text(f).splitlines(), 1):
            if n in last_path:
                for m in re.finditer(r"`:(\d+)(?:\s*[-–]\s*(\d+))?`", line):
                    out.append((last_path[n], int(m.group(1)), int(m.group(2) or m.group(1)), f.name, n))
    return out


def norm_file(p: str) -> str:
    return p.split("/")[-1]


def overlap(a: list, b: list) -> dict:
    fa, fb = {norm_file(x[0]) for x in a}, {norm_file(x[0]) for x in b}
    jac = len(fa & fb) / len(fa | fb) if fa | fb else 0.0

    def agree(xs, ys):
        if not xs:
            return 0.0
        hit = 0
        for f, l1, l2, *_ in xs:
            if any(norm_file(f) == norm_file(g) and l1 <= m2 and m1 <= l2 for g, m1, m2, *_ in ys):
                hit += 1
        return hit / len(xs)

    return {"cited_file_jaccard": round(jac, 3), "ranges_a_in_b": round(agree(a, b), 3),
            "ranges_b_in_a": round(agree(b, a), 3), "files_a": len(fa), "files_b": len(fb)}


def run_check(root: Path) -> dict:
    out = subprocess.run([sys.executable, str(HERE.parent / "scripts" / "check_dossier.py"), str(root), "--json"],
                         capture_output=True)
    try:
        return json.loads(out.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        print(f"check_dossier.py failed on {root}:\n{out.stderr.decode('utf-8', errors='replace')[:2000]}", file=sys.stderr)
        return {"errors": None, "warnings": None, "citations": {}, "items": [], "crashed": True}


def unknown_rate(root: Path):
    """Share of risk-matrix impacts that are 'unknown', and of those with no exposure stated either."""
    readme = root / "README.md"
    if not readme.is_file():
        return None, None
    from dossier_lib import find_section, sections, tables
    text = read_text(readme)
    sec = find_section(sections(text), "0.")
    cells = []
    for t in tables(sec.lines) if sec else []:
        ci = t.col("impact")
        if ci is not None:
            cells += [c[ci] for _, c in t.rows if ci < len(c)]
    if not cells:
        return None, None
    from check_dossier import impact_bounded
    unknown = round(sum("unknown" in c.lower() for c in cells) / len(cells), 3)
    unbounded = round(sum(not impact_bounded(c) for c in cells) / len(cells), 3)
    return unknown, unbounded


def readme_only_validity(root: Path) -> dict:
    """Resolution and width of README citations, for a report that has no domain files."""
    d = load_dossier(root)
    stats = {"total": 0, "valid": 0}
    for c in iter_citations(d.readme, d.repos):
        stats["total"] += 1
        src = FileSource.get(c.repo) if c.repo else None
        code = src.lines(c.path) if src else None
        if code is None and c.repo:
            m = suffix_matches(c.repo, c.path)
            code = src.lines(m[0]) if len(m) == 1 else None
        if code is not None and c.l2 <= len(code) and c.width <= 40:
            stats["valid"] += 1
    return stats


def score(root: Path, expected: list[dict]) -> dict:
    check = run_check(root)
    cs = check.get("citations", {})
    total = cs.get("total", 0)
    if not total and not load_dossier(root).domain_files:
        cs = readme_only_validity(root)
        total = cs["total"]
    cites = citations(root)
    findings = match_findings(root, expected, cites)
    found = sum(f["found"] for f in findings)
    return {
        "dossier": str(root),
        "citation_validity": round(cs.get("valid", 0) / total, 3) if total else None,
        "citations": cs,
        "check_errors": check.get("errors"),
        "check_warnings": check.get("warnings"),
        "error_kinds": sorted({i["check"] for i in check.get("items", []) if i["level"] == "ERROR"}),
        "recall": round(found / len(expected), 3) if expected else None,
        "verifier": check.get("verifier"),
        "verifier_fail_rate": (round(check["verifier"]["failed"] / check["verifier"]["checked"], 3)
                               if check.get("verifier") and check["verifier"].get("checked") else None),
        "unknown_impact_rate": unknown_rate(root)[0],
        "unbounded_impact_rate": unknown_rate(root)[1],
        "findings": findings,
        "domains": check.get("domains", []),
    }


def expectations(res: dict, base: dict = None, min_recall: float = None) -> list:
    """The checks evals.json names, evaluated on a scored run. An expectation that does not apply
    (no README, no verifier table) is reported as such, never as a pass."""
    out = [("0 check errors", res["check_errors"] == 0, str(res["check_errors"]))]
    ub = res.get("unbounded_impact_rate")
    out.append(("every unknown impact states its exposure", ub == 0 if ub is not None else None, str(ub)))
    v = res.get("verifier") or {}
    out.append(("every verifier failure resolved", v.get("open") == 0 if v.get("tables") else None,
                f"{v.get('open')} open of {v.get('failed')}" if v.get("tables") else "no verifier table"))
    if base is not None:
        out.append(("recall >= baseline", (res["recall"] or 0) >= (base["recall"] or 0), f"{res['recall']} vs {base['recall']}"))
    if min_recall is not None:
        out.append((f"recall >= {min_recall}", (res["recall"] or 0) >= min_recall, str(res["recall"])))
    return [{"expectation": n, "pass": ok, "value": val} for n, ok, val in out]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dossier", required=True)
    ap.add_argument("--expected", required=True)
    ap.add_argument("--compare")
    ap.add_argument("--baseline", help="no-skill report of the same case: recall must be at least its recall")
    ap.add_argument("--min-recall", type=float, help="recall floor of the case (evals.json)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    exp = json.loads(Path(args.expected).read_text(encoding="utf-8"))
    res = score(Path(args.dossier).resolve(), exp["findings"])
    if args.compare:
        other = score(Path(args.compare).resolve(), exp["findings"])
        a, b = {f["id"] for f in res["findings"] if f["found"]}, {f["id"] for f in other["findings"] if f["found"]}
        res["compare"] = {"dossier": args.compare, "recall": other["recall"],
                          "citation_validity": other["citation_validity"],
                          "findings_both": sorted(a & b), "only_this": sorted(a - b), "only_other": sorted(b - a),
                          **overlap(citations(Path(args.dossier)), citations(Path(args.compare)))}
    base = score(Path(args.baseline).resolve(), exp["findings"]) if args.baseline else None
    res["expectations"] = expectations(res, base, args.min_recall)
    status = 1 if any(e["pass"] is False for e in res["expectations"]) else 0
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return status
    print(f"Case: {exp['case']} — {res['dossier']}")
    print(f"  citation validity: {res['citation_validity']}  ({res['citations']})")
    print(f"  check errors: {res['check_errors']} ({', '.join(res['error_kinds']) or 'none'}) · warnings: {res['check_warnings']}")
    print(f"  recall: {res['recall']} · verifier fail rate: {res['verifier_fail_rate']} · unknown impacts: {res['unknown_impact_rate']} (without exposure: {res['unbounded_impact_rate']})")
    for f in res["findings"]:
        mark = "x" if f["found"] else " "
        anchor = "" if f["anchor_cited"] is None else (" · anchor cited" if f["anchor_cited"] else " · anchor NOT cited")
        if f["anchor_lines_cited"] is not None:
            anchor += " · anchor lines cited" if f["anchor_lines_cited"] else " · anchor lines NOT cited"
        if f["keyword_match"] and not f["found"]:
            anchor += " (keywords matched a look-alike)"
        print(f"   [{mark}] {f['id']} {f['title']}{anchor}")
    if "compare" in res:
        c = res["compare"]
        print(f"  vs {c['dossier']}: recall {c['recall']} · validity {c['citation_validity']}")
        print(f"     findings both {c['findings_both']} · only this {c['only_this']} · only other {c['only_other']}")
        print(f"     cited-file Jaccard {c['cited_file_jaccard']} · ranges this→other {c['ranges_a_in_b']} · other→this {c['ranges_b_in_a']}")
    for e in res.get("expectations", []):
        print(f"  {'n/a ' if e['pass'] is None else 'PASS' if e['pass'] else 'FAIL'}  {e['expectation']} ({e['value']})")
    return status


if __name__ == "__main__":
    sys.exit(main())
