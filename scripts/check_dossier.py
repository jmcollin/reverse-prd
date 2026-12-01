#!/usr/bin/env python3
"""Mechanical checks of a reverse-prd dossier.

Usage:
  python check_dossier.py <dossier_dir> [--repo name=path ...] [--patterns file]
                          [--domain NN ...] [--extract-dir DIR] [--json] [--strict]

Domain files: structure, exit contract, budget against the tier table, question format,
computed status (open code questions, UNKNOWN invariants, continuation leads, observed
integration evidence), absence evidence, early stop.
Citations: resolve at the audited commit, at most 40 lines, symbol and extract match
(strict on P0), dependency citations sent to the verifier.
Dossier: decisions page (product decisions vs engineering checks, no open blocking code
question at delivery), ranked risk matrix, impacts sized or tied to a data request,
verification level, business words in product sections, coverage table, IDs,
verifier failures resolved, sweep candidates dispositioned, PII and secrets, Mermaid
label rules.

With --extract-dir, writes one \x60<file>.citations.md\x60 sheet per domain file and shared.md
(claim + code at the cited lines, secrets masked) for the evidence verifier.
Exit code: 1 when an error is found (warnings too with --strict), 2 when git is missing.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dossier_lib import (  # noqa: E402
    MAX_CITATION_LINES, STATUS_ORDER, TIERS, FileSource, contract_fields, declared_status,
    domain_meta, find_extract, find_section, has_id, is_placeholder_row, iter_citations,
    load_dossier, mermaid_blocks, norm, parse_questions, read_text, sections, suffix_matches, tables,
    BACKTICK_CITE_RE,
)

DOMAIN_SECTIONS = [
    ("Summary", "all"), ("Entities & state machines", "all"), ("Actors & permissions", "all"),
    ("Critical flows", "all"), ("Business rules", "all"), ("Glossary terms", "all"),
    ("Invariants", "P0P1"), ("Failure modes", "P0"), ("Operations", "all"),
    ("Technical debt & gray areas", "all"), ("Exit contract", "all"),
]
CONTRACT_FIELDS = ["status", "budget used", "key code evidence", "integration", "diagrams",
                   "blocking questions", "top risks", "continuation"]
README_SECTIONS = ["Decisions to take", "Part I", "0.", "1.", "2.", "3.", "Part II", "4.", "5.",
                   "6.", "Part III", "7.", "8.", "9.", "Data requests"]
TRIAGE_SECTIONS = ["Decisions to take", "Part I", "0.", "1.", "2.", "3.", "Part II", "4.", "5.", "Part III", "7.", "8.",
                   "Data requests"]
VERIFIER_OUTCOMES = ("fixed", "downgraded", "rejected")
# String literals in this file and its tests write the backtick as \x60: skill security scanners parse
# Python like shell, and a literal backtick in a string opens a command substitution they cannot close,
# which leaves the scan incomplete. A test keeps literal backticks out of string literals.
# what proves a table row: a code or search citation, observed or reproduced evidence, or an explicit gray area
ID_REF = re.compile(r"\b(?:R\d{2}\.\d+|S\d+|K\d+|Q\d{2}\.\d+|I[1-5])\b")
EVIDENCE_MARK = re.compile(r"\[(?:Code|Search|Integration|Verified|Reproduced|Gray area)\b|\x60[^\x60\s]+\.[A-Za-z0-9]{1,6}:\d+")
# a size class in capitals (a lone "s" of "seller's" is not one) or a number of engineer-days / weeks
COST_OK = re.compile(r"(?<![\w'’])(?:XS|S|M|L|XL)(?![\w'’])|\d+(?:[.,]\d+)?\s*(?i:engineer[- ]?)?(?i:days?|weeks?)\b")
TRUST_SECTION = "How far to trust this"
# a product option says what changes for the business and what it costs, never the mechanism
OPTION_TECH = re.compile(r"\b(?:header|callback|endpoint|POST|GET|cron|middleware|regex|hash|idempoten\w*|lock(?:ing|s)?|"
                         r"transaction|query|queries|cache key|stable key|random key|logic fix|refactor|retry loop|unique index|"
                         r"column|migration|function|method|class|parameter|webhook|signature|payload|listener|queue|handler|"
                         r"route|controller|token|CSRF|JWT)\b", re.I)
# plain words a product owner reads as code; allowed in product text only once the glossary defines them
CODE_WORDS = re.compile(r"\b(?:locks?|listeners?|queues?|queued|webhooks?|handlers?|cron(?:job)?s?|endpoints?|headers?|CSRF|middleware|"
                        r"transactions?|cache[ds]?|payloads?|null|boolean|routes?|route group|controllers?|callbacks?|regex|"
                        r"hash(?:es|ed)?|SQL|aggregates?|exceptions?|repository|ORM|JWT|event store|stack trace|API keys?|"
                        r"signatures?|class(?:es)?|wrappers?|streams?|parameters?)\b", re.I)
# citations the gate cannot resolve: "`a.php` lines 3-4", "(a.php, line 3)", "a.php, 22-34", "a.php (22-34)",
# "a.php:22 to 34", "lines 22 to 34 of a.php", "a.php#L22-L34", "`a.php`:22-34", "a.php: 22-34", "a.php 22-34",
# and a bare a.php:22-34 outside backticks
_FILE = (r"(?:[\w./-]+\.[A-Za-z][A-Za-z0-9]{0,5}|(?:[\w./-]*/)?(?:Makefile|Dockerfile|Containerfile|Gemfile|Rakefile|"
         r"Jenkinsfile|Procfile|Justfile|Vagrantfile|Brewfile|Podfile|BUILD|WORKSPACE))")
NONSTD_CITES = [re.compile(p, re.I) for p in (
    r"\x60?" + _FILE + r"\x60?\s*,?\s*\(?\s*(?:lines?\s+\d+|L\d+)(?:\s*[-–]\s*L?\d+)?",
    r"\x60?" + _FILE + r"\x60?\s*(?:,|\()\s*L?\d+\s*[-–]\s*L?\d+",
    r"\x60?" + _FILE + r"\x60?:\d+\s+to\s+\d+",
    r"\blines?\s+\d+\s*(?:[-–]|to)\s*\d+\s+(?:of|in)\s+\x60?" + _FILE,
    r"\x60?" + _FILE + r"\x60?#L\d+",
    r"\x60" + _FILE + r"\x60:\s*L?\d+",
    r"\x60?" + _FILE + r"\x60?:\s+L?\d+\s*[-–]\s*L?\d+",
    r"\x60?" + _FILE + r"\x60?\s+L?\d+\s*[-–]\s*L?\d+\b",
    _FILE + r":L\d+",  # `a.ts:L10-L12`: the "L" of the template's `path:L1-L2` is not part of a citation
)]
BARE_CITE = re.compile(r"(?<![\w/.:-])(?![\w.-]*://)" + _FILE + r":\d+(?:\s*[-–]\s*\d+)?\b")


def nonstd_citation(line: str):
    """The first citation on the line written in a form the gate cannot resolve, or None."""
    for rx in NONSTD_CITES:
        m = rx.search(line)
        if m:
            return m.group(0)
    outside = re.sub(r"\x60[^\x60]*\x60", "", re.sub(r"\[Code:[^\]]*\]", "", line))
    m = BARE_CITE.search(re.sub(r"https?://\S+", "", outside))
    return m.group(0) if m else None
# a page that says it is not finished is not delivered
DRAFT_TEXT = re.compile(r"\b(?:final (?:once|when|after)|once (?:that|the) (?:check|second check) (?:passes|is done)|"
                        r"to be completed|draft)\b", re.I)
ABSOLUTE = re.compile(r"\b(never|always|every|no one|cannot|guaranteed)\b", re.I)
PENDING = re.compile(r"_pending_")
PROCESS_WORDS = re.compile(r"\b(?:pass [12]|continuation pass|orchestrator|consolidat\w*|verifier|subagent)\b", re.I)

PII_PATTERNS = [
    ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ("iban", r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b"),
    ("phone", r"(?<![\w.-])\+\d{1,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]?\d{2,4}){2,4}\b"),
    ("card", r"\b(?:\d[ -]?){13,19}\b"),
]
SECRET_PATTERNS = [
    ("stripe-key", r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}"),
    ("webhook-secret", r"\bwhsec_[A-Za-z0-9+/=]{8,}"),
    ("aws-key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("slack-token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),
    ("bearer", r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}"),
    ("assignment", r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)['\"]?\s*(?:=>|[:=])\s*['\"]?[^\s'\"\x60<>{}\]$()]{8,}"),
]
EMAIL_ALLOW = re.compile(r"@(?:example\.(?:com|org|net)|test\.(?:com|local)|localhost)\b|^(?:noreply|no-reply|user|someone)@", re.I)
ID_TOKEN = re.compile(r"^(?:R\d{2}\.\d+|I[1-5]|S\d+|Q\d{2}\.\d+|C\d{2}\.\d+|D\d+|K\d+|L\d+|P[012])(?:[,\s]+(?:R\d{2}\.\d+|I[1-5]|S\d+|Q\d{2}\.\d+|D\d+|K\d+))*$")
STATUS_TOKEN = re.compile(r"^(?:COVERED(?: \(code only\))?|PARTIAL|BLOCKED|PROTECTED|ABSENT|UNKNOWN|_pending_|unknown(?: \(D\d+\))?|yes|no)$")
CODE_LIKE = re.compile(r"::|\(\)|->|=|\w/\w|[a-z][A-Z]|\b[A-Z0-9]+_[A-Z0-9_]+\b|\b[a-z0-9]+_[a-z0-9_]+\b|\w\.\w+\(|\.(?:php|tsx?|jsx?|py|rb|go|rs|java|kt|cs|swift|scala|exs?|c|h|cpp|hpp|tpl|sql|ya?ml|json|toml|proto|tf|sh)\b")
CAMEL_WORD = re.compile(r"(?<![\x60/\w.@-])[a-z]+(?:[A-Z][a-z0-9]+)+(?![\x60\w(/.-])")
IMPACT_OK = re.compile(r"\d|\bunknown\s*\(\s*D\d+\s*\)", re.I)


def impact_bounded(cell: str) -> bool:
    """A known amount or count, or an unknown one that still states its exposure."""
    rest = re.sub(r"\bunknown\s*\(\s*D\d+\s*\)", "", cell, flags=re.I)
    return bool(re.search(r"\d|per occurrence|\bwho\s*:|\bper\s+\w+", rest, re.I))


class Report:
    def __init__(self, root: Path):
        self.root = root
        self.items: list = []

    def add(self, level: str, file: Path, line, check: str, msg: str):
        try:
            rel = str(file.relative_to(self.root)).replace("\\", "/")
        except ValueError:
            rel = str(file)
        self.items.append({"level": level, "file": rel, "line": line, "check": check, "msg": msg})

    def err(self, *a):
        self.add("ERROR", *a)

    def warn(self, *a):
        self.add("WARN", *a)


def cell_value(cell: str) -> str:
    return re.sub(r"[\x60*_]", "", cell).strip().upper()


# ---------------------------------------------------------------- domain checks


def check_domain(path: Path, rep: Report, delivering: bool = False) -> dict:
    text = read_text(path)
    meta = domain_meta(path)
    prio = meta["priority"]
    secs = sections(text)
    if not prio:
        rep.err(path, 1, "structure", "H1 must name the priority, e.g. '# 03 — Payouts (P0)'")
    for name, scope in DOMAIN_SECTIONS:
        needed = scope == "all" or (prio and prio in scope)
        sec = find_section(secs, name, 2)
        if needed and not sec:
            rep.err(path, None, "structure", f"missing section '## {name}' (heading keeps the template's English words)")
        elif needed and not section_has_body(sec):
            rep.err(path, sec.start + 1, "structure", f"section '## {name}' is empty: write its content, or 'none' with the reason")
    if "sequenceDiagram" not in text:
        rep.err(path, None, "structure", "no sequenceDiagram (at least one is required)")
    fields = contract_fields(text)
    for f in CONTRACT_FIELDS:
        if not any(k.startswith(f) for k in fields):
            rep.err(path, None, "contract", f"exit contract field '**{f.capitalize()}**' missing")
    if "{{" in text:
        rep.err(path, None, "structure", f"{text.count('{{')} unreplaced template placeholder(s) '{{{{…}}}}'")
    if PENDING.search(text):
        (rep.err if delivering else rep.warn)(path, None, "structure", "a section is still '_pending_'")

    # budget: used <= cap, and cap matches the declared tier
    budget = "\n".join(v for k, v in fields.items() if k.startswith("budget used"))
    for line in budget.splitlines():
        tier = re.search(r"\btier\s*:?\s*([SML])\b", line, re.I)
        for kind, idx in (("exploration calls", 0), ("files in depth", 1)):
            m = re.search(rf"(\d+)\s*/\s*(\d+)\s*{kind}", line)
            if not m:
                continue
            used, cap = int(m.group(1)), int(m.group(2))
            if used > cap:
                rep.err(path, None, "budget", f"{kind}: {used} used > cap {cap}")
            if tier and cap != TIERS[tier.group(1).upper()][idx]:
                rep.err(path, None, "budget", f"{kind}: cap {cap} does not match tier {tier.group(1).upper()} "
                                              f"({TIERS[tier.group(1).upper()][idx]})")
    calls = [(int(a), int(b)) for a, b in re.findall(r"(\d+)\s*/\s*(\d+)\s*exploration calls", budget)]
    own_early = [l for l in fields.get("continuation", "").splitlines()
                 if re.search(r"step\s*[1-5]\b", l, re.I)
                 and not re.search(rf"owner\s*:(?!\s*(?:this domain|{meta['num'] or 'xx'})\b)", l, re.I)]
    if calls and own_early and calls[-1][0] < 0.8 * calls[-1][1]:
        rep.warn(path, None, "budget",
                 f"stopped at {calls[-1][0]}/{calls[-1][1]} calls with {len(own_early)} own lead(s) on steps 1–5 left: "
                 "keep exploring until the cap or until those leads are closed")
    if budget and not calls:
        rep.warn(path, None, "budget", "budget line not in the form '<n>/<cap> exploration calls'")

    check_evidence_rows(path, text, ("Actors & permissions", "Business rules", "Invariants", "Sweep candidates"), rep)
    for i, line in enumerate(text.splitlines(), 1):
        if (re.search(r"\b(never|always|every|no one|cannot|guaranteed)\b", line, re.I) and not line.lstrip().startswith(("|", "#", ">"))
                and not EVIDENCE_MARK.search(line) and not ID_REF.search(line)):
            rep.warn(path, i, "evidence", "absolute claim without evidence or an ID on the same line")

    # questions
    questions = check_questions(path, rep)
    if text.count("[Gray area / To validate]") and not questions:
        rep.warn(path, None, "questions", "gray-area tags but no Q<nn>.<k> question line")

    # computed status
    status = declared_status(text)
    reasons = []
    computed = "COVERED"
    open_code = [q.qid for q in questions if q.status == "open" and q.money_path and q.answer_from.startswith("code")]
    if open_code:
        computed = "PARTIAL"
        reasons.append("open money-path code question(s): " + ", ".join(open_code))
    early = re.findall(r"step\s*([1-5])\b", fields.get("continuation", ""), re.I)
    if early:
        computed = "PARTIAL"
        reasons.append(f"{len(early)} continuation lead(s) on steps 1–5")
    inv = find_section(secs, "Invariants", 2)
    if inv:
        for t in tables(inv.lines, inv.start + 1):
            cv = t.col("verdict")
            if cv is None:
                continue
            for ln, cells in t.rows:
                if cv >= len(cells):
                    continue
                verdict = cell_value(cells[cv])
                if prio == "P0" and verdict.startswith("UNKNOWN") and computed != "PARTIAL" or (
                        prio == "P0" and verdict.startswith("UNKNOWN") and "UNKNOWN" not in " ".join(reasons)):
                    computed = "PARTIAL"
                    reasons.append("an invariant is UNKNOWN (writing path or mechanism not read)")
                if verdict.startswith("ABSENT"):
                    row = " | ".join(cells)
                    n_cites = len(re.findall(r"\[Code:", row)) + len(re.findall(r"\d+\s*[-–]\s*\d+\s*,\s*\d+", row))
                    if "[Search:" not in row and n_cites < 2:
                        rep.warn(path, ln + 1, "absence",
                                 "ABSENT verdict without search evidence: cite the body read in ranges or "
                                 "\x60[Search: <query> in <scope> → <n> hits]\x60, or make it a question")
    if computed == "COVERED":
        checks = re.findall(r"result\s*:\s*(\w[\w ]*)", fields.get("integration", ""), re.I)
        rules = find_section(secs, "Business rules", 2)
        rule_rows = [cells for t in (tables(rules.lines) if rules else []) for _, cells in t.rows
                     if cells and re.match(r"\**R\d{2}\.\d+", cells[0])]
        unobserved = [c[0] for c in rule_rows if not re.search(r"\[(?:Integration|Verified UI/Code)", " | ".join(c))]
        if not checks or any(not c.lower().startswith("observed") for c in checks):
            computed = "COVERED (code only)"
            reasons.append("integration checks not all observed")
        elif prio == "P0" and unobserved:
            computed = "COVERED (code only)"
            reasons.append("rules without [Integration: …] evidence: " + ", ".join(x.strip("* ") for x in unobserved[:5]))
    if status == "BLOCKED":
        computed = "BLOCKED"
    if status is None:
        rep.err(path, None, "status", "exit contract status missing or still lists the alternatives")
    elif STATUS_ORDER[status] > STATUS_ORDER[computed]:
        rep.err(path, None, "status",
                f"declared '{status}' is better than computed '{computed}' ({'; '.join(reasons) or 'n/a'})")

    listed = fields.get("blocking questions", "")
    for q in questions:
        if q.blocks and q.status == "open" and not has_id(listed, q.qid):
            rep.err(path, q.line, "questions", f"{q.qid} is 'Blocks: yes' but not listed in the exit contract")
    return {"file": path.name, "num": meta["num"], "priority": prio, "declared": status,
            "computed": computed, "reasons": reasons, "questions": questions, "path": path}


# ---------------------------------------------------------------- citations


def cite_key(c) -> tuple:
    """What a verifier judged: the cited code and the claim around it. A changed range or a
    reworded claim is a new key, so it needs a new verdict."""
    where = c.raw if c.external else f"{c.repo.name}/{c.path}:{c.l1}-{c.l2}"
    return where, c.context


def is_gray(c) -> bool:
    """Reported for information; a gray line's citations are verified like the others."""
    return "Gray area" in c.context


