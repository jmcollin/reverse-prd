#!/usr/bin/env python3
"""Diff mode: which domains of an existing dossier must be re-audited.

Usage:
  python diff_domains.py <dossier_dir> [--repo name=path ...] [--to REV] [--json]

For each repo of the phase0.md Snapshot, lists the files changed between the recorded
commit and REV (default HEAD), then maps them to:
  - domains whose citations point at a changed file (cited lines may have moved),
  - domains whose Phase 0 leads or boundary name a changed path,
  - shared.md facts whose evidence changed (to mark `stale`),
  - domains whose absence searches ran over a changed scope,
  - domains that rely on a rule of a re-audited domain or on a stale shared.md fact, or whose
    files sit next to changed code no domain cites (CHECK),
  - changed files no domain cites or owns (possible new behaviour, for the user to triage):
    production code first, each with the domain whose files sit in the same directory
    tree, then tests and CI files as counts.
A domain with none of these keeps its file as is; its citations stay valid at the old commit.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dossier_lib import git, iter_citations, load_dossier, read_text, tables  # noqa: E402

# any language: a file is code unless it is documentation or a binary asset; lockfiles and build
# files count (a dependency bump changes behaviour)
NON_CODE = re.compile(r"\.(?:md|markdown|rst|txt|adoc|png|jpe?g|gif|svg|ico|webp|bmp|pdf|woff2?|ttf|otf|eot|mp[34]|mov|zip|gz|tgz)$", re.I)
FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,10}$")
BUILD_FILES = re.compile(r"(?:^|/)(?:Dockerfile|Makefile|Jenkinsfile|Procfile|Gemfile|Rakefile|Justfile|BUILD|WORKSPACE)$")


class _CodePath:
    """`CODE_EXT.search(path)`: true for a source, config, build or lock file in any language."""

    @staticmethod
    def search(path: str) -> bool:
        return bool((FILE_EXT.search(path) and not NON_CODE.search(path)) or BUILD_FILES.search(path))


CODE_EXT = _CodePath()


def phase0_leads(dossier) -> dict:
    """Domain number -> path-like tokens from the Phase 0 domain table (leads and boundary)."""
    leads = defaultdict(set)
    if not dossier.phase0.is_file():
        return leads
    for t in tables(read_text(dossier.phase0).splitlines()):
        cn = t.col("#")
        cols = [c for c in (t.col("entry points"), t.col("owns")) if c is not None]
        if cn is None or not cols:
            continue
        for _, cells in t.rows:
            m = re.match(r"\D*(\d{1,2})", cells[cn]) if cn < len(cells) else None
            if not m:
                continue
            num = m.group(1).zfill(2)
            for c in cols:
                if c < len(cells):
                    for tok in re.findall(r"`([^`]+)`", cells[c]):
                        if "/" in tok or CODE_EXT.search(tok):
                            leads[num].add(tok.strip().rstrip("/"))
    return leads


TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|e2e|acceptance|fixtures|spec|testdata|benches)/"
                       r"|[.-](spec|test|integration-spec|e2e-spec)\.[a-z]+$"  # a.spec.ts, a.test.js
                       r"|_(test|spec)\.[a-z]+$"                                # Go a_test.go, Python a_test.py, Ruby a_spec.rb
                       r"|(^|/)test_[^/]+\.py$"                                 # Python test_a.py
                       r"|(^|/)[^/]+Tests?\.(java|kt|cs|swift|php)$", re.I)     # FooTest.java, FooTests.cs
CI_PATH = re.compile(r"^(\.github|\.gitlab|\.circleci)/|(^|/)Jenkinsfile$")


def kind_of(path: str) -> str:
    if CI_PATH.search(path):
        return "ci"
    return "test" if TEST_PATH.search(path) else "code"


def parts(path: str) -> list:
    return [s for s in path.split("/") if s]


def common_depth(a: list, b: list) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def nearest_domains(path: str, domain_dirs: dict) -> list:
    """Domains whose cited or lead files share the deepest directory with `path` (repo-qualified).
    The shared directory must be at least two levels below the repo root and deeper than what
    the file shares with every domain (an app root that all domains share says nothing)."""
    f = parts(path)[:-1]
    depth = {n: max((common_depth(f, x) for x in dirs), default=0) for n, dirs in domain_dirs.items()}
    if not depth:
        return []
    best, floor = max(depth.values()), (min(depth.values()) if len(depth) > 1 else 0)
    if best < 3 or best <= floor:
        return []
    return [(n, "/".join(f[1:best])) for n, d in depth.items() if d == best]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dossier")
    ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--to", default="HEAD")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    dossier = load_dossier(Path(args.dossier), dict(r.split("=", 1) for r in args.repo))
    result = {"repos": [], "domains": {}, "shared_stale": [], "uncovered_changes": []}
    changed: dict[str, set] = {}
    for r in dossier.repos:
        code, new = git(r.path, "rev-parse", args.to)
        code2, out = git(r.path, "diff", "--name-only", "--no-renames", f"{r.sha}..{args.to}")
        if code or code2:
            print(f"cannot diff {r.name}: {out.strip() or new.strip()}", file=sys.stderr)
            return 2
        files = {l.strip() for l in out.splitlines() if l.strip()}
        changed[r.name] = files
        result["repos"].append({"name": r.name, "from": r.sha, "to": new.strip(), "changed_files": len(files)})

    leads = phase0_leads(dossier)
    touched_by_any: set = set()
    domain_dirs: dict = {}
    for p in dossier.domain_files:
        num = p.name[:2]
        hits_cite, hits_lead = set(), set()
        dirs = domain_dirs.setdefault(p.name, [])
        for c in iter_citations(p, dossier.repos):
            if c.repo and c.path in changed.get(c.repo.name, set()):
                hits_cite.add(f"{c.repo.name}/{c.path}" if len(dossier.repos) > 1 else c.path)
            if c.repo:
                touched_by_any.add((c.repo.name, c.path))
                dirs.append([c.repo.name] + parts(c.path)[:-1])
        for repo_name in changed:
            for lead in leads.get(num, ()):
                lp = parts(lead.split(":")[0])
                dirs.append([repo_name] + (lp[:-1] if CODE_EXT.search(lead.split(":")[0]) else lp))
        for repo_name, files in changed.items():
            for f in files:
                for lead in leads.get(num, ()):
                    lead_path = lead.split(":")[0]
                    if f == lead_path or f.startswith(lead_path + "/") or (CODE_EXT.search(lead_path) and f.endswith("/" + lead_path)):
                        hits_lead.add(f)
                        touched_by_any.add((repo_name, f))
        # absence evidence: a search over a scope that changed may no longer hold
        searches = []
        for m in re.finditer(r"\[Search:\s*([^\]]*?)\s+in\s+`?([^`\]→]+?)`?\s*(?:→[^\]]*)?\]", read_text(p)):
            scope = m.group(2).strip().strip("/")
            if any(f == scope or f.startswith(scope + "/") for files in changed.values() for f in files):
                searches.append(f"{m.group(1).strip()} in {scope}")
        text = read_text(p)
        result["domains"][p.name] = {
            "reaudit": bool(hits_cite or hits_lead or searches),
            "uses": sorted(set(re.findall(r"\b(R\d{2}\.\d+|S\d+)\b", text)) - {r for r in re.findall(r"\bR\d{2}\.\d+\b", text) if r[1:3] == num}),
            "cited_files_changed": sorted(hits_cite),
            "lead_paths_changed": sorted(hits_lead - {h.split("/", 1)[-1] for h in hits_cite}),
            "searches_to_rerun": searches,
        }

    if dossier.shared.is_file():
        for c in iter_citations(dossier.shared, dossier.repos):
            if c.repo and c.path in changed.get(c.repo.name, set()):
                line = read_text(dossier.shared).splitlines()[c.line - 1]
                sid = re.search(r"\|\s*(S\d+)\s*\|", line)
                result["shared_stale"].append({"fact": sid.group(1) if sid else f"line {c.line}", "file": c.path})
            if c.repo:
                touched_by_any.add((c.repo.name, c.path))

    # a domain that relies on a re-audited domain's rule or on a stale shared fact must be checked too
    reaudited = {name[:2] for name, d in result["domains"].items() if d["reaudit"]}
    nearby: dict = {}
    for repo_name, files in changed.items():
        for f in sorted(files):
            if (repo_name, f) not in touched_by_any and CODE_EXT.search(f) and kind_of(f) == "code":
                for n, _ in nearest_domains(f"{repo_name}/{f}", domain_dirs):
                    nearby.setdefault(n, []).append(f)
    stale = {s["fact"] for s in result["shared_stale"]}
    for name, d in result["domains"].items():
        deps = [u for u in d.pop("uses") if (u.startswith("R") and u[1:3] in reaudited) or u in stale]
        d["depends_on_changed"] = deps
        d["changed_code_nearby"] = nearby.get(name, [])
        d["check"] = bool(deps or d["changed_code_nearby"]) and not d["reaudit"]

    for repo_name, files in changed.items():
        for f in sorted(files):
            if (repo_name, f) not in touched_by_any and CODE_EXT.search(f) and not f.startswith("docs/"):
                kind = kind_of(f)
                near = nearest_domains(f"{repo_name}/{f}", domain_dirs) if kind == "code" else []
                result["uncovered_changes"].append({"file": f"{repo_name}/{f}", "kind": kind,
                                                    "near": [{"domain": n, "shares": s} for n, s in near]})
    result["uncovered_changes"].sort(key=lambda u: ({"code": 0, "test": 1, "ci": 2}[u["kind"]], not u["near"], u["file"]))

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    for r in result["repos"]:
        print(f"{r['name']}: {r['from'][:10]} → {r['to'][:10]} · {r['changed_files']} file(s) changed")
    print("\nDomains:")
    for name, d in result["domains"].items():
        verdict = "RE-AUDIT" if d["reaudit"] else "CHECK" if d["check"] else "unchanged (no cited file, lead, search or dependency changed)"
        print(f"  {name:<40} {verdict}")
        if d["depends_on_changed"]:
            print(f"      relies on changed facts: {', '.join(d['depends_on_changed'])} — re-read the claims that use them")
        if d["check"] and d["changed_code_nearby"]:
            print(f"      changed code next to its files ({len(d['changed_code_nearby'])}), e.g. {d['changed_code_nearby'][0]} — read it for new behaviour")
        for f in d["cited_files_changed"]:
            print(f"      cited file changed: {f}")
        for f in d["lead_paths_changed"][:10]:
            print(f"      lead path changed:  {f}")
        for s in d["searches_to_rerun"]:
            print(f"      absence search to re-run (its scope changed): {s}")
    if result["shared_stale"]:
        print("\nshared.md facts to mark stale:")
        for s in result["shared_stale"]:
            print(f"  {s['fact']} ({s['file']})")
    unc = result["uncovered_changes"]
    code = [u for u in unc if u["kind"] == "code"]
    if code:
        print(f"\nChanged production code no domain cites or owns ({len(code)}) — triage with the user;"
              " a file next to a domain's files usually belongs to it (re-read it in that domain's re-audit):")
        for u in code[:40]:
            near = ", ".join(n["domain"] for n in u["near"])
            where = f" (shares {u['near'][0]['shares']}/)" if u["near"] else ""
            print(f"  {u['file']}" + (f"   → near {near}{where}" if near else "   → no domain nearby (possible new behaviour)"))
        if len(code) > 40:
            print(f"  … {len(code) - 40} more (use --json)")
    others = [u for u in unc if u["kind"] != "code"]
    if others:
        tests = sum(u["kind"] == "test" for u in others)
        print(f"\nAlso changed, not product behaviour: {tests} test file(s), {len(others) - tests} CI file(s) (use --json to list them).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
