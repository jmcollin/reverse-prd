"""Convert a failure-only verifier table (v1) to the v2 format: one row per sheet entry with a verdict.

Entries absent from the v1 table were judged pass by the verifier (its counts line says how many
failed); nothing is re-judged. Usage: python convert_verify_v2.py <dossier> [...]
"""
import re
import sys
from pathlib import Path

NOTE = ("Converted on 2026-11-22 from the verifier's failure-only table (format v1): the entries that table did "
        "not list were judged pass by the verifier, as its counts line says; no entry was re-judged.")
HEAD = ("| # in sheet | Verdict (pass / fail) | Claim (short) | Problem | Suggested fix | Outcome |\n"
        "|---|---|---|---|---|---|")


def convert(verify: Path, sheet: Path) -> str:
    n = len(re.findall(r"^## (\d+)\. ", sheet.read_text(encoding="utf-8"), re.M))
    text = verify.read_text(encoding="utf-8")
    if "| Verdict" in text:
        return "already v2"
    lines = text.splitlines()
    head_i = next(i for i, l in enumerate(lines) if l.startswith("| #"))
    cols = [c.strip().lower() for c in lines[head_i].strip().strip("|").split("|")]
    pick = lambda name: next(i for i, c in enumerate(cols) if c.startswith(name))
    ci, pi, fi, oi = pick("claim"), pick("problem"), pick("suggested fix"), pick("outcome")
    fails, end = {}, head_i + 2
    for j in range(head_i + 2, len(lines)):
        l = lines[j]
        if not l.startswith("|"):
            end = j
            break
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        nums = [int(x) for x in re.findall(r"\d+", cells[0])]
        fails[nums[0]] = (", ".join(map(str, nums)), cells[ci], cells[pi], cells[fi], cells[oi])
        for extra in nums[1:]:
            fails[extra] = None  # covered by the grouped row
    else:
        end = len(lines)
    rows = []
    for i in range(1, n + 1):
        if i in fails:
            if fails[i] is not None:
                ids, claim, prob, fix, out = fails[i]
                rows.append(f"| {ids} | fail | {claim} | {prob} | {fix} | {out} |")
        else:
            rows.append(f"| {i} | pass | | | | |")
    new = lines[:head_i] + [NOTE, "", HEAD] + rows + lines[end:]
    verify.write_text("\n".join(new).rstrip("\n") + "\n", encoding="utf-8")
    return f"{n} entries, {sum(1 for r in rows if '| fail |' in r)} fail rows"


for d in sys.argv[1:]:
    c = Path(d) / ".checks"
    for v in sorted(c.glob("*.verify.md")):
        print(v, convert(v, c / v.name.replace(".verify.md", ".citations.md")))
