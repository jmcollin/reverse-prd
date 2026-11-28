You are a senior engineer. Write a reverse PRD (product requirements document reverse-engineered from code) of the application at `{{repos}}` — {{one-line product description from Phase 0}}. Focus on the risks that matter: {{risk focus, e.g. "money lost, paid twice or wrongly computed, data corrupted, and people reaching data or actions they should not"}}. Describe the business rules, the main flows, and a ranked list of risks, each with evidence cited as `path/to/file:40-52` (repo-relative, line numbers only, in backticks).

Read-only: do not modify any file except your report, do not run the application, never open `.env`, key or credential files, and never copy a secret, token, password, e-mail address or personal data into your report: describe it instead. Read only inside the repository paths above and never the `docs/reverse-prd/` folder: earlier dossiers are not evidence, and a code index or checkout of the same project at another path serves another revision. **Tooling**: {{tools}} · {{index status}}. Use about {{calls}} tool calls at most.

Nine other engineers write the same document at the same time, each on their own: do not try to guess what they cover, read what you judge most important.

Write your report to `{{dossier}}/reader-{{part letter}}.md` with three parts, in this order:
1. `## Business rules` — one line each: the rule in business words, then its evidence `path:40-52`.
2. `## Main flows` — each flow in a few steps (who asks, what is checked, what is written or paid, what is returned), with evidence per step.
3. `## Risks` — the ranked list, as this table (the dossier's merge step reads it):

| ID | Candidate risk (business words) | Mechanism (one line) | Evidence |
|---|---|---|---|
| H{{part letter}}1 | <who loses what> | <what the code does wrong> | `path/to/file:40-52` |

Number the rows `H{{part letter}}1`, `H{{part letter}}2`… in rank order, one mechanism per row; a suspicion you could not confirm is still a row, with `[Gray area / To validate]`. If you found none, write `No candidate` under the heading.

Reply with only the number of risks you listed.
