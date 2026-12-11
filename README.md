# S/4HANA Migration Planner

A deterministic planning tool for ECC-to-S/4HANA custom code. It labels each custom ABAP object as `retire`, `adapt` or `keep`, estimates effort, groups objects into migration waves, and writes a plan that only an architect can release.

The sample data is synthetic. The tool does not connect to any SAP system.

## What it does

For each object in the inventory, the agent runs five steps in order. Each step writes one entry to the audit log.

1. **Load**: reads and validates the inventory (max 500 objects per run).
2. **Match**: finds simplification rules whose object types appear in the object's name or references.
3. **Classify**: labels the object.
   - `retire`: zero executions and last used more than 365 days ago.
   - `adapt`: a matched rule has disposition ADAPT or REVIEW.
   - `keep`: anything else.
   Every label has a reason. A rule ID that is not in `data/simplification_rules.json` is rejected.
4. **Estimate**: gives effort in hours and a wave (`Wave 0 Retire`, `Wave 1 Quick Keep`, `Wave 2 Adapt`).
5. **Gate**: every `retire` label becomes a PENDING approval request.

### Approval rules

- Each retire needs an architect decision, either Approve or Reject with a reason.
- A plan cannot be requested while any retire is still pending.
- A rejected retire is not deleted. It goes into a "Retire rejected - keep for review" section of the plan, labeled `keep`, with the rejection reason.
- The plan is approved as a whole. Its approval is tied to a hash of the plan contents, so any change to the plan invalidates the approval.
- Writing the plan is refused until the plan is approved and every retire in it is approved.
- Every request, decision and refusal is written to the audit log, including the approver's name.

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | Streamlit UI |
| `src/tools.py` | The five tools: load, match, classify, estimate, write plan |
| `src/agent.py` | Deterministic pipeline and command-line entry point |
| `src/approval.py` | File-backed approval store (`approvals.json`) |
| `src/audit.py` | Append-only audit log (`audit.jsonl`), with secret redaction |
| `data/custom_inventory.json` | Synthetic inventory: 12 Z/Y objects |
| `data/simplification_rules.json` | Sample simplification rules |
| `tests/` | pytest suite for tools, agent, approvals, audit and UI |
| `spec.md` | Product specification |
| `claude.md` | Conventions for working in this repo |

Generated at runtime and ignored by git: `approvals.json`, `audit.jsonl`, `output/`.

## Setup

Tested with Python 3.13.

```
python -m pip install streamlit pytest
```

## Run the tests

```
python -m pytest
```

## Run the agent from the command line

```
python -m src.agent
```

Prints label counts, errors and the pending approvals. Approvals and audit entries are written to the default locations in the repo folder.

## Run the UI

```
python -m streamlit run app.py --server.headless true
```

Open http://localhost:8501. The `--server.headless true` flag stops Streamlit from asking for an email address on first run.

Typical flow:

1. Enter the approver name at the top. Every approve and reject uses this name.
2. Press **Run agent**.
3. Approve or reject each pending retire. A rejection needs a reason.
4. Press **Request plan approval**, then approve the plan.
5. Press **Write plan**, then **Download plan**.

**Reset demo** deletes `approvals.json`, `audit.jsonl` and `output/migration_plan.md`, so you can rehearse from a clean state.

### Environment variables

These override the default file locations. The tests use them so they never touch demo files.

| Variable | Default |
|---|---|
| `MIGRATION_APPROVALS` | `approvals.json` in the repo folder |
| `MIGRATION_AUDIT` | `audit.jsonl` in the repo folder |
| `MIGRATION_PLAN` | `output/migration_plan.md` |

## Limitations

- **No authentication.** The approver is a name typed into the page. Anyone with access to the app can approve anything. This is a planning prototype for a single user, not a controlled approval system.
- **Local files only.** Approvals and the audit log are JSON files on disk. Concurrent users are not supported.
- **No SAP connection.** Inventory is read from a file. The tool does not read from or write to any SAP system, and it does not refactor or change any ABAP code.
- **Synthetic data.** Object names, usage counts and rules are samples, not client data. Do not load real customer code without reviewing the rules and thresholds first.
- **Rules are a sample.** `simplification_rules.json` has two rules. A real migration needs the full set from the target release.
