#!/usr/bin/env python3
"""Close the evidence check of a reverse-prd dossier, mechanically.

Usage:
  python close_dossier.py <dossier_dir> [--all] [--dry-run] [--repo name=path ...]

After the last check of a file (first check + three re-checks, each with its verifier table),
two things block delivery and no further verifier may be run:
- a citation no verdict covers (its line was added, moved or reworded after the last sheet);
- a `fail` row of a verifier table without an outcome.

This script settles both without judgment. It removes exactly those citations from their line:
- when the line keeps other citations, their verdicts still hold (the claim's words do not change);
- when none is left, the line is tagged `[Gray area / To validate]`: the claim stays, marked as
  not proven.
Each open `fail` row gets a `downgraded: …` outcome that says which of the two was done. It never
rewrites a claim, never touches a citation whose pass verdict still covers its line, and never runs or replaces a
verifier. Run it once, then `check_dossier.py`; whatever is left is listed by the check.

By default only files whose fourth sheet has its verifier table are closed. `--all` also closes
files at an earlier round (use it only when the run must stop, and say so in the trust block).
A file whose latest sheet has no verifier table yet is never closed: its verifier comes first.
Exit code: 0 when done (or nothing to close), 2 on bad input.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dossier_lib import (  # noqa: E402
    citation_spans, domain_meta, is_placeholder_row, line_citations, load_dossier, outside_fence_mask,
    read_text, tables,
)
from check_dossier import (  # noqa: E402
    MAX_SHEETS, VERIFIER_OUTCOMES, VERIFY_NAME, Report, cell_value, check_citations, cite_key,
    rounds_of, sheet_keys, sheet_lines, sheet_path, verified_keys, verify_path,
)

GRAY = "[Gray area / To validate]"
HOLE = "\x00"
OUTCOME_GRAY = f"downgraded: citation removed, claim kept as {GRAY} (closed after the last check)"
OUTCOME_KEPT = "downgraded: citation removed, the claim keeps its other verified citations (closed after the last check)"
OUTCOME_GONE = "downgraded: the cited line was reworded or removed after this check (closed after the last check)"


def where_of(c) -> str:
    """The cited-code half of a citation key, as the gate writes it."""
    return cite_key(c)[0] if (c.external or c.repo is not None) else f"?/{c.path}:{c.l1}-{c.l2}"


def same_code(a: str, b: str) -> bool:
    """Two cited-code strings name the same lines (a bare file name matches its resolved path)."""
    if a == b:
        return True
    pa, _, ra = a.rpartition(":")
    pb, _, rb = b.rpartition(":")
    return ra == rb and pa.split("/")[-1] == pb.split("/")[-1]


def rewrite_line(line: str, line_no: int, repos: list, drop: set) -> str:
    """Remove the citations whose cited code is in `drop`. When no citation is left, tag the line
    gray and drop the separators the removal left empty, only next to what was removed."""
    spans = citation_spans(line)
    doomed = []
    for a, b in spans:
        codes = [where_of(c) for c in line_citations(None, line_no, line[a:b], repos)]
        if codes and any(same_code(code, d) for code in codes for d in drop):
            doomed.append((a, b))
    if not doomed:
        return line
    if len(doomed) < len(spans):
        # partial: exact removal keeps the claim's words, so the remaining verdicts still cover it
        for a, b in reversed(doomed):
            line = line[:a] + line[b:]
        return line
    for a, b in reversed(doomed):
        line = line[:a] + HOLE + line[b:]
    line = re.sub(HOLE + r"(?:[ \t]*(?:[,;]|\band\b)?[ \t]*" + HOLE + r")+", HOLE, line)  # adjacent holes → one
    if GRAY in line:
        line = re.sub(r"\(\s*" + HOLE + r"\s*\)", HOLE, line)
        line = re.sub(r"[ \t]*" + HOLE, "", line)
    else:
        line = line.replace(HOLE, GRAY)
    return line.rstrip()


def required_files(dossier) -> dict:
    """{stem: path} of the files every citation of which needs a verdict at delivery."""
    out = {p.stem: p for p in dossier.domain_files if domain_meta(p)["priority"] == "P0"}
    for p in (dossier.shared, dossier.root / "sweep.md", dossier.readme):
        if p.is_file():
            out[p.stem] = p
    return out


def cell_spans(row: str) -> list:
    """(start, end) of each cell's raw text in a table row, split as `split_row` splits it."""
    spans, in_code = [], False
    start = row.index("|") + 1 if row.lstrip().startswith("|") else 0
    i = start
    while i < len(row):
        ch = row[i]
        if ch == "\\" and i + 1 < len(row) and row[i + 1] == "|":
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
        elif ch == "|" and not in_code:
            spans.append((start, i))
            start = i + 1
        i += 1
    if row[start:].strip():
        spans.append((start, len(row)))
    return spans


def set_cell(row: str, col: int, value: str) -> str:
    spans = cell_spans(row)
    if col < len(spans):
        a, b = spans[col]
        return row[:a] + f" {value} " + row[b:]
    return row.rstrip().rstrip("|") + "|" * (col - len(spans) + 1) + f" {value} |"