def check_citations(dossier, files: list, prio_of: dict, rep: Report, extract_dir, current: dict = None) -> dict:
    stats = defaultdict(int)
    sheets = defaultdict(list)
    current = current if current is not None else {}
    for f in files:
        lines = read_text(f).splitlines()
        strict = prio_of.get(f.name) == "P0"
        for c in iter_citations(f, dossier.repos):
            stats["total"] += 1
            ok = True
            if c.l2 < c.l1:
                rep.err(f, c.line, "citation", f"{c.raw}: end line before start line")
                stats["invalid"] += 1
                continue
            if c.width > MAX_CITATION_LINES:
                rep.err(f, c.line, "citation", f"{c.raw}: {c.width} lines (max {MAX_CITATION_LINES}) — narrow it to the lines that prove the claim")
                stats["too_wide"] += 1
                ok = False
            if c.external:
                stats["external"] += 1  # resolved by the verifier from the pinned source
                current.setdefault(f, []).append((cite_key(c), c.line, is_gray(c)))
                if extract_dir is not None:
                    sheets[f].append((c, None))
                continue
            if c.repo is None:
                rep.err(f, c.line, "citation", f"{c.raw}: repo not resolved (prefix the repo name in a multi-repo audit)")
                stats["unresolved"] += 1
                continue
            src = FileSource.get(c.repo)
            code = src.lines(c.path)
            if code is None:
                matches = suffix_matches(c.repo, c.path)
                if len(matches) == 1:
                    stats["bare_name"] += 1
                    c.path = matches[0]
                    code = src.lines(c.path)
                else:
                    why = f"{len(matches)} files match" if matches else "file not found"
                    rep.err(f, c.line, "citation", f"{c.raw}: {why} in {c.repo.name}@{c.repo.sha[:8]} — cite the repo-relative path")
                    stats["unresolved"] += 1
                    continue
            if c.l2 > len(code):
                rep.err(f, c.line, "citation", f"{c.raw}: file has only {len(code)} lines")
                stats["unresolved"] += 1
                continue
            cited = code[c.l1 - 1:c.l2]
            if c.symbol:
                sym = re.split(r"::|\.|#|->", c.symbol.strip("\x60 "))[-1].strip("\x60() ")
                sym = re.sub(r"\(.*$", "", sym)
                window = "\n".join(code[max(0, c.l1 - 150):c.l2 + 1])  # may be the enclosing method
                if sym and re.match(r"^[A-Za-z_$][\w$]*$", sym) and sym not in window:
                    (rep.err if strict else rep.warn)(f, c.line, "citation", f"{c.raw}: symbol '{sym}' not found at or above the cited lines")
                    stats["symbol_miss"] += 1
                    ok = False
            extract = find_extract(lines, c.line)
            if extract:
                code_norm = [norm(x) for x in cited if norm(x)]
                body = [norm(x) for x in extract if norm(x) and not re.match(r"^(\.\.\.|…|//\s*(…|\.\.\.)|#\s*\.\.\.|/\*\s*\.\.\.)", norm(x))]
                miss = [x for x in body if not any(x == y or (len(x) > 3 and x in y) for y in code_norm)]
                tolerance = 0 if strict else 0.2
                if body and len(miss) / len(body) > tolerance:
                    rep.err(f, c.line, "citation", f"{c.raw}: extract does not match the cited code ({len(miss)}/{len(body)} lines not found)")
                    stats["extract_mismatch"] += 1
                    ok = False
            if ok:
                stats["valid"] += 1
            current.setdefault(f, []).append((cite_key(c), c.line, is_gray(c)))
            if extract_dir is not None:
                sheets[f].append((c, cited))
    if extract_dir is not None:
        write_sheets(extract_dir, sheets)
    return dict(stats)


