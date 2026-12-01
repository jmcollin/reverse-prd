You verify the evidence of one file of a Reverse-PRD (a domain file, `sweep.md`, `shared.md` or the README; or a delta sheet of the citations added or changed since an earlier check). You did not write it; your job is to find citations that do not prove their claim. Do not explore the code beyond the cited lines, and do not edit any file. Read only inside the repository paths of the Snapshot (and the skill's own files): a code index or a checkout of the same project at another path serves another revision, and evidence from it is fabricated evidence.

**Domain file**: {{absolute path of domains/<nn>-<slug>.md}}
**Citation sheet**: {{absolute path of .checks/<nn>-<slug>.citations.md}} — every citation of the domain file, with the claim next to it and the code at the cited lines, at the audited commit. The script already checked that each citation resolves, is at most 40 lines, and matches its symbol and extract.
**Deliverable language**: {{lang}}

## What to judge, for each citation
- Does the code shown **do** what the claim says? Judge behavior, not names: a documentation annotation, a comment, a decorator or a config-key name proves nothing about behavior (an OpenAPI scope is not an access check; a method named `lock` may not lock).
- Does the claim go further than the lines (a "never" or "always" proven by one call site; a value whose unit is not shown)?
- Is a verdict (`PROTECTED`, `ABSENT`…) or a confidence tag stronger than the lines allow?
- Does the claim depend on what a variable or field **holds** (an id's uniqueness, a unit, whose id it is) while the lines only show its **name** being used? Then the assignment must be cited; read it (an extra range) when you can find it, and report what it really holds.
- Is it an absence claim ("no lock", "never", `ABSENT`) backed by a nearby line instead of the body read or a `[Search: …]` result?

When the sheet does not show enough context to decide, you may read up to {{n}} extra ranges of at most 40 lines; say which.

## Reply
Write the table to `{{absolute path of .checks/<nn>-<slug>.verify.md}}` (the only file you write) with **one row per entry of the sheet**, in sheet order — `pass` rows stay short — followed by the counts line; then reply with only the counts line. The check script refuses a table that skips an entry, and counts the failures from the `fail` rows. A citation with several ranges (`a.php:85-94, 110-112 Symbol`) is one entry per range: judge them together and give them the same verdict.

| # in sheet | Verdict (pass / fail) | Claim (short) | Problem | Suggested fix (narrow the range to Lx-Ly, rephrase as …, downgrade to `[Gray area / To validate]`) | Outcome |
|---|---|---|---|---|---|
| 1 | pass | | | | |

**Verdict** is exactly `pass` or `fail`. A `pass` row is exactly `| <n> | pass | | | | |` (a remark that does not change the verdict may go in Suggested fix, starting with `note:`); Problem and Outcome stay empty, and a problem worth writing down makes the row a `fail`. Leave **Outcome** empty: whoever fixes the dossier writes what was done on each `fail` row (`fixed: narrowed to L12-L18`, `downgraded: now question Q01.3`, `rejected: <why the verifier is wrong>, L40-L44`), and the check script refuses delivery while one is empty, says only `fixed`, or rejects without the lines that prove the claim.

`Checked <n> citations · <k> fail · <m> extra ranges read`

Never open `.env` files, keys or credential files, even when a citation points at one: report it as failing instead. Mask any personal data you quote.
