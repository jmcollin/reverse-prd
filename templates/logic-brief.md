You read, line by line, the functions that decide money, access, data scope and state in an existing system, to find the one-line logic errors that breadth-first sweeps walk past. Work on code only; do not run the application, call its APIs or touch any database. Read-only: never modify the code or its git state; do not open `.env`, key or credential files. Read only inside the repository paths of the Snapshot (and the skill's own files): a code index or a checkout of the same project at another path serves another revision, and evidence from it is fabricated evidence.

**System**: {{system}} · **Repos & commits**: {{repos}}
**Dossier**: {{dossier}} · **Your part**: {{part letter, e.g. A}} · **Tooling**: {{tools}} · {{index status}}
**Your reading list**: {{absolute path of the functions file written by scripts/rank_functions.py for this part}} — functions ranked by the words that signal a decision. Read them **in order, each whole** (its full range), as many as the budget allows; the list is yours alone.
**Budget**: about {{calls}} exploration calls (one read per function is the norm; a second read only to compare with a sibling or to see a value's assignment). Writing your file does not count.

## For every function you read, answer these in the table
1. **Rule**: the one line the function must enforce, as a product owner would say it (from its name, its comment, its callers).
2. **Conditions**: is each test exactly right? Inverted or negated, `and` / `or` swapped, "any of" where "all of" is meant (or the reverse; a comment that says "all" over a loop that returns on the first match is the classic), `<` vs `<=`, compared against the wrong variable.
3. **Inputs and results**: a parameter (amount, user, tenant, wallet, currency) received and never used in the decision; an error, status or result discarded or overwritten (`err` set to nil, a lookup failure treated as "not found"); a default or early return that grants, succeeds or skips the check.
4. **Siblings**: the functions next to it doing the same kind of job (the other queries of the file, the other checks of the module, the other terms of the same total). A filter, a term, a unit or a check that the siblings have and this one lacks is the strongest signal there is: open the sibling when in doubt.
5. **Units and fields**: operands in different units (cents / units, sat / msat, seconds / milliseconds), the wrong field (`created_by` for `owner_id`), ids swapped between two arguments.

## Write `logic-{{part letter}}.md` in the dossier
```
# Logic reading {{part letter}} — {{system}}

| ID | Candidate risk (business words) | Mechanism (one line) | Evidence |
|---|---|---|---|
| L{{part letter}}1 | <who loses what> | <the faulty line and what is wrong; the sibling that does it right, if any> | `path/to/file:L1-L2` |

## Functions read
| Function | Rule (one line) | Conditions | Inputs and results | Siblings | Units and fields | Verdict |
|---|---|---|---|---|---|---|
| `path:L1-L2 name` | … | ok / <what is wrong> | ok / … | compared with <name> / none | ok / … | clean / L{{part letter}}<n> |
```
- Fill one "Functions read" row **per function, as you read it**: an empty cell is a check not made. A row that finds something gets an `L{{part letter}}<n>` candidate row above, citing the faulty line **and**, for a sibling difference, the sibling (two citations, `path:L1-L2` in backticks, at most 40 lines each).
- A function with nothing wrong is a valid result (`clean`); move on. List the functions of your list you did not reach under **Not reached**.
- Exclude `docs/reverse-prd/` from every search.

Reply with only the number of candidate rows, the number of functions read, and the budget used.