SHEET_NAME = re.compile(r"^(?P<stem>.+)\.citations(?:-(?P<k>\d+))?\.md$")
VERIFY_NAME = re.compile(r"^(?P<stem>.+)\.verify(?:-(?P<k>\d+))?\.md$")


# first check + three re-check rounds: after the fourth table a failure is closed, never rewritten
MAX_SHEETS = 4
LAST_ROUND_HINT = ("this was the last check of this file (first check + three re-checks): do not run another "
                   "verifier; turn the line into an open question without its citation, remove the claim, or "
                   "restore the wording the verifier passed")


def sheet_path(cdir: Path, stem: str, k: int) -> Path:
    return cdir / (f"{stem}.citations.md" if k == 1 else f"{stem}.citations-{k}.md")


def verify_path(cdir: Path, stem: str, k: int) -> Path:
    return cdir / (f"{stem}.verify.md" if k == 1 else f"{stem}.verify-{k}.md")


def rounds_of(cdir: Path, stem: str) -> list:
    out = []
    for p in cdir.glob(f"{stem}.citations*.md") if cdir.is_dir() else []:
        m = SHEET_NAME.match(p.name)
        if m and m.group("stem") == stem:
            out.append(int(m.group("k") or 1))
    return sorted(out)


SHEET_KEY = re.compile(r"^## (\d+)\. (\S+?):(\d+) — \x60(.+)\x60\s*$")


def sheet_keys(sheet: Path) -> dict:
    """{entry number: (cited code, claim)} of a citation sheet — the key a verdict covers."""
    out, lines = {}, read_text(sheet).splitlines()
    for i, line in enumerate(lines):
        m = SHEET_KEY.match(line)
        if m and i + 1 < len(lines) and lines[i + 1].startswith("Claim: "):
            out[int(m.group(1))] = (m.group(4), lines[i + 1][len("Claim: "):])
    return out


def sheet_lines(sheet: Path) -> dict:
    """{entry number: line of the dossier file the entry was read from, when the sheet was written}."""
    return {int(m.group(1)): int(m.group(3)) for m in map(SHEET_KEY.match, read_text(sheet).splitlines()) if m}


LEGACY_CLAIM = 300  # sheets written before 2026-11-23 cut the claim at 300 characters


class Verified:
    """Keys (cited code, claim) that carry a verdict. Only an identical key is covered: a claim cut
    at 300 characters by an older sheet covers no longer line, which goes back to a second reader."""

    def __init__(self, keys: set):
        self.exact = keys

    def __contains__(self, key) -> bool:
        return key in self.exact


def verified_keys(cdir: Path) -> "Verified":
    """Keys of every sheet entry that has a verdict row in its table."""
    keys = set()
    for v in cdir.glob("*.verify*.md") if cdir.is_dir() else []:
        m = VERIFY_NAME.match(v.name)
        if not m:
            continue
        sheet = sheet_path(cdir, m.group("stem"), int(m.group("k") or 1))
        if not sheet.is_file():
            continue
        entries, seen = sheet_keys(sheet), set()
        for tb in tables(read_text(v).splitlines()):
            cn = tb.col("# in sheet", "#")
            if cn is None:
                continue
            for _, cells in tb.rows:
                if cn < len(cells) and not is_placeholder_row(cells):
                    seen.update(int(n) for n in re.findall(r"\d+", cells[cn]))
        keys.update(entries[n] for n in seen if n in entries)
    return Verified(keys)


