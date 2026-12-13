# Lab log: S/4HANA Migration Planner

Status as of 2026-12-13. The sample data is synthetic and the tool does not connect to any SAP system.

## What I built

- **Data.** `data/custom_inventory.json` holds 12 synthetic Z/Y objects, with usage, execution count, complexity and table references. `data/simplification_rules.json` holds a small sample of simplification rules. Each rule has a disposition and an SAP note.
- **Tools.** Five pure functions in `src/tools.py`: load, match, classify, estimate, write plan. Classification requires a non-empty reason and rejects rule IDs that are not in the rules file. Estimation gives hours and a wave.
- **Audit log.** `src/audit.py` appends one JSON line per step to `audit.jsonl`. Secret-looking keys are redacted, long strings are truncated, and lists are reduced to counts. The UI shows the last 20 entries.
- **Approval gate.** `src/approval.py` keeps a file-backed store (`approvals.json`) with PENDING, APPROVED and REJECTED states. Every retire needs its own decision. The plan is approved as a whole and bound to a hash of its items, so any change invalidates the approval. Writing the plan is refused until both are approved.
- **Agent loop.** `src/agent.py` runs load, match, classify, estimate and gate for each object, one audit entry per step. An error on one object is recorded and the run continues. `python -m src.agent` prints label counts and pending approvals.
- **Streamlit UI.** `app.py` has an approver name box, a run button with results, approve and reject controls for retires, plan request and approval, a write button with a download, the audit table, and a reset button.
- **MCP server `s12-planner`.** `src/mcp_tools/server.py` exposes six tools over FastMCP: `load_inventory`, `match_simplification`, `classify_object`, `estimate_effort`, `get_approval_status` and `write_plan`. Approve and reject are deliberately not exposed. Every call is audited as `mcp.<name>`. `.mcp.json` registers the server for Claude Code.

## Bugs found and fixed

1. **A rejected retire blocked the plan.** A retire rejected by the architect stopped `write_plan` from running. The fix (commit `7fd827e`) writes rejected retires as `keep` in a "Retire rejected - keep for review" section, with the approver and reason. Only approved retires stay in the retire wave. A plan still cannot be requested while any retire is PENDING.
2. **UI error message disappearing.** An error shown in the UI cleared on the next rerun. I have not found the commit that fixed this, so treat it as fixed only after checking `app.py` and `tests/test_app.py`.
3. **GitHub 403 from the wrong account.** A push was rejected with 403 because the wrong GitHub account was signed in. This is a credential problem, not a code change, so no commit is involved. Resolved by signing in with the account that owns the repository (reported by the author; not re-verified here).
4. **Streamlit first-run prompt.** On first run, Streamlit asks for an email address before it starts. The README run command now includes `--server.headless true` to skip the prompt.

## Tests

`python -m pytest` ran 97 tests, all passing:

| File | Tests |
|---|---|
| `tests/test_tools.py` | 37 |
| `tests/test_approval.py` | 20 |
| `tests/test_app.py` | 12 |
| `tests/test_audit.py` | 10 |
| `tests/test_mcp_server.py` | 10 |
| `tests/test_agent.py` | 8 |

## What's next

- **30-object eval.** `evals/eval_cases.json` already holds 30 cases. The runner script that scores the planner against them is not written yet. It should check each case's expected label, rule IDs and wave, and report the agreement rate.
- Add the eval to the test run, or keep it as a separate command, so label changes show up in review.
- Check the classification rules against the eval cases before adding real rules. The sample rules file has only a few rules, so most objects fall to `keep`.
