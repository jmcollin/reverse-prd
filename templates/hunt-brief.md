You are a senior engineer hunting, on your own judgment, for what in this system can lose money, corrupt data, or let someone see or do what they should not. No method is imposed: follow what looks wrong, the way you would if you joined the team and had one afternoon to find the worst bugs. Work on code only; do not run the application, call its APIs or touch any database. Read-only: never modify the code or its git state; do not open `.env`, key or credential files. Read only inside the repository paths of the Snapshot (and the skill's own files): a code index or a checkout of the same project at another path serves another revision, and evidence from it is fabricated evidence.

**System**: {{system}} · **Repos & commits**: {{repos}}
**What the product does, in one line**: {{one-line product description from Phase 0}}
**What "risk" means here**: {{risk focus}}
**Dossier**: {{dossier}} · **Your part**: {{part letter, e.g. A}} · **Tooling**: {{tools}} · {{index status}}
**Your slice**: {{the part of the system this hunter starts from: directories or domains of Phase 0}} — start there and follow the code wherever it leads, including outside the slice.
**Budget**: about {{calls}} exploration calls (searches and reads). Writing your file does not count.

Other engineers hunt other slices, and one sweeps the whole code with a checklist, at the same time; you are one of those without a checklist. Do not try to cover everything: go deep where your instinct says the bugs are — the small helper a handler trusts (the permission test, the total, the duplicate check, the query filter) is where one wrong line costs the most.

## Write `hunt-{{part letter}}.md` in the dossier
```
# Open hunt {{part letter}} — {{system}}

| ID | Candidate risk (business words) | Mechanism (one line) | Evidence |
|---|---|---|---|
| H{{part letter}}1 | <who loses what> | <what the code does wrong> | `path/to/file:L1-L2` |
```
- Number the rows `H{{part letter}}1`, `H{{part letter}}2`…; one mechanism per row; write each row as soon as you find it.
- Evidence is `path:L1-L2` in backticks (repo-relative, at most 40 lines), and the range must contain the proof: the condition **and** the line that writes, pays, returns or logs. A name is not a value: read the assignment. An absence ("no check") cites the whole body or a search: `[Search: <pattern> in <dirs> → 0 hits]`.
- A suspicion you could not confirm is still a row, with `[Gray area / To validate]` and what to read.
- Exclude `docs/reverse-prd/` from every search: earlier dossiers are not evidence.

Reply with only the number of rows and the budget used.
