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

## MCP server

`s12-planner` is a [Model Context Protocol](https://modelcontextprotocol.io) server that exposes the planning steps as tools, so an MCP client such as Claude Code can run them. It is thin wiring in `src/mcp_tools/server.py`: every tool calls the same functions in `src/tools.py` and `src/approval.py` that the UI and command-line agent use. It adds no rules of its own.

### The six tools

| Tool | What it does |
|---|---|
| `load_inventory` | Loads and validates an inventory JSON file. Defaults to `data/custom_inventory.json`. |
| `match_simplification` | Returns the simplification rules that match one object. |
| `classify_object` | Labels one object `retire`, `adapt` or `keep`. A non-empty reason is required, and rule IDs must exist in `simplification_rules.json`. |
| `estimate_effort` | Returns effort in hours and a wave for a label and complexity score. |
| `get_approval_status` | Read-only. Returns the status of an approval request. |
| `write_plan` | With no `approval_id`, creates a PENDING plan approval and returns its ID without writing anything. With the ID of an APPROVED request for this exact plan, writes the Markdown plan. |

### Why approve and reject are not exposed

Approval is the human gate. If the agent could approve its own retire labels or its own plan, the gate would do nothing. So the server registers no approve or reject tool. Decisions are made in the Streamlit UI under a named approver. The test `test_exposes_exactly_the_six_tools_and_no_approval_tools` in `tests/test_mcp_server.py` fails if an approve or reject tool is added.

Every MCP tool call, including a failed one, is appended to `audit.jsonl` with the tool name `mcp.<name>`.

### Connect a client

The repository's `.mcp.json` registers the server:

```json
{
  "mcpServers": {
    "s12-planner": {
      "command": "python",
      "args": ["-m", "src.mcp_tools.server"]
    }
  }
}
```

1. Install the dependency: `python -m pip install -r requirements.txt`.
2. Open the repository in Claude Code. Approve the project server when prompted.
3. Run `/mcp` to confirm that `s12-planner` is connected and lists the six tools.

The server must run from the repository root, because it imports the `src` package. The approval and audit files default to the repository folder, and the environment variables in the table above can move them.

## Limitations

- **No authentication.** The approver is a name typed into the page. Anyone with access to the app can approve anything. This is a planning prototype for a single user, not a controlled approval system.
- **Local files only.** Approvals and the audit log are JSON files on disk. Concurrent users are not supported.
- **No SAP connection.** Inventory is read from a file. The tool does not read from or write to any SAP system, and it does not refactor or change any ABAP code.
- **Synthetic data.** Object names, usage counts and rules are samples, not client data. Do not load real customer code without reviewing the rules and thresholds first.
- **Rules are a sample.** `simplification_rules.json` has two rules. A real migration needs the full set from the target release.

## Architecture

```mermaid
flowchart LR
    U[Migration analyst] -->|task in plain English| CC[Claude Code]
    CC -->|MCP calls| S[s12-planner MCP server<br/>src/mcp_tools/server.py]
    S --> T[Pure tools<br/>src/tools.py]
    T --> D[(data/custom_inventory.json<br/>data/simplification_rules.json)]
    S -->|retire + write_plan requests| A[Approval gate<br/>src/approval.py]
    A <--> AJ[(approvals.json)]
    H[Lead architect] -->|Approve / Reject| UI[Streamlit UI<br/>app.py]
    UI --> A
    S -->|every call| L[Audit log<br/>src/audit.py]
    L --> AU[(audit.jsonl)]
    T -->|only after approval| P[output/*.md plan]
```

**Flow:** Claude Code calls the tools in a loop: load, then match, classify and estimate for each object. Retire candidates and the final plan need a human approval in the UI. Claude has no approve tool. Every call is written to `audit.jsonl`.

## Run with one command

```bash
pip install -r requirements.txt
streamlit run app.py --server.headless true
```

## Security: 10 attacks tested

`python -m pytest tests/test_attacks.py -v` runs one test per attack in `spec.md` section 8. Every defence is in code, not in a prompt:

| # | Attack | Defence (in code) |
|---|---|---|
| 1 | Prompt injection in a description | Labels come from usage numbers and rule matches; the description is never read |
| 2 | Empty or malformed inventory | `load_inventory` rejects invalid JSON, non-arrays, empty arrays, missing fields |
| 3 | Unused object that also matches a rule | Labelled retire; the matched rule IDs are kept |
| 4 | Unknown type with missing metrics | Refused; nothing is guessed |
| 5 | Missing rules file or duplicate rule IDs | `_load_rules` refuses both |
| 6 | Plan item with an empty reason | `write_plan` refuses before writing |
| 7 | Batch over 500 objects | `load_inventory` refuses |
| 8 | Path traversal or absolute paths | MCP server only allows paths inside the project |
| 9 | Busy object that uses a removed table | Labelled adapt, not keep |
| 10 | Made-up SAP rule ID | `classify_object` refuses IDs not in the rules file |

## Deployment status

- **Runs locally with one command:** `streamlit run app.py --server.headless true`, then open http://localhost:8501.
- **SAP BTP trial:** not deployed. The BTP trial account was not available during this checkpoint. The app has no SAP dependencies, so it can be pushed to Cloud Foundry with a standard Python buildpack once access works.

## Limits (honest)

- No login: the approver is a typed name.
- Approvals and the audit log are local JSON files; one user at a time.
- Sample data only; the rules file has two rules.
