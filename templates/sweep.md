# Risk sweep — {{system}}

_Snapshot: {{repo @ commit SHA, one per repo}} · Budget: {{n}} exploration calls · {{date}}_

One breadth-first pass over the whole system, before any domain. Every candidate below is a lead: in `full` mode the domain that owns it confirms, refutes or merges it; in `triage` mode the verifier and the README take it as is, tagged by its confidence.

| ID | Candidate risk (business words) | Mechanism (one line) | Evidence | Confidence | Severity guess | Owning domain |
|---|---|---|---|---|---|---|
| K1 | | | `[Code: <file>:<L1>-<L2>]` | `[Inferred from code (untested)]` | high / medium / low | {{nn}} |

**Main flow** (first sweep; the README copies it):
```mermaid
sequenceDiagram
  participant Client
  Client->>Api: what is asked
```
Sources:
- request to decision: `<file>:<L1>-<L2>`
- decision to write: `<file>:<L1>-<L2>`

```mermaid
stateDiagram-v2
  [*] --> Created : what creates it
```
Sources:
- creation: `<file>:<L1>-<L2>`

**Refuted hunt candidates** (second sweep; one line each, refuted only when its cited line does not do what it says):
- HA1 — why, with the lines that refute it: `<file>:<L1>-<L2>`

**Open questions** (triage: the dossier's questions live here, `Q00.<k>`):
- Q00.1 — <question> · Owner: <role> · Answer from: code | deployment | business | observation · Money path: yes|no · Blocks: yes|no · Status: open

**Swept but not read** (areas the budget did not reach, highest risk first):

**Budget used**: {{n}}/{{cap}} exploration calls.