def open_fail_rows(lines: list):
    """(line index, entry numbers, outcome column, current outcome) of each `fail` row without a valid outcome."""
    for tb in tables(lines):
        cn, cv, co = tb.col("# in sheet", "#"), tb.col("verdict"), tb.col("outcome")
        if cn is None or co is None:
            continue
        for ln, cells in tb.rows:
            if is_placeholder_row(cells) or cn >= len(cells):
                continue
            if (cell_value(cells[cv]) if cv is not None and cv < len(cells) else "FAIL") == "PASS":
                continue
            value = cells[co].strip() if co < len(cells) else ""
            if value.lower().startswith(VERIFIER_OUTCOMES) and len(re.findall(r"\w+", value)) >= 3:
                continue
            yield ln, [int(n) for n in re.findall(r"\d+", cells[cn])], co, value


def close(dossier, all_files: bool, dry_run: bool) -> tuple:
    cdir = dossier.root / ".checks"
    covered = verified_keys(cdir)
    report, waiting = [], []
    for stem, f in sorted(required_files(dossier).items()):
        rounds = rounds_of(cdir, stem)
        if not rounds:
            continue
        top = max(rounds)
        if not verify_path(cdir, stem, top).is_file():
            waiting.append(f"{f.name}: sheet {top} has no verifier table yet: run its verifier first")
            continue
        if not (top >= MAX_SHEETS or all_files):
            continue
        current: dict = {}  # the gate's own keys: a bare file name is resolved to its path
        check_citations(dossier, [f], {}, Report(dossier.root), None, current)
        cur = current.get(f, [])
        drop: dict = {}
        for key, line, _gray in cur:
            if key not in covered:
                drop.setdefault(line, set()).add(key[0])
        table_edits = []
        for v in sorted(cdir.glob(f"{stem}.verify*.md")):
            vm = VERIFY_NAME.match(v.name)
            if not vm or vm.group("stem") != stem:
                continue
            sheet = sheet_path(cdir, stem, int(vm.group("k") or 1))
            entries, origin = sheet_keys(sheet), sheet_lines(sheet)
            vlines = read_text(v).split("\n")
            for ln, nums, co, old in open_fail_rows(vlines):
                kinds = set()
                for n in nums:
                    if n not in entries:
                        continue
                    hits = [line for key, line, _g in cur if key == entries[n]]
                    if not hits:
                        kinds.add("gone")
                        continue
                    line = min(hits, key=lambda x: abs(x - origin.get(n, x)))  # identical claims: the entry's own line
                    drop.setdefault(line, set()).add(entries[n][0])
                    kinds.add(line)
                table_edits.append((v, vlines, ln, co, old, kinds))
        lines = read_text(f).split("\n")
        mask = outside_fence_mask(lines)
        changed, emptied = [], set()
        for line_no in sorted(drop):
            if 0 < line_no <= len(lines) and mask[line_no - 1]:
                new = rewrite_line(lines[line_no - 1], line_no, dossier.repos, drop[line_no])
                if new != lines[line_no - 1]:
                    lines[line_no - 1] = new
                    changed.append(line_no)
                    if not citation_spans(new):
                        emptied.add(line_no)
        rows = 0
        for v, vlines, ln, co, old, kinds in table_edits:
            hit = {k for k in kinds if k != "gone"}
            outcome = (OUTCOME_GRAY if hit & emptied else OUTCOME_KEPT) if hit else OUTCOME_GONE
            if old:
                outcome += f"; earlier note: {old}"
            vlines[ln] = set_cell(vlines[ln], co, outcome)
            rows += 1
        if not dry_run:
            if changed:
                f.write_text("\n".join(lines), encoding="utf-8")
            for v, vlines in {e[0]: e[1] for e in table_edits}.items():
                v.write_text("\n".join(vlines), encoding="utf-8")
        if changed or rows:
            report.append((f, changed, rows))
    return report, waiting


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dossier")
    ap.add_argument("--all", action="store_true", help="also close files before their last check")
    ap.add_argument("--dry-run", action="store_true", help="say what would change, write nothing")
    ap.add_argument("--repo", action="append", default=[], help="name=path, overrides phase0.md")
    args = ap.parse_args()
    root = Path(args.dossier)
    if not (root / "phase0.md").is_file():
        print(f"not a dossier (no phase0.md): {root}", file=sys.stderr)
        return 2
    dossier = load_dossier(root, dict(r.split("=", 1) for r in args.repo))
    report, waiting = close(dossier, args.all, args.dry_run)
    verb = "would close" if args.dry_run else "closed"
    for f, changed, rows in report:
        where = ", ".join(map(str, changed[:15])) + (" …" if len(changed) > 15 else "")
        print(f"{f.name}: {verb} {len(changed)} line(s) {('(' + where + ')') if changed else ''}"
              f" · {rows} open failure(s) given an outcome")
    for w in waiting:
        print(w)
    if not report:
        print("nothing to close")
    print("Next: python check_dossier.py <dossier> — then copy its Verifier counts into the trust block.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
