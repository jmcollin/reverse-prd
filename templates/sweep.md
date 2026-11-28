# Risk register — {{system}}

_Snapshot: {{repo @ commit SHA, one per repo}} · Budget: {{n}} exploration calls · {{date}}_

The ten readers' risks, merged: one row per mechanism and place, each naming the reader candidates it takes up. Every row is a lead: in `full` mode the domain that owns it confirms, refutes or merges it; in `triage` mode the verifier and the README take it as is, tagged by its confidence.

| ID | Candidate risk (business words) | Mechanism (one line) | Evidence | Confidence | Severity guess | Owning domain |
|---|---|---|---|---|---|---|
| K1 | | | `[Code: <file>:<L1>-<L2>]` | `[Inferred from code (untested)]` | high / medium / low | {{nn}} |

**Main flow** (from the readers' main flows; the README copies it):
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

**Refuted hunt candidates** (reader candidates refuted only when the cited line does not do what they say; one line each):
- HA1 — why, with the lines that refute it: `<file>:<L1>-<L2>`

**Open questions** (triage: the dossier's questions live here, `Q00.<k>`):
- Q00.1 — <question> · Owner: <role> · Answer from: code | deployment | business | observation · Money path: yes|no · Blocks: yes|no · Status: open

**Swept but not read** (entry points no reader cites, highest risk first):

**Budget used**: {{n}}/{{cap}} exploration calls.
