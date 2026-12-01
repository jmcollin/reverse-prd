"""Shared parsing helpers for the reverse-prd dossier scripts (stdlib only)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
CODE_TAG_RE = re.compile(r"\[Code:\s*([^\]]+)\]")
CITATION_RE = re.compile(
    r"(?P<path>[^\s:;,\[\]`'\"()]+):(?P<l1>\d+)(?:\s*[-–]\s*L?(?P<l2>\d+))?"
    r"(?:\s+(?P<sym>[^;,\]]+))?"
)
QUESTION_RE = re.compile(r"\bQ(?P<dom>\d{2})\.(?P<num>\d+)\b")
STATUS_ORDER = {"BLOCKED": 0, "PARTIAL": 1, "COVERED (code only)": 2, "COVERED": 3}
MAX_CITATION_LINES = 40
TIERS = {"S": (20, 4), "M": (35, 7), "L": (50, 10)}  # exploration calls, files in depth (SKILL.md)


def has_id(text: str, ident: str) -> bool:
    """Exact ID match: Q01.1 is not found inside Q01.10."""
    return re.search(rf"(?<![\w.]){re.escape(ident)}(?![\w]|\.\d)", text) is not None


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- markdown


@dataclass
class Section:
    level: int
    title: str
    start: int  # 0-based line index of the heading
    end: int  # exclusive
    lines: list = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def outside_fence_mask(lines: list[str]) -> list[bool]:
    """True for lines that are not inside a fenced code block (fence lines are False)."""
    mask, inside = [], False
    for line in lines:
        if FENCE_RE.match(line):
            mask.append(False)
            inside = not inside
            continue
        mask.append(not inside)
    return mask


def sections(text: str) -> list[Section]:
    lines = text.splitlines()
    mask = outside_fence_mask(lines)
    heads = []
    for i, line in enumerate(lines):
        if not mask[i]:
            continue
        m = HEADING_RE.match(line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2).strip()))
    result = []
    for idx, (i, level, title) in enumerate(heads):
        end = len(lines)
        for j, lvl2, _ in heads[idx + 1:]:
            if lvl2 <= level:
                end = j
                break
        result.append(Section(level, title, i, end, lines[i + 1:end]))
    return result


def find_section(secs: list[Section], prefix: str, level: int | None = None) -> Section | None:
    p = prefix.lower()
    for s in secs:
        if (level is None or s.level == level) and s.title.lower().startswith(p):
            return s
    return None


def split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells, cur, in_code = [], [], False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line) and line[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


@dataclass
class Table:
    header: list
    rows: list  # list of (line_index, cells)
    start: int

    def col(self, *names: str) -> int | None:
        for n in names:
            for i, h in enumerate(self.header):
                if h.lower().startswith(n.lower()):
                    return i
        return None


def tables(lines: list[str], offset: int = 0) -> list[Table]:
    mask = outside_fence_mask(lines)
    result, i = [], 0
    sep = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
    while i < len(lines) - 1:
        if mask[i] and lines[i].lstrip().startswith("|") and sep.match(lines[i + 1] or ""):
            header = split_row(lines[i])
            rows, j = [], i + 2
            while j < len(lines) and mask[j] and lines[j].lstrip().startswith("|"):
                rows.append((offset + j, split_row(lines[j])))
                j += 1
            result.append(Table(header, rows, offset + i))
            i = j
        else:
            i += 1
    return result


def is_placeholder_row(cells: list[str]) -> bool:
    return all(not c or c.startswith("{{") or c in ("|",) for c in cells)


# ---------------------------------------------------------------- dossier


@dataclass
class Repo:
    name: str
    path: Path
    sha: str
    target: str = "commit"  # commit | worktree


@dataclass
class Dossier:
    root: Path
    repos: list
    domain_files: list

    @property
    def phase0(self) -> Path:
        return self.root / "phase0.md"

    @property
    def readme(self) -> Path:
        return self.root / "README.md"

    @property
    def shared(self) -> Path:
        return self.root / "shared.md"


def load_dossier(root: Path, repo_overrides: dict | None = None) -> Dossier:
    root = root.resolve()
    repos = parse_snapshot(root, repo_overrides or {})
    domain_dir = root / "domains"
    files = sorted(domain_dir.glob("*.md")) if domain_dir.is_dir() else []
    return Dossier(root, repos, files)


def parse_snapshot(root: Path, overrides: dict) -> list[Repo]:
    """Read the Snapshot table of phase0.md. Default first-repo path: <repo>/docs/reverse-prd/<system>/."""
    default_first = root.parent.parent.parent
    phase0 = root / "phase0.md"
    repos: list[Repo] = []
    if phase0.is_file():
        lines = read_text(phase0).splitlines()
        for t in tables(lines):
            c_repo, c_sha = t.col("repo"), t.col("commit")
            if c_repo is None or c_sha is None:
                continue
            c_path, c_target = t.col("path", "absolute path"), t.col("audit target")
            for _, cells in t.rows:
                if is_placeholder_row(cells) or len(cells) <= max(c_repo, c_sha):
                    continue
                name = cells[c_repo].strip("` ")
                sha_m = re.search(r"[0-9a-f]{7,40}", cells[c_sha])
                if not name or not sha_m:
                    continue
                raw_path = cells[c_path].strip("` ") if c_path is not None and c_path < len(cells) else ""
                target = "worktree" if c_target is not None and c_target < len(cells) and "worktree" in cells[c_target].lower() else "commit"
                path = Path(raw_path) if raw_path else (default_first if not repos else default_first.parent / name)
                repos.append(Repo(name, path, sha_m.group(0), target))
            if repos:
                break
    for name, p in overrides.items():
        found = [r for r in repos if r.name == name]
        if found:
            found[0].path = Path(p)
        else:
            repos.append(Repo(name, Path(p), git_head(Path(p))))
    if not repos and (default_first / ".git").exists():
        repos.append(Repo(default_first.name, default_first, git_head(default_first)))
    return repos


def git(repo: Path, *args: str) -> tuple:
    try:
        # quotepath=off: non-ASCII paths come back as UTF-8, not as "\303\251" escapes
        out = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
                             capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    if out.returncode != 0:
        return out.returncode, (out.stderr or out.stdout).decode("utf-8", errors="replace")
    return out.returncode, out.stdout.decode("utf-8", errors="replace")


def git_head(repo: Path) -> str:
    code, out = git(repo, "rev-parse", "HEAD")
    return out.strip() if code == 0 else ""


def domain_meta(path: Path) -> dict:
    text = read_text(path)
    first = next((l for l in text.splitlines() if l.startswith("# ")), "")
    m = re.search(r"\b(P[012])\b", first)
    num = re.match(r"(\d{2})", path.name)
    return {
        "priority": m.group(1) if m else None,
        "num": num.group(1) if num else None,
        "title": first[2:].strip(),
    }


# ---------------------------------------------------------------- citations


@dataclass
class Citation:
    file: Path  # dossier file holding it
    line: int  # 1-based line in that file
    raw: str
    repo: Repo | None
    path: str
    l1: int
    l2: int
    symbol: str
    context: str
    external: bool = False  # `<package>@<version>:<path>:<lines>`, a dependency read outside the repo

    @property
    def width(self) -> int:
        return self.l2 - self.l1 + 1


# extension-less build files are cited like any other file (`Makefile:12-14`, `docker/Dockerfile:3`)
BUILD_FILE = r"(?:[^`\s]*/)?(?:Makefile|Dockerfile|Containerfile|Gemfile|Rakefile|Jenkinsfile|Procfile|Justfile|Vagrantfile|Brewfile|Podfile|BUILD|WORKSPACE)"
BACKTICK_CITE_RE = re.compile(r"`((?:[^`\s]+\.[A-Za-z0-9]{1,6}|" + BUILD_FILE + r"|(?![^`\s]*://)[^`\s]*/[^`\s/.:]+):\d+(?:\s*[-–]\s*\d+)?(?:\s*,\s*L?\d+(?:\s*[-–]\s*L?\d+)?)*)(?:\s+[^`]*)?`")
EXTERNAL_RE = re.compile(
    r"^\s*(?P<pkg>@?[\w.\-/]+)@(?P<ver>[\w.\-+]+):(?P<path>[^\s:;,\]]+):(?P<l1>\d+)(?:\s*[-–]\s*(?P<l2>\d+))?"
)
# an extra range may carry the symbol of the whole citation: `a.php:85-94, 110-110 Class::method`
EXTRA_RANGE_RE = re.compile(r"^\s*L?(\d+)(?:\s*[-–]\s*L?(\d+))?(?:\s+(?P<sym>[^\s\d][^\]]*?))?\s*$")


def _cite_bodies(line: str):
    for tag in CODE_TAG_RE.finditer(line):
        yield tag.group(1)
    stripped = CODE_TAG_RE.sub("", line)
    for m in BACKTICK_CITE_RE.finditer(stripped):
        yield m.group(0).strip("`")


def iter_citations(file: Path, repos: list[Repo]):
    """Yield every code citation: `[Code: path:L1-L2 Symbol]` tags and backticked `path.ext:L1-L2`.

    Extra ranges after a path (`a.ts:10-12, 40-45`) reuse that path. Lines inside fenced
    blocks are skipped.
    """
    lines = read_text(file).splitlines()
    mask = outside_fence_mask(lines)
    for i, line in enumerate(lines):
        if mask[i]:
            yield from line_citations(file, i + 1, line, repos)


def citation_spans(line: str) -> list:
    """(start, end) of each citation's text in the line: `[Code: …]` tags, then backticked
    citations outside them. Removing a span's exact text leaves the line's claim unchanged."""
    spans = [m.span() for m in CODE_TAG_RE.finditer(line)]
    for m in BACKTICK_CITE_RE.finditer(line):
        if not any(a < m.end() and m.start() < b for a, b in spans):
            spans.append(m.span())
    return sorted(spans)


def line_citations(file, line_no: int, line: str, repos: list[Repo]):
    """The citations of one dossier line (`line_no` is 1-based)."""
    context = BACKTICK_CITE_RE.sub("", CODE_TAG_RE.sub("", line)).strip(" |-")
    for body in _cite_bodies(line):
        if "<" in body and ">" in body:
            continue  # template placeholder
        last = None
        for part in re.split(r"[;,]", body):
            ext = EXTERNAL_RE.match(part)
            if ext:
                l1, l2 = int(ext.group("l1")), int(ext.group("l2") or ext.group("l1"))
                yield Citation(file, line_no, ext.group(0).strip(), None, ext.group("path"), l1, l2, "",
                               context, external=True)
                last = None
                continue
            m = CITATION_RE.search(part)
            if m and not re.search(r"[A-Za-z].*[./]|[./].*[A-Za-z]|^(?:Makefile|Dockerfile|Containerfile|Gemfile|Rakefile|Jenkinsfile|Procfile|Justfile|Vagrantfile|Brewfile|Podfile|BUILD|WORKSPACE)$", m.group("path")):
                m = None  # "…:12" or a bare number is not a path
            if m:
                path = m.group("path").replace("\\", "/")
                while path.startswith("./"):
                    path = path[2:]
                last = (path, (m.group("sym") or "").strip())
                l1, l2 = int(m.group("l1")), int(m.group("l2") or m.group("l1"))
                raw = m.group(0)
                sym = last[1]
            else:
                m2 = EXTRA_RANGE_RE.match(part)
                if not (m2 and last):
                    continue
                l1, l2 = int(m2.group(1)), int(m2.group(2) or m2.group(1))
                raw = f"{last[0]}:{part.strip()}"
                # a trailing symbol is checked on its own range only: it may be defined below the earlier ones
                sym = (m2.group("sym") or "").strip() or last[1]
            repo, rel = resolve_repo(last[0], repos)
            yield Citation(file, line_no, raw, repo, rel, l1, l2, sym, context)


def resolve_repo(path: str, repos: list[Repo]) -> tuple[Repo | None, str]:
    first = path.split("/", 1)
    for r in repos:
        if len(first) == 2 and first[0] == r.name:
            # a package folder often bears the repo's name (lnbits/lnbits/db.py): keep the full path
            # when only it exists at the audited commit
            src = FileSource.get(r)
            if not src.exists(first[1]) and src.exists(path):
                return r, path
            return r, first[1]
    if len(repos) == 1:
        return repos[0], path
    for r in repos:
        if FileSource.get(r).exists(path):
            return r, path
    return None, path


def suffix_matches(repo: Repo, rel: str) -> list[str]:
    """Repo files whose path ends with `rel` (for citations given as a bare file name)."""
    src = FileSource.get(repo)
    files = src._list()
    tail = "/" + rel.lstrip("/")
    return sorted(f for f in files if f.endswith(tail) or f == rel)


class FileSource:
    """Reads files of a repo at the audited commit (or the working tree), with caching."""

    _cache: dict = {}

    def __init__(self, repo: Repo):
        self.repo = repo
        self.files = None
        self.contents: dict = {}
        self.error = ""

    @classmethod
    def get(cls, repo: Repo) -> "FileSource":
        key = (str(repo.path), repo.sha, repo.target)
        if key not in cls._cache:
            cls._cache[key] = FileSource(repo)
        return cls._cache[key]

    def _list(self) -> set:
        if self.files is None:
            if self.repo.target == "worktree":
                code, out = git(self.repo.path, "ls-files", "-z")
            else:
                code, out = git(self.repo.path, "ls-tree", "-r", "-z", "--name-only", self.repo.sha)
            self.files = {p for p in out.split("\0") if p} if code == 0 else set()
            if code != 0:
                self.error = out.strip()[:200] or "git failed"
        return self.files

    def available(self) -> bool:
        self._list()
        return not self.error

    def exists(self, rel: str) -> bool:
        if self.repo.target == "worktree":
            return (self.repo.path / rel).is_file()
        return rel in self._list()


    def lines(self, rel: str) -> list[str] | None:
        if rel in self.contents:
            return self.contents[rel]
        result = None
        if self.repo.target == "worktree":
            p = self.repo.path / rel
            if p.is_file():
                result = p.read_text(encoding="utf-8", errors="replace").splitlines()
        elif self.exists(rel):
            code, out = git(self.repo.path, "show", f"{self.repo.sha}:{rel}")
            if code == 0:
                result = out.splitlines()
        self.contents[rel] = result
        return result


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def find_extract(lines: list[str], tag_line: int) -> list[str] | None:
    """Fenced block (not mermaid/gherkin) starting within 2 lines after a citation line."""
    i = tag_line  # 0-based index of the line after the tag
    skipped = 0
    while i < len(lines) and skipped <= 2:
        if FENCE_RE.match(lines[i]):
            lang = lines[i].strip().strip("`~").strip().lower()
            if lang in ("mermaid", "gherkin"):
                return None
            block = []
            j = i + 1
            while j < len(lines) and not FENCE_RE.match(lines[j]):
                block.append(lines[j])
                j += 1
            return block
        if lines[i].strip():
            skipped += 1
        i += 1
    return None


# ---------------------------------------------------------------- questions & contract


@dataclass
class Question:
    qid: str
    text: str
    owner: str
    answer_from: str
    money_path: bool
    blocks: bool
    status: str
    file: Path
    line: int


def field_value(text: str, name: str) -> str:
    m = re.search(rf"{name}\s*:\s*([^·|\n]+)", text, re.IGNORECASE)
    return m.group(1).strip().strip("`*_ ") if m else ""


def parse_questions(file: Path) -> list[Question]:
    out, seen = [], set()
    for i, line in enumerate(read_text(file).splitlines()):
        m = re.match(r"^\s*(?:[-*]|\d+\.)\s+\**(Q\d{2}\.\d+)\**", line)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        status = field_value(line, "Status").lower() or "open"
        out.append(Question(
            qid=m.group(1),
            text=line.strip(),
            owner=field_value(line, "Owner"),
            answer_from=field_value(line, "Answer from").lower(),
            money_path=field_value(line, "Money path").lower().startswith("yes"),
            blocks=field_value(line, "Blocks").lower().startswith("yes"),
            status="answered" if status.startswith("answered") else "open",
            file=file,
            line=i + 1,
        ))
    return out


def contract_fields(text: str) -> dict:
    secs = sections(text)
    ec = find_section(secs, "Exit contract")
    if not ec:
        return {}
    fields, current = {}, None
    for line in ec.lines:
        m = re.match(r"^\s*-\s+\*\*(.+?)\*\*\s*:?\s*(.*)$", line)
        if m:
            current = m.group(1).strip().rstrip(":").lower()
            fields[current] = [m.group(2)]
        elif current and line.strip():
            fields[current].append(line)
    return {k: "\n".join(v) for k, v in fields.items()}


def declared_status(text: str) -> str | None:
    fields = contract_fields(text)
    raw = fields.get("status", "")
    m = re.search(r"DOMAIN STATUS:\s*(COVERED\s*\(code only\)|COVERED|PARTIAL|BLOCKED)(?![A-Za-z])", raw, re.I)
    if not m:
        m = re.search(r"\b(COVERED \(code only\)|COVERED|PARTIAL|BLOCKED)\b", raw, re.I)
    if not m:
        return None
    value = re.sub(r"\s+", " ", m.group(1)).strip().upper().replace("(CODE ONLY)", "(code only)")
    if "|" in raw.split("]")[0]:
        return None  # template alternatives left in place
    return value


def mermaid_blocks(text: str):
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if re.match(r"^\s*```\s*mermaid\s*$", lines[i]):
            j = i + 1
            while j < len(lines) and not FENCE_RE.match(lines[j]):
                j += 1
            yield i + 1, lines[i + 1:j]
            i = j + 1
        else:
            i += 1
