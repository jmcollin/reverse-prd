#!/usr/bin/env python3
"""List the functions that decide money, access, data scope or state, ranked, for the logic readers.

Usage:
  python rank_functions.py <repo> [--dir DIR ...] [--rev REV] [--top N] [--parts K] [--out-prefix PATH]

Reads the files tracked at REV (default HEAD) under the given directories (default: the whole
repo), finds function definitions with per-language patterns (Python, Go, Rust, PHP, JavaScript /
TypeScript, Java, Kotlin, C#, Ruby, Scala, Swift), and scores each function on the words that
signal a decision: access (permission, scope, role, owner…), data scope (merchant_id, tenant,
wallet, filter, where…), money (amount, fee, total, balance, refund, msat, cents…), state
(status, transition, duplicate, idempotency, reference, retry…) and error handling (errors
discarded, broad catches). Skipped: paths with a folder named tests, spec(s), __tests__, fixtures, testdata,
vendor, node_modules, third_party, migration(s), generated, gen, dist, build, target or docs, any path segment
holding mock, fake or stub, and test or generated file names; browser assets (static, assets, public, www,
templates) are ranked at half weight. Exits 1 when no source file is left.

The output is a ranked list of `path:L1-L2 name` lines, split into K parts that each get a share
of the top of the list (part A takes ranks 1, K+1, 2K+1…). It is a reading order, not a finding:
a function ranked low can hold the bug, and the list says how many functions it left out.
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
from pathlib import Path

SKIP_PATH = re.compile(r"(^|/)[^/]*(?:mock|fake|stub)[^/]*(/|$)|"
                       r"(^|/)(tests?|spec|specs|__tests__|fixtures?|testdata|vendor|node_modules|third_party|"
                       r"migrations?|generated|gen|dist|build|target|docs)(/|$)|(_test\.go|\.test\.[jt]sx?|\.spec\.[jt]sx?|"
                       r"_spec\.rb|Test\.java|Tests?\.cs|\.pb\.go|_pb2\.py|\.min\.js|\.d\.ts)$", re.I)
LANG = {
    ".py": [r"^\s*(?:async\s+)?def\s+(\w+)"],
    ".go": [r"^func\s+(?:\([^)]*\)\s*)?(\w+)"],
    ".rs": [r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+\"\w+\"\s+)?fn\s+(\w+)"],
    ".php": [r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(\w+)"],
    ".js": [r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)",
            r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?(?:\([^)]*\)|\w+)\s*=>",
            r"^\s*(?:(?:public|private|protected|static|async|readonly|override|get|set)\s+)*(?!if\b|for\b|while\b|switch\b|catch\b|return\b)(\w+)\s*\([^;]*\)\s*(?::\s*[^={;]+)?\{\s*$"],
    ".java": [r"^\s*(?:(?:public|private|protected|static|final|synchronized|abstract|default)\s+)+[\w<>\[\],.? ]+\s+(\w+)\s*\([^;]*$"],
    ".kt": [r"^\s*(?:(?:public|private|protected|internal|override|suspend|inline|open|operator)\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\("],
    ".cs": [r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|async|sealed|abstract)\s+)+[\w<>\[\],.? ]+\s+(\w+)\s*\([^;]*$"],
    ".rb": [r"^\s*def\s+(?:self\.)?(\w+[?!]?)"],
    ".scala": [r"^\s*(?:(?:private|protected|override|final)\s+)*def\s+(\w+)"],
    ".swift": [r"^\s*(?:(?:public|private|internal|fileprivate|open|static|override|final|mutating)\s+)*func\s+(\w+)"],
}
for ext in (".ts", ".tsx", ".jsx", ".mjs", ".cjs"):
    LANG[ext] = LANG[".js"]
CATEGORIES = {
    "access": (r"permission|authori[sz]|authenticat|scope|role|admin|owner|allow|deny|forbid|guard|polic|acl|grant|"
               r"is_?(?:super|admin|staff)|can_?\w+|has_?\w+|verify|signature|token|session|password|api_?key", 3),
    "data scope": (r"merchant_?id|tenant|org(?:ani[sz]ation)?_?id|account_?id|user_?id|wallet_?id|customer_?id|profile_?id|"
                   r"seller|shop_?id|store_?id|filter|where|scoped?|belongs|for_user|current_user|request\.user", 3),
    "money": (r"amount|fee|total|sum\b|balance|refund|payout|charge|capture|price|cost|rate|currency|cents?|msat|sat\b|"
              r"minor|decimal|round|cap\b|limit|overdraft|credit|debit|commission|surcharge|tax|discount", 3),
    "state": (r"status|state|transition|duplicate|unique|idempoten|reference|retry|timeout|sync|lock|expire|pending|"
              r"success|fail|cancel|void|revert|reverse|exists|already|conflict", 2),
    "errors": (r"except\b|catch\b|rescue\b|recover\(|unwrap_or|\.ok\(\)|_ = |, _ :?=|ignore|swallow|pass$|errors\.Is|"
               r"is_err|if err != nil|ErrNotFound|NotFound|none\b|null\b|nil\b", 1),
}
CAT_RE = {k: (re.compile(v[0], re.I), v[1]) for k, v in CATEGORIES.items()}
MAX_BODY = 200
UI_PATH = re.compile(r"(^|/)(static|assets|public|www|templates)(/|$)", re.I)


def git(repo: Path, *args) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout


def functions(path: str, text: str):
    pats = LANG.get(Path(path).suffix.lower())
    if not pats:
        return []
    rx = [re.compile(p) for p in pats]
    lines = text.splitlines()
    starts = []
    for i, line in enumerate(lines):
        for r in rx:
            m = r.match(line)
            if m:
                starts.append((i, m.group(1)))
                break
    out = []
    for k, (i, name) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
        while end - 1 > i and not lines[end - 1].strip():
            end -= 1
        # the true range is listed; only the first MAX_BODY lines are scored, so one huge body does not outrank all
        out.append((name, i + 1, end, lines[i:min(end, i + MAX_BODY)]))
    return out


LEXICON = {
    "decision verb": (3, "has can is check verify validate authorize authorise ensure require allow permit guard determine "
                         "decide should exceeds exceed compute calculate apply settle approve"),
    "money": (3, "fee fees amount amounts total totals balance balances refund refunds refundable remaining posting postings "
                 "charge capture captured payout price cost limit limits cap overdraft credit debit commission surcharge tax "
                 "discount minor msat sat cents rate currency"),
    "data scope": (3, "scope scopes role roles permission permissions owner merchant customer tenant wallet user account org "
                      "organization organisation admin profile seller shop store"),
    "state": (2, "status state sync strategy transition reference duplicate unique idempotency idempotent retry timeout "
                 "expire expired lock pending conflict"),
    "lookup": (1.5, "find get list fetch filter query search by lookup load"),
}
WORD_CAT = {w: (cat, wt) for cat, (wt, ws) in LEXICON.items() for w in ws.split()}


def words(name: str) -> list:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [w for w in re.split(r"[_\W]+", name.lower()) if w]


def score(name: str, body: list, path: str = "") -> tuple[float, list]:
    """Name words weigh most (a function called after a decision usually makes one), then the density of
    decision words in the body (long bodies are not favoured), branches, and the file path."""
    found = {}
    for w in words(name):
        if w in WORD_CAT:
            cat, wt = WORD_CAT[w]
            found[cat] = max(found.get(cat, 0), wt)
    name_score = sum(found.values()) if set(found) != {"lookup"} else 0.5
    text = "\n".join(body)
    cats = sorted(set(found) - {"lookup"})
    body_score = 0.0
    for cat, (r, w) in CAT_RE.items():
        hits = len(r.findall(text))
        if hits and cat not in cats and cat != "errors":
            cats.append(cat)
        body_score += w * min(hits, 6)
    body_score /= math.sqrt(len(body) / 10 + 1)
    branches = len(re.findall(r"\b(?:if|elif|else if|match|case|when|switch|unless)\b|&&|\|\||[<>]=?|==|!=", text))
    path_words = set(words(path.replace("/", "_").rsplit(".", 1)[0]))
    path_score = min(sum(1.5 for w in path_words if WORD_CAT.get(w, ("lookup",))[0] != "lookup"), 4.5)
    total = name_score * 2 + body_score + min(branches, 10) * 0.5 + path_score
    if UI_PATH.search(path):  # browser assets rarely hold the server's decision; read them last
        total *= 0.5
    return round(total, 2), cats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo")
    ap.add_argument("--dir", action="append", default=[], help="directory to cover (repeatable); default: whole repo")
    ap.add_argument("--rev", default="HEAD")
    ap.add_argument("--top", type=int, default=80)
    ap.add_argument("--parts", type=int, default=1)
    ap.add_argument("--out-prefix", help="write <prefix>-A.md, <prefix>-B.md… instead of printing")
    args = ap.parse_args()
    repo = Path(args.repo)
    dirs = []
    for d in args.dir:
        d = d.replace("\\", "/").strip()
        while d.startswith("./"):
            d = d[2:]
        d = d.strip("/")
        dirs.append("" if d in ("", ".") else d)
    files = [f for f in git(repo, "ls-tree", "-r", "--name-only", args.rev).splitlines()
             if Path(f).suffix.lower() in LANG and not SKIP_PATH.search(f)
             and (not dirs or any(d == "" or f == d or f.startswith(d + "/") for d in dirs))]
    if not files:
        print(f"no source file found under {', '.join(args.dir) or 'the repo'} at {args.rev} "
              "(paths are repo-relative; tests, generated, vendored and build folders are skipped)", file=sys.stderr)
        return 1
    ranked = []
    for f in files:
        text = git(repo, "show", f"{args.rev}:{f}")
        for name, l1, l2, body in functions(f, text):
            s, cats = score(name, body, f)
            if cats:
                ranked.append((s, f, l1, l2, name, cats))
    ranked.sort(key=lambda r: (-r[0], r[1], r[2]))
    top = ranked[: args.top]
    parts = max(1, args.parts)
    letters = [chr(ord("A") + i) for i in range(parts)]
    buckets = {L: [] for L in letters}
    for k, r in enumerate(top):
        buckets[letters[k % parts]].append((k + 1, r))
    left = len(ranked) - len(top)
    for L in letters:
        lines = [f"# Functions to read — part {L}", "",
                 f"_{len(buckets[L])} functions of the {len(top)} ranked first out of {len(ranked)} deciding functions found "
                 f"in {len(files)} files at {args.rev}; {left} ranked lower are not listed. A reading order, not a finding._", "",
                 "| Rank | Function | Where | Signals |", "|---|---|---|---|"]
        for k, (s, f, l1, l2, name, cats) in buckets[L]:
            long = f" (long: read it in windows of 40 lines up to L{l2})" if l2 - l1 + 1 > 40 else ""
            lines.append(f"| {k} | `{name}` | `{f}:{l1}-{l2}`{long} | {', '.join(cats)} |")
        out = "\n".join(lines) + "\n"
        if args.out_prefix:
            Path(f"{args.out_prefix}-{L}.md").write_text(out, encoding="utf-8")
        else:
            sys.stdout.write(out + "\n")
    if args.out_prefix:
        print(f"{len(top)} functions in {parts} part(s) out of {len(ranked)} found in {len(files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
