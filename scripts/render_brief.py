#!/usr/bin/env python3
"""Fill a brief template and refuse to output one with a placeholder left.

Usage:
  python render_brief.py <template.md> --out <brief.md>
         [--set "<placeholder prefix>=<value>" ...] [--set-file "<prefix>=<file>" ...]
         [--if <condition> ...]

A placeholder `{{…}}` is replaced by the first --set whose prefix starts its text, e.g.
`--set "nn=03"` fills `{{nn}}` and `--set "absolute path @ commit=C:/repo @ 1a2b"` fills
`{{absolute path @ commit SHA, one per repo, …}}`. Lines starting with `{{if <condition>}}`
are kept (marker removed) when --if <condition> is given, deleted otherwise.
Substitution is one pass over the template: text inserted from a value is never scanned again,
so a value may contain braces (Blade, Mustache) and cannot loop. A value may use another
value's placeholder (e.g. `{{nn}}` in a path); those are expanded once, before the pass.
Exit code 1 when a placeholder of the template is left, listing them; exit code 2 when the
template or a --set-file cannot be read, or a --set / --set-file has no `=`.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def render(text: str, values: list, conditions: set, left: list | None = None) -> str:
    out = []
    for line in text.splitlines():
        m = re.match(r"^(\s*-?\s*)\{\{if ([^}]+)\}\}\s?(.*)$", line)
        if m:
            if m.group(2).strip() in conditions:
                out.append(m.group(1) + m.group(3))
            continue
        out.append(line)
    text = "\n".join(out) + ("\n" if text.endswith("\n") else "")

    def lookup(inner: str, among: list):
        for prefix, value in among:
            if inner == prefix or inner.startswith(prefix):
                return value
        return None

    def _or_keep(found, original):
        return original if found is None else found

    # values may refer to other values once (e.g. "{{dossier}}/domains"), never recursively
    values = [(k, re.sub(r"\{\{([^{}]+)\}\}", lambda m, k=k: _or_keep(lookup(m.group(1), [x for x in values if x[0] != k]), m.group(0)), v))
              for k, v in values]
    missing = left if left is not None else []

    def fill(match: re.Match) -> str:
        value = lookup(match.group(1), values)
        if value is None:
            missing.append(match.group(0))
            return match.group(0)
        return value

    return re.sub(r"\{\{([^{}]+)\}\}", fill, text)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template")
    ap.add_argument("--out", required=True)
    ap.add_argument("--set", action="append", default=[], dest="sets")
    ap.add_argument("--set-file", action="append", default=[], dest="set_files")
    ap.add_argument("--if", action="append", default=[], dest="conditions")
    args = ap.parse_args()

    values = []
    for flag, items in (("--set", args.sets), ("--set-file", args.set_files)):
        for item in items:
            k, sep, v = item.partition("=")
            if not sep or not k:
                ap.error(f'{flag} expects "<prefix>=<value>", got {item!r}')
            values.append((k, v, flag == "--set-file"))
    try:
        values = [(k, Path(v).read_text(encoding="utf-8").strip() if is_file else v) for k, v, is_file in values]
        template = Path(args.template).read_text(encoding="utf-8")
    except OSError as exc:
        ap.error(f"cannot read {exc.filename}: {exc.strerror}")
    values.sort(key=lambda kv: -len(kv[0]))  # the most specific prefix wins
    missing: list = []
    text = render(template, values, set(args.conditions), missing)
    left = sorted(set(missing))
    if left:
        print("placeholders left:", *left, sep="\n  ", file=sys.stderr)
        return 1
    try:
        Path(args.out).write_text(text, encoding="utf-8")
    except OSError as exc:
        ap.error(f"cannot write {exc.filename}: {exc.strerror}")
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