def write_sheets(extract_dir: Path, sheets: dict):
    """One sheet per file. Once a sheet has its verifier table, a new extraction writes only a
    delta sheet ('<file>.citations-<k>.md') with the citations no verdict covers — new, moved or
    reworded since. Gray-area lines are included: a gray tag does not exempt a citation."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    # the sheets copy audited code and stay out of git; the verifiers' tables are the audit trail and are kept
    (extract_dir / ".gitignore").write_text("*.citations*.md\n", encoding="utf-8")
    covered = verified_keys(extract_dir)
    secret_res = [re.compile(p) for name, p in SECRET_PATTERNS + PII_PATTERNS if name != "card"]
    card_re = re.compile(dict(PII_PATTERNS)["card"])

    def scrub(line: str) -> str:
        for rx in secret_res:
            line = rx.sub(lambda m: mask(m.group(0)) + " [masked]", line)
        return card_re.sub(lambda m: mask(m.group(0)) + " [masked]" if luhn(re.sub(r"\D", "", m.group(0))) else m.group(0), line)

    for f, items in sheets.items():
        rounds = rounds_of(extract_dir, f.stem)
        done = [k for k in rounds if verify_path(extract_dir, f.stem, k).is_file()]
        for k in rounds:
            if k not in done and done:
                sheet_path(extract_dir, f.stem, k).unlink()  # a stale delta nobody verified
        if done:
            items = [(c, cited) for c, cited in items if cite_key(c) not in covered]
            if not items or max(done) >= MAX_SHEETS:
                continue  # past the last round the gate reports these citations as unverified, with the way out
            target = sheet_path(extract_dir, f.stem, max(done) + 1)
        else:
            target = sheet_path(extract_dir, f.stem, 1)
        buf = [f"# Citation sheet — {f.name}" + (f" (delta {target.name})" if done else ""), "",
               "For each citation: does the code below prove the claim? Judge what it does, not names or comments.", ""]
        for n, (c, cited) in enumerate(items, 1):
            where = c.raw if c.external else f"{c.repo.name}/{c.path}:{c.l1}-{c.l2}"
            buf.append(f"## {n}. {f.name}:{c.line} — \x60{where}\x60")
            buf.append(f"Claim: {c.context}")
            if cited is None:
                buf.append("EXTERNAL dependency: fetch this file at the pinned version from the package's public "
                           "repository and judge it like the others; if you cannot fetch it, report it as failing.")
            else:
                buf.append("\x60\x60\x60")
                buf.extend(f"{c.l1 + k:>5}  {scrub(line)}" for k, line in enumerate(cited))
                buf.append("\x60\x60\x60")
            buf.append("")
        target.write_text("\n".join(buf), encoding="utf-8")


def unchanged_since_sheet(keys_now: set, entries: dict, n: int) -> bool:
    """True when the file still holds sheet entry 'n' as the verifier read it: the same cited code
    with the same claim ('keys_now' are the file's current citation keys). Narrowing the range,
    removing the citation or rewording the claim each make it a different key."""
    return n in entries and entries[n] in keys_now


def check_coverage(dossier, rep: Report, current: dict, required: dict):
    """At delivery every citation of a P0 file, shared.md, sweep.md and the README must carry a
    verdict: its key (cited code + claim) is in a verified sheet. A gray-area tag does not exempt a
    citation: the line still points at code as its support. P1 / P2 domain files are not required."""
    covered = verified_keys(dossier.root / ".checks")
    for stem, f in sorted(required.items()):
        missing = [line for key, line, gray in current.get(f, []) if key not in covered]
        if missing:
            shown = ", ".join(map(str, sorted(set(missing))[:10])) + (" …" if len(set(missing)) > 10 else "")
            last = max(rounds_of(dossier.root / ".checks", stem) or [0]) >= MAX_SHEETS
            how = LAST_ROUND_HINT if last else ("run check_dossier.py --extract-dir .checks for a delta sheet and one "
                                                "verifier on it")
            rep.err(f, None, "verifier", f"{len(missing)} citation(s) never verified (added, moved or reworded after the "
                                         f"sheets; lines {shown}): {how}")


def check_verifier_tables(dossier, rep: Report, delivered: bool, p0_stems: set, keys_by_stem: dict = None) -> dict:
    """'.checks/<file>.verify.md': one row per entry of the citation sheet, with a verdict
    ('pass' / 'fail'). The failures are the 'fail' rows, never a typed number, so the tables, the
    sheets and the trust block must agree. This proves consistency, not authorship: a verdict
    edited after the verifier wrote it is not detected. Every 'fail' row needs an outcome that says
    what was done ('fixed: narrowed to L12-L18', 'downgraded: now a question Q01.3',
    'rejected: <why>, L12-L18'). At delivery every P0 file with citations needs its table."""
    out = {"checked": 0, "failed": 0, "open": 0, "tables": 0, "rejected": 0, "rounds": 0}
    cdir = dossier.root / ".checks"
    if delivered:
        sheets = {p.name[: -len(".citations.md")] for p in cdir.glob("*.citations.md")} if cdir.is_dir() else set()
        for stem in sorted(p0_stems):
            if not (cdir / f"{stem}.verify.md").is_file():
                why = "no citation sheet: run check_dossier.py --extract-dir .checks" if stem not in sheets else "no verifier table"
                rep.err(dossier.root, None, "verifier", f"{stem}.md is P0 and was not verified ({why}, then one verifier per file)")
        for s in sorted(cdir.glob("*.citations*.md")) if cdir.is_dir() else []:
            m = SHEET_NAME.match(s.name)
            if m and m.group("k") and not verify_path(cdir, m.group("stem"), int(m.group("k"))).is_file():
                rep.err(s, None, "verifier", "delta sheet without its verifier table: run one verifier on it")
    for f in sorted(cdir.glob("*.verify*.md")) if cdir.is_dir() else []:
        vm = VERIFY_NAME.match(f.name)
        if not vm:
            continue
        text = read_text(f)
        out["tables"] += 1
        out["rounds"] = max(out["rounds"], int(vm.group("k") or 1))
        sheet = sheet_path(cdir, vm.group("stem"), int(vm.group("k") or 1))
        if not sheet.is_file():
            rep.err(f, None, "verifier", f"verifier table without its citation sheet ({sheet.name}): its counts cannot be "
                                         "checked; restore the sheet the verifier read")
        entries = len(re.findall(r"^## \d+\. ", read_text(sheet), re.M)) if sheet.is_file() else None
        seen, failed = set(), 0
        has_verdict = False
        sheet_entries = sheet_keys(sheet) if sheet.is_file() else {}
        keys_now = (keys_by_stem or {}).get(vm.group("stem"), set())
        for tb in tables(text.splitlines()):
            cn, cv, co, cp = tb.col("# in sheet", "#"), tb.col("verdict"), tb.col("outcome"), tb.col("problem")
            if cn is None:
                continue
            has_verdict = has_verdict or cv is not None
            for ln, cells in tb.rows:
                if is_placeholder_row(cells) or cn >= len(cells):
                    continue
                nums = re.findall(r"\d+", cells[cn])
                seen.update(int(n) for n in nums)
                verdict = cell_value(cells[cv]) if cv is not None and cv < len(cells) else "FAIL"
                if verdict not in ("PASS", "FAIL"):
                    rep.err(f, ln + 1, "verifier", f"verdict '{verdict.lower()}' must be exactly pass or fail")
                    verdict = "FAIL"
                if verdict == "PASS":
                    extra = [cells[i] for i in (cp, co) if i is not None and i < len(cells) and cells[i].strip()]
                    if extra:
                        rep.err(f, ln + 1, "verifier", "a pass row carries no problem and no outcome: if the verifier "
                                                       "found a problem, the verdict is fail")
                    continue
                failed += max(1, len(nums))
                value = cells[co].strip().lower() if co is not None and co < len(cells) else ""
                words = re.findall(r"\w+", value)
                if not (value.startswith(VERIFIER_OUTCOMES) and len(words) >= 3):
                    out["open"] += 1
                    if delivered:
                        last = int(vm.group("k") or 1) >= MAX_SHEETS
                        rep.err(f, ln + 1, "verifier", "failure without an outcome that says what was done "
                                                       + ("(last round: 'downgraded: now open question <ID>, citation "
                                                          "removed' | 'downgraded: claim removed' | 'rejected: <why>, "
                                                          "L12-L18')" if last else
                                                          "(fixed: <change> | downgraded: <to what> | rejected: <why>)"))
                elif value.startswith("rejected"):
                    out["rejected"] += max(1, len(nums))
                    if not re.search(r"\bL?\d+\s*[-–]\s*L?\d+\b|\bL\d+\b|:\d+", value, re.I):
                        rep.err(f, ln + 1, "verifier", "a rejected failure cites the lines that prove the claim "
                                                       "(rejected: <why>, L12-L18)")
                elif delivered:
                    still = [int(n) for n in nums if unchanged_since_sheet(keys_now, sheet_entries, int(n))]
                    if still:
                        rep.err(f, ln + 1, "verifier", f"entry {', '.join(map(str, still))} is marked '{words[0]}' but its claim "
                                                       "line and citations are unchanged since the sheet: make the change, "
                                                       "or write 'rejected: <why the verifier is wrong>'")
        if not has_verdict:
            rep.err(f, None, "verifier", "the table needs a Verdict column (pass / fail) and one row per sheet entry")
        if entries is not None:
            missing = sorted(set(range(1, entries + 1)) - seen)
            if missing:
                shown = ", ".join(map(str, missing[:12])) + (" …" if len(missing) > 12 else "")
                rep.err(f, None, "verifier", f"{len(missing)} sheet entries have no row (no verdict): {shown}")
        m = re.search(r"Checked\s+(\d+)\s+citations?\s*·\s*(\d+)\s+fail", text)
        if m and (int(m.group(1)), int(m.group(2))) != (entries if entries is not None else int(m.group(1)), failed):
            rep.err(f, None, "verifier", f"counts line says {m.group(1)} checked · {m.group(2)} fail; "
                                         f"the sheet has {entries} entries and the table {failed} fail rows")
        out["checked"] += entries if entries is not None else len(seen)
        out["failed"] += failed
    return out


# ---------------------------------------------------------------- PII / secrets


def luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def mask(s: str) -> str:
    return s[:3] + "…" + s[-2:] if len(s) > 6 else "…"


def check_sensitive(files: list, rep: Report, extra: list):
    for f in files:
        for i, line in enumerate(read_text(f).splitlines(), 1):
            for name, pat in PII_PATTERNS + SECRET_PATTERNS + extra:
                for m in re.finditer(pat, line):
                    val = m.group(0)
                    if name == "email" and EMAIL_ALLOW.search(val):
                        continue
                    if name == "card":
                        digits = re.sub(r"\D", "", val)
                        if not (13 <= len(digits) <= 19 and luhn(digits)) or len(set(digits)) < 4:
                            continue
                    if name == "iban" and not re.search(r"\d{6}", val.replace(" ", "")):
                        continue
                    if name == "phone" and len(re.sub(r"\D", "", val)) < 9:
                        continue
                    if name == "assignment" and re.search(r"[*•]{3}|\.\.\.|…|<|\{\{|\$\{|process\.env|env\(|getenv|config\(", val):
                        continue
                    rep.err(f, i, "sensitive", f"possible {name}: '{mask(val)}' — mask or remove it")


# ---------------------------------------------------------------- mermaid label rules


def check_mermaid(files: list, rep: Report):
    """Label and id rules that break GitHub rendering; not a full Mermaid parser."""
    for f in files:
        for start, block in mermaid_blocks(read_text(f)):
            body = [l for l in block if l.strip() and not l.strip().startswith("%%")]
            if not body:
                rep.err(f, start, "mermaid", "empty mermaid block")
                continue
            kind = body[0].strip().split()[0]
            for k, l in enumerate(block):
                s = l.strip()
                ln = start + 1 + k
                if not s or s.startswith("%%") or s == body[0].strip():
                    continue
                if kind.startswith("stateDiagram"):
                    m = re.match(r"^(\[\*\]|[^\s:-]+)\s*-->\s*(\[\*\]|[^\s:]+)\s*(?::\s*(.*))?$", s)
                    if m:
                        for sid in (m.group(1), m.group(2)):
                            if sid != "[*]" and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", sid):
                                rep.err(f, ln, "mermaid", f"state id '{sid}' must be ASCII letters, digits, underscores")
                        label = m.group(3) or ""
                        if re.search(r"[:;#{}\"]", label):
                            rep.err(f, ln, "mermaid", f"transition label has a forbidden character (: ; # {{ }} \"): '{label[:60]}'")
                        elif re.search(r"[^\x00-\x7f]", label):
                            rep.warn(f, ln, "mermaid", f"non-ASCII transition label may not render everywhere: '{label[:60]}'")
                elif kind in ("flowchart", "graph"):
                    if re.match(r"^(?:end)\s*(?:[\[\(\{>-]|$)", s) and not s == "end":
                        rep.err(f, ln, "mermaid", "'end' cannot be a node id in a flowchart (it closes a subgraph)")
                    for lab in re.findall(r"(?<![\[(])\[([^\]\"(][^\]]*)\]", s):
                        if re.search(r"[()\[\]{};#]", lab):
                            rep.err(f, ln, "mermaid", f"node label with ( ) [ ] {{ }} ; or # must be quoted: [\"…\"]: '{lab[:60]}'")
                    for lab in re.findall(r"\|([^|]*)\|", s):
                        if re.search(r"[;#{}\"]", lab):
                            rep.err(f, ln, "mermaid", f"edge label has a forbidden character (; # {{ }} \"): '{lab[:60]}'")
                elif kind == "sequenceDiagram":
                    m = re.match(r"^[^:]*?(?:-{1,2}>>?|-{1,2}[x)]|-{1,2}>)[+-]?\s*[^:]+:\s*(.*)$", s)
                    if m and not s.startswith(("Note", "note", "participant", "actor")):
                        label = m.group(1)
                        if re.search(r"[;#{}]", label):
                            rep.err(f, ln, "mermaid", f"message label has a forbidden character (; # {{ }}): '{label[:60]}'")
                        elif re.search(r"[^\x00-\x7f]", label):
                            rep.warn(f, ln, "mermaid", f"non-ASCII message label may not render everywhere: '{label[:60]}'")


# ---------------------------------------------------------------- business-only text


def lint_business(f: Path, lines: list, start: int, end: int, rep: Report, level="ERROR", skip_cols=("name in code",)):
    """Code-like tokens in text meant for product readers."""
    report = rep.err if level == "ERROR" else rep.warn
    table_lines = {}
    for t in tables(lines[start:end], start):
        cols = {i for i, h in enumerate(t.header) if h.lower().startswith(skip_cols)}
        for ln, cells in t.rows:
            table_lines[ln] = (cells, cols)
    in_quote = False
    fence = False
    for idx in range(start, end):
        line = lines[idx]
        if re.match(r"^\s*(\x60\x60\x60|~~~)", line):
            fence = not fence
            continue
        if fence:
            continue
        if line.startswith(">"):
            in_quote = True
            continue
        if in_quote and not line.strip():
            in_quote = False
        cells, cols = table_lines.get(idx, ([line], set()))
        for ci, cell in enumerate(cells):
            if ci in cols:
                continue
            for tok in re.findall(r"\x60([^\x60]+)\x60", cell):
                t = tok.strip()
                if t.startswith("[") or ID_TOKEN.match(t) or STATUS_TOKEN.match(t):
                    continue
                if CODE_LIKE.search(t):
                    report(f, idx + 1, "business-text", f"code term \x60{t[:50]}\x60 in product text — say it in business words")
            plain = re.sub(r"\x60[^\x60]*\x60|\[[^\]]*\]\([^)]*\)|https?://\S+", "", cell)
            for w in CAMEL_WORD.findall(plain):
                report(f, idx + 1, "business-text", f"code-like word '{w}' in product text")


def check_sweep(sweep: Path, rep: Report):
    """sweep.md candidates are numbered K1, K2… once each: other IDs escape the disposition check."""
    seen = {}
    for t in tables(read_text(sweep).splitlines()):
        ci = t.col("id")
        if ci is None or t.col("candidate") is None:
            continue
        for ln, cells in t.rows:
            if is_placeholder_row(cells) or ci >= len(cells):
                continue
            ident = cell_value(cells[ci])
            if not EVIDENCE_MARK.search(" | ".join(cells)):
                rep.err(sweep, ln + 1, "evidence", f"{ident} carries no evidence ([Code: …], [Search: …] or [Gray area / To validate])")
            if not re.fullmatch(r"K\d+", ident):
                rep.err(sweep, ln + 1, "sweep", f"candidate ID '{ident}' must be K<n> (number after the last K of the table)")
            elif ident in seen:
                rep.err(sweep, ln + 1, "sweep", f"{ident} used twice (also line {seen[ident]})")
            else:
                seen[ident] = ln + 1


def template_misses_quote() -> str:
    """The quoted 'What this tool misses' text of the skill's dossier template, whitespace-normalised."""
    tpl = Path(__file__).resolve().parent.parent / "templates" / "dossier.md"
    if not tpl.is_file():
        return ""
    m = re.search(r"\*\*What this tool misses\*\*[^\"]*\"([^\"]+)\"", read_text(tpl))
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


# the search passes of triage and full: three open hunts and two line-by-line logic readings (measured in v12-v14)
CANDIDATE_FILES = [("hunt-A.md", "HA"), ("hunt-B.md", "HB"), ("hunt-C.md", "HC"), ("logic-A.md", "LA"), ("logic-B.md", "LB")]
# the two discovery readers: the product side and the tech / operations side, sources of README Parts I-III,
# with the sections their briefs ask for (a skipped or misdirected run leaves them out)
EXPLAIN_FILES = ("explain-product.md", "explain-system.md")
EXPLAIN_SECTIONS = {"explain-product.md": ("Actors", "Journeys", "Business rules", "Glossary"),
                    "explain-system.md": ("Components and stores", "Main flows", "Jobs and schedules", "Runbook")}
CAND_ID = r"(?:H[A-Z]?\d+|L[A-Z]\d+)"


def candidate_ids(path: Path, prefix: str, rep: Report) -> list:
    """IDs of the candidate table of a hunt or logic file; an error when the file has neither a table with an
    ID column and a candidate or mechanism column, nor a 'No candidate' line."""
    text = read_text(path)
    found, parsed, seen = [], False, {}
    for tb in tables(text.splitlines()):
        ci = tb.col("id")
        if ci is None or (tb.col("candidate") is None and tb.col("mechanism") is None):
            continue
        parsed = True
        for ln, cells in tb.rows:
            if is_placeholder_row(cells):
                continue
            ident = cell_value(cells[ci]) if ci < len(cells) else ""
            if not re.fullmatch(rf"{prefix}\d+", ident):
                # a row without its ID would escape the take-up check
                rep.err(path, ln + 1, "hunt", f"candidate ID '{ident}' must be {prefix}<n>")
            elif ident in seen:
                rep.err(path, ln + 1, "hunt", f"{ident} used twice (also line {seen[ident]}): one 'from {ident}' would "
                                              "dispose of both")
            else:
                seen[ident] = ln + 1
                found.append((ident, ln + 1))
    if not parsed and not re.search(r"(?im)^\W*no candidate\b", text):
        rep.err(path, None, "hunt", "no candidate table (columns ID and Candidate risk / Mechanism) and no 'No candidate' "
                                    "line: its candidates would escape the take-up check")
    return found


def taken_up(sweep_text: str) -> set:
    """Candidate IDs the sweep disposes of: named after 'from' or 'also' in a candidate row, or opening a line of
    'Refuted hunt candidates' that cites the lines refuting it."""
    done = set()
    for tb in tables(sweep_text.splitlines()):
        if tb.col("id") is None or tb.col("candidate") is None:
            continue
        for _, cells in tb.rows:
            row = " | ".join(cells)
            for m in re.finditer(rf"\b(?:from|also)\s+({CAND_ID}(?:\s*(?:,|and|/)\s*{CAND_ID})*)", row):
                done.update(re.findall(CAND_ID, m.group(1)))
    sec = re.search(r"\*\*Refuted hunt candidates\*\*(.*?)(?=\n\*\*[A-Z]|\n#|\Z)", sweep_text, re.S)
    if sec:
        for line in sec.group(1).splitlines():
            m = re.match(rf"\s*-\s*\**({CAND_ID})\b", line)
            if m and (EVIDENCE_MARK.search(line) or BACKTICK_CITE_RE.search(line)):
                done.add(m.group(1))
    return done


def check_hunt(dossier, rep: Report, mode: str = "full"):
    """The search passes and the discovery readers exist (the readers with their sections), and every candidate the
    passes list is disposed of in sweep.md: merged as a K row ('from HA2'), noted on the K row it duplicates
    ('also LB1'), or refuted with the lines that refute it. An ID merely mentioned in prose does not count."""
    sweep = dossier.root / "sweep.md"
    if mode in ("triage", "full"):
        for name in [n for n, _ in CANDIDATE_FILES] + list(EXPLAIN_FILES):
            if not (dossier.root / name).is_file():
                rep.err(dossier.root / name, None, "hunt", f"{name} is missing: the {mode} mode runs three open hunts, two "
                                                           "logic readings and two discovery readers (references/orchestration.md, "
                                                           "Step 2b)")
    for name, wanted in EXPLAIN_SECTIONS.items():
        path = dossier.root / name
        if path.is_file():
            secs = sections(read_text(path))
            for title in wanted:
                sec = find_section(secs, title, 2)
                if not sec or not section_has_body(sec):
                    rep.err(path, None, "discovery", f"'## {title}' is missing or empty: the README's product and operations "
                                                     "parts are written from it (templates/explain-*-brief.md)")
    if not sweep.is_file():
        return
    done = taken_up(read_text(sweep))
    files = [(dossier.root / name, prefix) for name, prefix in CANDIDATE_FILES]
    legacy = dossier.root / "hunt.md"
    if legacy.is_file():
        files.append((legacy, "H"))
    for path, prefix in files:
        if not path.is_file():
            continue
        for ident, ln in candidate_ids(path, prefix, rep):
            if ident not in done:
                rep.err(path, ln, "hunt", f"{ident} is not disposed of in sweep.md: merge it as a K row ('from {ident}' in "
                                          f"Mechanism), note it on the K row it duplicates ('also {ident}'), or refute it under "
                                          "'Refuted hunt candidates' with the lines that refute it")


DEPLOY_FILE = re.compile(r"(^|/)(Dockerfile[^/]*|Containerfile|docker-compose[^/]*\.ya?ml|compose\.ya?ml|Chart\.yaml|Procfile|"
                         r"serverless\.ya?ml|app\.ya?ml|fly\.toml|render\.yaml|[^/]+\.tf|kustomization\.ya?ml)$", re.I)


def deployment_files(dossier) -> list:
    """Deployment descriptions tracked at the audited commits (container files, compose, Helm, Terraform…)."""
    out = []
    for r in dossier.repos:
        try:
            files = FileSource.get(r)._list()
        except Exception:  # an unreadable repo is reported by the snapshot check
            continue
        out += [f for f in files if DEPLOY_FILE.search(f) and not re.search(r"(^|/)(tests?|examples?|docs)/", f)]
    return sorted(out)


def diagram_nodes(kind: str, block: list) -> int:
    """Rough size of a diagram: nodes of a flowchart, participants or messages of a sequence, transitions of a
    state diagram, entities of a data model."""
    text = "\n".join(l for l in block[1:] if not l.strip().startswith("%%"))
    if kind in ("flowchart", "graph"):
        ids = set(re.findall(r"(?m)(?:^|-->|---|-\.->|==>|&)\s*\|?[^|\n]*\|?\s*([A-Za-z_][\w-]*)\s*(?=[\[\({>]|\s*(?:-->|---|-\.->|==>|&|$))", text))
        ids |= set(re.findall(r"([A-Za-z_][\w-]*)\s*[\[\({]", text))
        return len(ids - {"subgraph", "end", "direction", "click", "style", "classDef", "class"})
    if kind == "sequenceDiagram":
        return len(re.findall(r"(?m)^\s*[^:\n]+?-{1,2}(?:>>?|x|\))[+-]?\s*[^:\n]+:", text))
    if kind.startswith("stateDiagram"):
        return len(re.findall(r"-->", text))
    if kind in ("erDiagram", "classDiagram"):
        return len(set(re.findall(r"(?m)^\s*([A-Za-z_][\w-]*)\s*(?:\{|\|\||\}\||\|o|o\||\}o|o\{|<\|--|\*--|o--|-->)", text)))
    return 0


def sources_block(lines: list, after: int) -> tuple:
    """The 'Sources:' line right after a diagram and the '- …' lines under it: (found, number of citations)."""
    i = after
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines) or not re.match(r"\W*Sources?\b", lines[i], re.I):
        return False, 0
    block = [lines[i]]
    j = i + 1
    while j < len(lines) and re.match(r"\s*[-*]\s", lines[j]):
        block.append(lines[j])
        j += 1
    text = "\n".join(block)
    return True, len(EVIDENCE_MARK.findall(text)) + len(BACKTICK_CITE_RE.findall(text))


def check_diagrams(f: Path, text: str, secs: list, mode: str, rep: Report, deploy_files: list = ()):
    """The dossier is a picture of the system at the audited commit: a system map and a deployment view in
    section 4, the main flow and the states of the main money or access entity in section 5 (and the data model
    in full mode), each diagram followed by the code it was drawn from: at least one citation for every two
    nodes, steps or transitions it draws."""
    lines = text.splitlines()
    blocks = []
    for start, block in mermaid_blocks(text):
        body = [l.strip() for l in block if l.strip() and not l.strip().startswith("%%")]
        if body:
            blocks.append((start, block, body[0].split()[0]))

    def kinds_in(sec):
        return [(start, block, k) for start, block, k in blocks if sec and sec.start <= start - 1 < sec.end]

    s4, s5 = find_section(secs, "4.", 2), find_section(secs, "5.", 2)
    if s4:
        maps = [b for b in kinds_in(s4) if b[2] in ("flowchart", "graph")]
        if not maps:
            rep.err(f, s4.start + 1, "diagrams", "section 4 needs a system map: a Mermaid flowchart of the actors, components, "
                                                 "data stores, queues and external services, with what flows on each edge")
        elif diagram_nodes(maps[0][2], maps[0][1]) < 4:
            rep.warn(f, maps[0][0], "diagrams", "the system map draws fewer than 4 nodes: draw the actors, components, stores "
                                               "and external services the audit read")
        dep = re.search(r"\*\*Deployment\*\*(.*?)(?=\n\*\*[A-Z]|\n#|\Z)", s4.text, re.S)
        if not dep:
            rep.err(f, s4.start + 1, "diagrams", "section 4 needs a **Deployment** part: a Mermaid flowchart of the runtime units "
                                                 "(services, workers, schedules, stores) from the repo's deployment files, or "
                                                 "'none described in the repos'")
        elif "\x60\x60\x60mermaid" not in dep.group(1) and deploy_files:
            rep.err(f, s4.start + 1, "diagrams", f"the repos hold deployment files ({', '.join(deploy_files[:3])}"
                                                 f"{'…' if len(deploy_files) > 3 else ''}): draw the **Deployment** view from them")
    if s5:
        k5 = [k for _, _, k in kinds_in(s5)]
        if "sequenceDiagram" not in k5:
            rep.err(f, s5.start + 1, "diagrams", "section 5 needs the main flow as a Mermaid sequenceDiagram (the money or "
                                                 "access flow the sweep or the domains read end to end)")
        if not any(k.startswith("stateDiagram") for k in k5):
            rep.err(f, s5.start + 1, "diagrams", "section 5 needs the states of the main money or access entity as a Mermaid "
                                                 "stateDiagram-v2")
    if mode == "full" and (s4 or s5) and not any(k in ("erDiagram", "classDiagram") for _, _, k in kinds_in(s4) + kinds_in(s5)):
        rep.err(f, (s4 or s5).start + 1, "diagrams", "full mode: draw the **Data model** (Mermaid erDiagram of the entities, "
                                                     "what each stores and which one is the money record) in section 4 or 5")
    for start, block, kind in blocks:
        found, n_cites = sources_block(lines, start + len(block) + 1)
        if not found or not n_cites:
            rep.err(f, start, "diagrams", "diagram without a 'Sources:' line right after it citing the code it draws "
                                          "(\x60path:L1-L2\x60, one per node or edge, as a list under the line)")
            continue
        size = diagram_nodes(kind, block)
        need = max(1, (size + 1) // 2)
        if n_cites < need:
            rep.warn(f, start, "diagrams", f"{kind} draws {size} nodes, steps or transitions but its Sources cite {n_cites}: "
                                          f"cite at least {need} (one for every two), each next to what it backs")


def section_has_body(sec) -> bool:
    body = [l for l in sec.lines if l.strip() and not l.lstrip().startswith("#") and not PENDING.search(l)]
    return bool(body)


def check_evidence_rows(path: Path, text: str, section_titles: tuple, rep: Report, level: int = 2):
    """Every row of these tables must carry its proof (EVIDENCE_MARK): an uncited claim would
    never reach a verifier. UNKNOWN / N/A verdicts and dispositions that defer to another row are exempt."""
    secs = sections(text)
    for title in section_titles:
        sec = find_section(secs, title, level)
        if not sec:
            continue
        for tb in tables(sec.lines, sec.start + 1):
            cx = tb.col("verdict", "disposition")
            for ln, cells in tb.rows:
                if is_placeholder_row(cells) or not "".join(cells[1:]).strip():
                    continue
                row = " | ".join(cells)
                exempt = cx is not None and cx < len(cells) and re.match(r"\W*(UNKNOWN|N/A|out of scope|merged into)\b", cells[cx], re.I)
                if EVIDENCE_MARK.search(row) or exempt:
                    continue
                rep.err(path, ln + 1, "evidence", f"row in '{sec.title}' carries no evidence ([Code: …], [Search: …], "
                                                  "[Integration: …] or [Gray area / To validate])")


def check_questions(path: Path, rep: Report) -> list:
    """Q lines of a domain file, sweep.md or shared.md: Owner and a valid 'Answer from'."""
    questions = parse_questions(path)
    for q in questions:
        if not (q.owner and q.answer_from):
            rep.err(path, q.line, "questions", f"{q.qid} lacks Owner / Answer from fields")
        elif q.answer_from.split()[0] not in ("code", "deployment", "business", "observation"):
            rep.err(path, q.line, "questions", f"{q.qid}: 'Answer from' must be code | deployment | business | observation")
    return questions


def check_readme_evidence(f: Path, text: str, secs: list, rep: Report):
    """A README row that states a risk or a rule carries its proof or the ID of the dossier row that
    does (K<n>, R<nn>.<k>, I<n>, S<n>, Q<nn>.<k>); an absolute sentence in Parts I–III without either
    is a warning."""
    for sec in [s for s in secs if s.level >= 2]:
        if re.match(r"(glossary|\d+\.\s*glossary|data requests|engineering checks)", sec.title, re.I):
            continue
        for tb in tables(sec.lines, sec.start + 1):
            if tb.col("risk", "rule", "business formulation", "invariant", "finding", "claim", "cause") is None:
                continue  # coverage and other bookkeeping tables state no claim
            for ln, cells in tb.rows:
                if is_placeholder_row(cells) or not "".join(cells[1:]).strip():
                    continue
                row = " | ".join(cells)
                if not (EVIDENCE_MARK.search(row) or ID_REF.search(row)):
                    rep.err(f, ln + 1, "evidence", f"row in '{sec.title}' has no evidence and no ID of the row that holds it")
    dec, trust = find_section(secs, "Decisions to take"), find_section(secs, TRUST_SECTION)
    dec_lines = range(dec.start + 1, dec.start + 2 + len(dec.lines)) if dec else range(0)
    trust_lines = range(trust.start + 1, trust.start + 2 + len(trust.lines)) if trust else range(0)
    part1 = find_section(secs, "Part I", 1)
    start = part1.start if part1 else len(text.splitlines())
    in_code = False
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("\x60\x60\x60"):
            in_code = not in_code
        if in_code or i in trust_lines or not ABSOLUTE.search(line) or line.lstrip().startswith(("|", "#", ">")):
            continue
        if EVIDENCE_MARK.search(line) or ID_REF.search(line):
            continue
        if i in dec_lines:
            rep.err(f, i, "evidence", "absolute claim on the decisions page without evidence or an ID")
        elif i > start:
            rep.warn(f, i, "evidence", "absolute claim without evidence or an ID on the same line")


def check_readme(dossier, domains: list, rep: Report, mode: str, vstats: dict):
    f = dossier.readme
    if not f.is_file():
        rep.err(f, None, "structure", "README.md missing")
        return False
    text = read_text(f)
    lines = text.splitlines()
    secs = sections(text)
    pending = bool(PENDING.search(text))
    if pending:
        rep.err(f, None, "structure", "README.md still has \x60_pending_\x60 sections: it cannot be delivered")
    for s in (TRIAGE_SECTIONS if mode == "triage" else README_SECTIONS):
        sec = find_section(secs, s)
        if not sec:
            rep.err(f, None, "structure", f"missing section starting with '{s}'")
        elif sec.level >= 2 and not section_has_body(sec) and not any(x.start > sec.start and x.level > sec.level
                                                                      and x.start < sec.start + len(sec.lines) for x in secs):
            rep.err(f, sec.start + 1, "structure", f"section '{sec.title}' is empty: write its content, or 'none' with the reason")
    numbered = [re.match(r"(\d+)\.", s.title).group(1) for s in secs if s.level == 2 and re.match(r"\d+\.", s.title)]
    for n in sorted({n for n in numbered if numbered.count(n) > 1}):
        rep.err(f, None, "structure", f"section number {n}. used more than once")
    check_readme_evidence(f, text, secs, rep)
    check_diagrams(f, text, secs, mode, rep, deployment_files(dossier))
    if "How to read this dossier" not in text:
        rep.err(f, None, "structure", "the 'How to read this dossier' legend is missing (it explains the confidence tags)")
    for i, line in enumerate(lines, 1):
        m = DRAFT_TEXT.search(line)
        if m:
            rep.err(f, i, "structure", f"'{m.group(0)}': the page says it is not finished; finish it or remove the sentence")
    dec = find_section(secs, "Decisions to take")
    part1 = find_section(secs, "Part I", 1)
    part2 = find_section(secs, "Part II", 1)
    if dec and part1 and dec.start > part1.start:
        rep.err(f, dec.start + 1, "decisions", "'Decisions to take' must come before Part I")

    # verification level
    level = re.search(r"Verification level:\s*\**\s*(observed|reproduced|code only)", text, re.I)
    if not level:
        rep.err(f, None, "verification", "header must state 'Verification level: observed | reproduced | code only'")
    else:
        lv = level.group(1).lower()
        has_obs = bool(re.search(r"\[(?:Verified UI/Code|Integration:)", text + "".join(read_text(d["path"]) for d in domains)))
        has_rep = bool(re.search(r"\[Reproduced:", text + "".join(read_text(d["path"]) for d in domains)))
        if lv == "observed" and not has_obs:
            rep.err(f, None, "verification", "level 'observed' but no [Integration: …] evidence anywhere")
        if lv == "reproduced" and not (has_rep or has_obs):
            rep.err(f, None, "verification", "level 'reproduced' but no [Reproduced: …] evidence anywhere")
        if lv == "code only" and dec and "reproduced" not in dec.text.lower():
            rep.err(f, dec.start + 1, "verification", "code-only dossier: say on the decisions page that no risk was reproduced")

    # decisions: product decisions vs engineering checks
    all_q = [q for d in domains for q in d["questions"]]
    for extra in (dossier.root / "sweep.md", dossier.shared):
        if extra.is_file():
            all_q += check_questions(extra, rep)  # triage questions live in sweep.md
    blocking = [q for q in all_q if q.blocks and q.status == "open"]
    prod = find_section(secs, "Product decisions")
    eng = find_section(secs, "Engineering checks")
    if dec and not (prod and eng):
        rep.err(f, dec.start + 1, "decisions", "'Decisions to take' needs '### Product decisions' and '### Engineering checks'")
    dec_text = dec.text if dec else ""
    for q in blocking:
        if not has_id(dec_text, q.qid):
            rep.err(f, dec.start + 1 if dec else None, "decisions", f"blocking question {q.qid} ({q.file.name}) missing from 'Decisions to take'")
        if prod and q.answer_from.startswith("code") and has_id(prod.text, q.qid):
            rep.err(f, prod.start + 1, "decisions", f"{q.qid} is answerable from code: it is an engineering check, not a product decision")
        if q.answer_from.startswith("code"):
            rep.err(q.file, q.line, "decisions", f"{q.qid} blocks and is answerable from code: read the code before delivery, "
                                                  "or reclassify it with the reason it cannot be read (e.g. dependency absent → deployment)")
    # engineering checks are defined questions, and none is answerable from code at delivery
    if eng:
        defined = {q.qid: q for q in all_q}
        for tb in tables(eng.lines, eng.start + 1):
            ci, ca = tb.col("#", "id"), tb.col("answer from")
            if ci is None:
                continue
            for ln, cells in tb.rows:
                if is_placeholder_row(cells) or ci >= len(cells):
                    continue
                ident = cell_value(cells[ci])
                if ident in ("", "—", "-", "NONE", "N/A"):
                    continue  # "none" row
                if not re.fullmatch(r"Q\d{2}\.\d+", ident):
                    rep.err(f, ln + 1, "decisions", f"engineering check '{ident}' must be a question ID Q<nn>.<k> written as a "
                                                    "question line in sweep.md, shared.md or a domain file")
                elif ident not in defined:
                    rep.err(f, ln + 1, "decisions", f"{ident} has no question line in sweep.md, shared.md or a domain file")
                if ca is not None and ca < len(cells) and cell_value(cells[ca]).startswith("CODE"):
                    rep.err(f, ln + 1, "decisions", f"{ident} is answerable from code: read it before delivery, or say why it "
                                                    "cannot be read here and reclassify it")

    # how far to trust this: the decider sees the evidence level before acting on the list
    trust = find_section(secs, TRUST_SECTION)
    if not trust:
        rep.err(f, dec.start + 1 if dec else None, "trust", f"'Decisions to take' needs a '### {TRUST_SECTION}' block "
                                                         "(verification level and counts, what was not read, the tool's measured limits)")
    elif vstats.get("tables"):
        for label, n in (("citations checked", vstats["checked"]), ("failed before fixes", vstats["failed"])):
            if not re.search(rf"\b{n}\b", trust.text):
                rep.err(f, trust.start + 1, "trust", f"'{TRUST_SECTION}' must state the {label} ({n}, from the verifier tables)")
        n = vstats.get("rejected", 0)
        if n and not re.search(rf"\b{n}\b[^\n.]*\brejected\b|\brejected\b[^\n.]*\b{n}\b", trust.text, re.I):
            rep.err(f, trust.start + 1, "trust", f"'{TRUST_SECTION}' must say how many failures were rejected ({n}): "
                                                 "the verifier was overruled there")
    own_text = re.sub(r"\*\*What this tool misses\*\*[^\n]*", "", trust.text) if trust else ""
    if trust and not re.search(r"cost[^\n]*\d", own_text, re.I):
        rep.err(f, trust.start + 1, "trust", "state the cost of this dossier (mode, tokens or agent time, with a number)")
    if trust:
        quote = template_misses_quote()
        if quote and quote not in re.sub(r"\s+", " ", trust.text):
            rep.err(f, trust.start + 1, "trust", "'What this tool misses' must be the template's text, word for word "
                                                 "(templates/dossier.md): a stale copy states measurements the evals no longer show")
    if dec and trust and not re.search(r"\*\*Top three\*\*", "\n".join(lines[dec.start:trust.start])):
        rep.err(f, dec.start + 1, "decisions", "open the decisions page with '**Top three**': the three decisions that matter "
                                               "most, each with what doing nothing exposes and who decides, before the trust block")
    if prod:
        for tb in tables(prod.lines, prod.start + 1):
            co = tb.col("options")
            if co is None:
                continue
            for ln, cells in tb.rows:
                if not is_placeholder_row(cells) and co < len(cells) and not COST_OK.search(cells[co]):
                    rep.err(f, ln + 1, "decisions", "each option needs a cost: a size class (S / M / L, engineer-days), "
                                                    "even rough, with 'to be confirmed by <owner>' when unsure")
                cdf = tb.col("default")
                if (not is_placeholder_row(cells) and cdf is not None and cdf < len(cells)
                        and re.match(r"\W*fix\b", cells[cdf], re.I)):
                    rep.err(f, ln + 1, "decisions", "the default is what happens if nobody decides: the status quo "
                                                    "('accept: the risk stays'), never a fix")
                if not is_placeholder_row(cells) and co < len(cells) and OPTION_TECH.search(cells[co]):
                    rep.warn(f, ln + 1, "decisions", f"option names a mechanism ('{OPTION_TECH.search(cells[co]).group(0)}'): "
                                                    "say what changes for the business; the fix goes in Part II")
        eng_text = eng.text if eng else ""
        answered = {q.qid for q in all_q if q.status != "open"}
        sec0_ = find_section(secs, "0.")
        scope = [s for s in (prod, sec0_) if s]
        for s in scope:
            for k, line in enumerate(s.lines):
                for qid in sorted(set(re.findall(r"\bQ\d{2}\.\d+\b", line))):
                    if qid in answered or has_id(eng_text, qid) or re.search(r"does not block", line, re.I):
                        continue
                    if has_id(prod.text, qid) and any(q.qid == qid and q.answer_from.startswith("business") for q in all_q):
                        continue  # a business question on the decisions page is the decision itself
                    rep.err(f, s.start + 2 + k, "decisions", f"a row waits for {qid}: list it under 'Engineering checks' "
                                                             "with its owner, answer it, or write 'does not block' on the row")
    data_ids = set()
    dreq = find_section(secs, "Data requests")
    if dreq:
        data_ids = set(re.findall(r"\|\s*\**(D\d+)\**\s*\|", dreq.text))
        for tb in tables(dreq.lines, dreq.start + 1):
            crun, capp = tb.col("run by"), tb.col("approver")
            if crun is None or capp is None:
                rep.err(f, tb.start + 1, "data-request", "data requests need 'Run by' and 'Approver' columns (roles)")
                continue
            for ln, cells in tb.rows:
                if is_placeholder_row(cells):
                    continue
                row = " | ".join(cells)
                for ci, label in ((crun, "Run by"), (capp, "Approver")):
                    if ci >= len(cells) or not cells[ci].strip() or re.search(r"\baudit\b", cells[ci], re.I) and label == "Run by":
                        rep.err(f, ln + 1, "data-request", f"'{label}' must name a role (the audit never runs a request itself)")
                if re.search(r"\bprod(?:uction)?\b", row, re.I) and not re.search(r"\b(read replica|replica|copy|export)\b", row, re.I):
                    rep.err(f, ln + 1, "data-request", "a request on production data runs on a read replica or a copy the owner holds: say which")
    for sec in [s for s in (prod, find_section(secs, "0.")) if s]:
        for t in tables(sec.lines, sec.start + 1):
            ci = t.col("impact")
            if ci is None:
                if sec is prod:
                    rep.err(f, t.start + 1, "decisions", "product decisions table needs an 'Impact' column")
                continue
            for ln, cells in t.rows:
                if is_placeholder_row(cells) or ci >= len(cells):
                    continue
                cell = cells[ci]
                if not IMPACT_OK.search(cell):
                    rep.err(f, ln + 1, "impact", "impact must give an amount or a count, or 'unknown (D<n>)' pointing at a data request")
                elif not impact_bounded(cell):
                    rep.warn(f, ln + 1, "impact", "unknown impact without the exposure the code bounds ('per occurrence: …', 'who: …')")
                for d_id in re.findall(r"\bD\d+\b", cell):
                    if d_id not in data_ids:
                        rep.err(f, ln + 1, "impact", f"{d_id} is not in 'Data requests'")

    # risk matrix: ranked, IDs defined
    sec0 = find_section(secs, "0.")
    known = {q.qid for q in all_q}  # questions of domain files, sweep.md and shared.md
    for d in domains:
        known.update(q.qid for q in d["questions"])
        known.update(re.findall(r"\|\s*\**(R\d{2}\.\d+)\**\s*\|", read_text(d["path"])))
    if dossier.shared.is_file():
        known.update(re.findall(r"\|\s*\**(S\d+)\**\s*\|", read_text(dossier.shared)))
    sweep = dossier.root / "sweep.md"
    if sweep.is_file():
        known.update(re.findall(r"\|\s*\**(K\d+)\**\s*\|", read_text(sweep)))
    if sec0 and not any(tb.col("rank") is not None and tb.col("impact") is not None for tb in tables(sec0.lines, sec0.start + 1)):
        rep.err(f, sec0.start + 1, "risk-matrix", "section 0 must hold the ranked risk matrix (Rank, Risk, IDs, Impact): "
                                                 "a matrix elsewhere escapes every check of ranking, IDs and decisions")
    for part in ("Part I", "Part II", "Part III"):
        s = find_section(secs, part)
        if s and s.level != 1:
            rep.err(f, s.start + 1, "structure", f"'{s.title}' must be a level-1 heading ('# {part} — …'), as in the template")
    if sec0:
        for t in tables(sec0.lines, sec0.start + 1):
            ci, cid = t.col("impact"), t.col("ids", "rule", "source")
            if ci is None or cid is None:
                continue
            cr = t.col("rank")
            if cr is None:
                rep.err(f, t.start + 1, "risk-matrix", "risk matrix needs a 'Rank' column (1 = first to act on)")
            ranks = []
            for ln, cells in t.rows:
                if is_placeholder_row(cells):
                    continue
                if cr is not None and cr < len(cells):
                    m = re.search(r"\d+", cells[cr])
                    ranks.append(int(m.group(0)) if m else 10 ** 6)
                ids = re.findall(r"\b(R\d{2}\.\d+|S\d+|Q\d{2}\.\d+|K\d+)\b", cells[cid]) if cid < len(cells) else []
                if not ids and not re.search(r"\bI[1-5]\b", cells[cid] if cid < len(cells) else ""):
                    rep.err(f, ln + 1, "risk-matrix", "risk row cites no R / I / S / K ID")
                cl = t.col("likelihood")
                rank = ranks[-1] if cr is not None and ranks else None
                today = cl is not None and cl < len(cells) and "today" in cells[cl].lower()
                if ids and dec and ((rank is not None and rank <= 10) or today) and not any(has_id(dec.text, i) for i in ids):
                    why = "happens today" if today else f"rank {rank}"
                    rep.err(f, ln + 1, "decisions", f"risk {'/'.join(ids)} ({why}) has no row on 'Decisions to take'")
                for i in ids:
                    if i not in known:
                        rep.err(f, ln + 1, "risk-matrix", f"cites {i}, which no domain file, shared.md or sweep.md defines")
            if ranks and ranks != sorted(ranks):
                rep.err(f, t.start + 1, "risk-matrix", "rows must be sorted by Rank")

    # coverage table
    declared = {d["num"]: d["declared"] for d in domains}
    for t in tables(lines):
        cs, cd = t.col("status"), t.col("domain")
        if cs is None or cd is None or t.col("passes") is None:
            continue
        for ln, cells in t.rows:
            m = re.match(r"\D*(\d{2})", cells[cd]) if cd < len(cells) else None
            if not m or m.group(1) not in declared or cs >= len(cells):
                continue
            row_status = re.search(r"COVERED \(code only\)|COVERED|PARTIAL|BLOCKED", cells[cs])
            if row_status and declared[m.group(1)] and row_status.group(0) != declared[m.group(1)]:
                rep.err(f, ln + 1, "coverage", f"domain {m.group(1)}: '{row_status.group(0)}' here, '{declared[m.group(1)]}' in its exit contract")

    # sweep candidates must each get a disposition
    if sweep.is_file():
        corpus = text + "".join(read_text(d["path"]) for d in domains)
        for k in sorted(set(re.findall(r"\|\s*\**(K\d+)\**\s*\|", read_text(sweep))), key=lambda x: int(x[1:])):
            if not re.search(rf"\b{k}\b[^\n]*\b(confirmed|refuted|out of scope|merged)\b|\b(confirmed|refuted|out of scope|merged)\b[^\n]*\b{k}\b", corpus, re.I):
                rep.err(sweep, None, "sweep", f"candidate {k} has no disposition (confirmed / refuted / out of scope / merged) in any domain file or README")

    end = part2.start if part2 else len(lines)
    lint_business(f, lines, 0, end, rep, level="ERROR", skip_cols=("name in code", "code"))
    check_rules_map(f, secs, rep)
    gloss = find_section(secs, "1.") or find_section(secs, "Glossary")
    defined_terms = set()
    if gloss:
        for tb in tables(gloss.lines, gloss.start + 1):
            ct = tb.col("business term", "term")
            for _, cells in tb.rows:
                if ct is not None and ct < len(cells):
                    defined_terms.update(w.lower() for w in CODE_WORDS.findall(cells[ct]))
    gl_lines = range(gloss.start + 1, gloss.start + 2 + len(gloss.lines)) if gloss else range(0)
    fence = False
    for i in range(0, end):
        line = lines[i]
        if re.match(r"^\s*(\x60\x60\x60|~~~)", line):
            fence = not fence
        if fence or line.startswith(">") or (i + 1) in gl_lines:
            continue
        plain = re.sub(r"\x60[^\x60]*\x60|\[[^\]]*\]|https?://\S+", "", line)
        for w in CODE_WORDS.findall(plain):
            if w.lower() not in defined_terms:
                rep.warn(f, i + 1, "business-text", f"'{w}' reads as code to a product owner: say it in business words, "
                                                   "or define it in the glossary")
                break
    trust_lines = range(trust.start + 1, trust.start + 2 + len(trust.lines)) if trust else range(0)
    for i, line in enumerate(lines, 1):
        if PROCESS_WORDS.search(line) and not line.startswith(">") and i not in trust_lines:
            rep.warn(f, i, "process-text", f"run-log wording in the deliverable: '{PROCESS_WORDS.search(line).group(0)}'")
    return not pending


RULES_TARGET = 10


def check_rules_map(f: Path, secs: list, rep: Report):
    """Section 3 is the product-to-code map: each business rule with the line that enforces it, in a Code column."""
    sec3 = find_section(secs, "3.", 2)
    if not sec3:
        return  # a missing required section is reported by the structure check
    linked = 0
    for tb in tables(sec3.lines, sec3.start + 1):
        rows = [(ln, cells) for ln, cells in tb.rows if not is_placeholder_row(cells)]
        co = tb.col("code")
        if co is None:
            if rows:
                rep.err(f, tb.start + 1, "rules", "a business-rules table without its Code column (templates/dossier.md): "
                                                  "each rule with the line that enforces it")
            continue
        for ln, cells in rows:
            cell = cells[co] if co < len(cells) else ""
            if BACKTICK_CITE_RE.search(cell) or re.search(r"\[Code:\s*[^\]\s]+:\d", cell):
                linked += 1
            else:
                rep.warn(f, ln + 1, "rules", "rule without its code: cite the line that enforces it, or say why in Confidence & risk")
    if linked == 0:
        rep.err(f, sec3.start + 1, "rules", "section 3 links no business rule to its code: the dossier's product-to-code map is empty")
    elif linked < RULES_TARGET:
        rep.warn(f, sec3.start + 1, "rules", f"section 3 links {linked} business rule(s) to their code (aim: {RULES_TARGET} or more)")


def check_design_docs(dossier, rep: Report):
    ddir = dossier.root / "design"
    for f in sorted(ddir.glob("*.md")) if ddir.is_dir() else []:
        lines = read_text(f).splitlines()
        for i, l in enumerate(lines, 1):
            if "{{" in l:
                rep.err(f, i, "structure", "unreplaced template placeholder '{{…}}' in a Design Doc")
        annex = next((i for i, l in enumerate(lines) if l.lower().startswith("## technical annex")), len(lines))
        lint_business(f, lines, 0, annex, rep, level="ERROR", skip_cols=("source",))


# ---------------------------------------------------------------- main


def detect_mode(dossier) -> str:
    if dossier.phase0.is_file():
        m = re.search(r"Mode:\s*\**\s*(triage|full|update|diff)", read_text(dossier.phase0), re.I)
        if m:
            return m.group(1).lower()
    return "full"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dossier")
    ap.add_argument("--repo", action="append", default=[], help="name=path, overrides phase0.md")
    ap.add_argument("--patterns", help="file of extra sensitive-data regexes, one per line")
    ap.add_argument("--domain", action="append", default=[], help="check only these domain numbers")
    ap.add_argument("--extract-dir", help="write per-file citation sheets for the evidence verifier")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="warnings fail too")
    args = ap.parse_args()

    if shutil.which("git") is None:
        print("git is required (citations are resolved at the audited commit)", file=sys.stderr)
        return 2
    overrides = dict(r.split("=", 1) for r in args.repo)
    dossier = load_dossier(Path(args.dossier), overrides)
    rep = Report(dossier.root)
    if not dossier.repos:
        rep.err(dossier.phase0, None, "snapshot", "no repo/commit found in phase0.md Snapshot table; pass --repo name=path")
    for r in dossier.repos:
        if not Path(str(r.path)).is_absolute():
            rep.err(dossier.phase0, None, "snapshot", f"{r.name}: write the repo's absolute path in the Snapshot table "
                                                      f"('{r.path}' depends on the directory the check runs from)")
        if not FileSource.get(r).available():
            rep.err(dossier.phase0, None, "snapshot", f"{r.name}: cannot read {r.sha[:10]} in {r.path} ({FileSource.get(r).error})")
    mode = detect_mode(dossier)

    files = list(dossier.domain_files)
    wanted = {d.zfill(2) for d in args.domain}
    if wanted:
        files = [p for p in files if p.name[:2] in wanted]
        if not files:
            rep.err(dossier.root, None, "usage", f"no domain file matches --domain {', '.join(sorted(wanted))}")
    delivering = not wanted and dossier.readme.is_file()
    domains = [check_domain(p, rep, delivering) for p in files]

    cite_files = files + ([dossier.shared] if dossier.shared.is_file() and not wanted else [])
    sweep = dossier.root / "sweep.md"
    if sweep.is_file() and not wanted:
        cite_files.append(sweep)
        check_sweep(sweep, rep)
    if (sweep.is_file() or dossier.readme.is_file()) and not wanted:
        check_hunt(dossier, rep, mode)  # at delivery the passes and discovery files must exist even without sweep.md
    if dossier.readme.is_file() and not wanted:
        cite_files.append(dossier.readme)  # the reader reads it: its citations are verified like the others
    prio_of = {d["file"]: d["priority"] for d in domains}
    prio_of.update({"shared.md": "P0", "sweep.md": "P0"})
    # sheets copy audited code: a relative dir lives in the dossier, never in the caller's cwd
    extract_dir = None
    if args.extract_dir:
        extract_dir = Path(args.extract_dir)
        if not extract_dir.is_absolute():
            extract_dir = dossier.root / extract_dir
        if dossier.root.resolve() not in (extract_dir.resolve(), *extract_dir.resolve().parents):
            rep.err(dossier.root, None, "usage", f"--extract-dir must be inside the dossier: {extract_dir}")
            extract_dir = None
    current: dict = {}
    cstats = check_citations(dossier, cite_files, prio_of, rep, extract_dir, current)

    every_md = sorted(p for p in dossier.root.rglob("*.md") if ".checks" not in p.parts)
    # rendered briefs are instructions with example citations, not claims: scanned for secrets only
    # the discovery reports are working notes: what the README keeps is re-cited there and checked
    all_md = [p for p in every_md if ".briefs" not in p.parts and p.name not in EXPLAIN_FILES]
    extra = []
    if args.patterns:
        for i, l in enumerate(Path(args.patterns).read_text(encoding="utf-8").splitlines()):
            if l.strip() and not l.startswith("#"):
                extra.append((f"pattern-{i + 1}", l.strip()))
    check_sensitive(every_md, rep, extra)
    for md in all_md:
        for i, line in enumerate(read_text(md).splitlines(), 1):
            bad = nonstd_citation(line)
            if bad:
                rep.err(md, i, "citation", f"'{bad}' is a citation the check cannot resolve: write it as \x60path:L1-L2\x60")
    check_mermaid(all_md, rep)
    delivered = not wanted and dossier.readme.is_file()
    p0_stems = {d["file"][:-3] for d in domains if d["priority"] == "P0"} | {
        x.stem for x in (dossier.shared, dossier.root / "sweep.md") if x.is_file()}
    keys_by_stem = {f.stem: {key for key, _line, _gray in items} for f, items in current.items()}
    vstats = check_verifier_tables(dossier, rep, delivered, p0_stems, keys_by_stem)
    if delivered:
        by_stem = {p.stem: p for p in cite_files}
        required = {s: by_stem[s] for s in p0_stems if s in by_stem}
        required["README"] = dossier.readme
        check_coverage(dossier, rep, current, required)
    if not wanted:
        check_readme(dossier, domains, rep, mode, vstats)
        check_design_docs(dossier, rep)

    errors = sum(1 for i in rep.items if i["level"] == "ERROR")
    warns = len(rep.items) - errors
    summary = {
        "dossier": str(dossier.root), "mode": mode, "errors": errors, "warnings": warns,
        "repos": [{"name": r.name, "path": str(r.path), "sha": r.sha, "target": r.target} for r in dossier.repos],
        "citations": cstats, "verifier": vstats,
        "domains": [dict({k: v for k, v in d.items() if k not in ("questions", "path")},
                         open_questions=sum(1 for q in d["questions"] if q.status == "open"),
                         blocking=[q.qid for q in d["questions"] if q.blocks and q.status == "open"]) for d in domains],
        "items": rep.items,
    }
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(f"Dossier: {dossier.root} (mode {mode})")
        for r in dossier.repos:
            print(f"  repo {r.name} @ {r.sha[:10]} ({r.target}) — {r.path}")
        if domains:
            print("\nDomain statuses (declared → computed):")
        for d in domains:
            flag = "" if d["declared"] == d["computed"] else "   ← differs"
            print(f"  {d['file']:<40} {d['priority'] or '??'}  {d['declared']} → {d['computed']}{flag}")
            for r in d["reasons"]:
                print(f"      · {r}")
        t = cstats.get("total", 0)
        print(f"\nCitations: {t} total · {cstats.get('valid', 0)} valid"
              + "".join(f" · {cstats[k]} {k.replace('_', ' ')}" for k in ("too_wide", "bare_name", "external", "unresolved", "symbol_miss", "extract_mismatch", "invalid") if cstats.get(k)))
        if vstats["tables"]:
            print(f"Verifier: {vstats['failed']}/{vstats['checked']} citations failed · {vstats['open']} without outcome")
        by_file = defaultdict(list)
        for i in rep.items:
            by_file[i["file"]].append(i)
        for fname, items in by_file.items():
            print(f"\n{fname}")
            for i in items:
                loc = f":{i['line']}" if i["line"] else ""
                print(f"  {i['level']:<5} [{i['check']}]{loc} {i['msg']}")
        print(f"\n{errors} error(s), {warns} warning(s)")
        if extract_dir:
            print(f"Citation sheets: {extract_dir}")
    return 1 if errors or (args.strict and warns) else 0


if __name__ == "__main__":
    sys.exit(main())
