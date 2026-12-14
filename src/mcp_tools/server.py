"""MCP server for the S/4HANA Migration Planner (server name "s12-planner").

Thin wiring only: every tool calls the existing pure logic in src.tools and
src.approval. Business rules stay there.

Guarantees:
  - approve and reject are NOT exposed. Only a human approves, in the UI.
  - write_plan writes only when approval_id names an APPROVED request for
    this exact plan (the gate in src.tools enforces this). Without an id it
    creates a PENDING request and reports its id instead of writing.
  - every MCP tool call is appended to audit.jsonl with tool "mcp.<name>".

Run from the repository root:

    python -m src.mcp_tools.server
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Callable, TypeVar

from mcp.server.fastmcp import FastMCP

from src import approval, tools
from src.agent import DEFAULT_INVENTORY, DEFAULT_RULES
from src.approval import APPROVED, DEFAULT_APPROVALS_PATH, PENDING, REJECTED, ApprovalError
from src.audit import DEFAULT_AUDIT_PATH, log_event

# Module-level paths so tests can redirect writes to a temporary directory.
APPROVALS_PATH: Path = DEFAULT_APPROVALS_PATH
AUDIT_PATH: Path = DEFAULT_AUDIT_PATH
# Claude may only read or write files inside these folders (least privilege).
ROOT: Path = Path(__file__).resolve().parent.parent.parent
ALLOWED_ROOTS: list[Path] = [ROOT]


def _check_inside_project(path: str, field: str) -> None:
    """Refuse any path outside ALLOWED_ROOTS, including absolute paths."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in ALLOWED_ROOTS):
        raise ValueError(f"{field} must be inside the project folder: {path}")

_STATE_BY_STATUS = {PENDING: "pending", APPROVED: "approved", REJECTED: "rejected"}

mcp = FastMCP("s12-planner")

F = TypeVar("F", bound=Callable[..., Any])


def _approval_state(approval_id: Any) -> str:
    """Current approval state of an id, for the audit record."""
    if not approval_id:
        return "not_required"
    try:
        record = approval.get(str(approval_id), APPROVALS_PATH)
    except KeyError:
        return "not_required"
    return _STATE_BY_STATUS[record["status"]]


def _audited(tool_name: str) -> Callable[[F], F]:
    """Write one audit record per call, on success and on failure."""

    def decorator(fn: F) -> F:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            inputs = dict(kwargs)
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                log_event(
                    step="mcp", tool=f"mcp.{tool_name}",
                    input_summary=inputs, output_summary={"error": str(exc)},
                    decision=None,
                    approval_state=_approval_state(inputs.get("approval_id")),
                    path=AUDIT_PATH,
                )
                raise
            log_event(
                step="mcp", tool=f"mcp.{tool_name}",
                input_summary=inputs, output_summary=result,
                decision=None,
                approval_state=_approval_state(inputs.get("approval_id")),
                path=AUDIT_PATH,
            )
            return result

        return wrapper  # type: ignore[return-value]

    return decorator


@mcp.tool(name="load_inventory")
@_audited("load_inventory")
def load_inventory(inventory_path: str = str(DEFAULT_INVENTORY)) -> list[dict[str, Any]]:
    """Load and validate a custom ABAP object inventory (JSON array)."""
    _check_inside_project(inventory_path, "inventory_path")
    return tools.load_inventory(inventory_path)


@mcp.tool(name="match_simplification")
@_audited("match_simplification")
def match_simplification(
    object_record: dict[str, Any], rules_path: str = str(DEFAULT_RULES)
) -> list[dict[str, str]]:
    """Return the S/4HANA simplification rules that match one object."""
    _check_inside_project(rules_path, "rules_path")
    return tools.match_simplification(object_record, rules_path)


@mcp.tool(name="classify_object")
@_audited("classify_object")
def classify_object(
    object_record: dict[str, Any],
    simplification_matches: list[dict[str, str]],
    rules_path: str = str(DEFAULT_RULES),
    reason: str | None = None,
) -> dict[str, Any]:
    """Label an object retire, adapt or keep, with a non-empty reason."""
    _check_inside_project(rules_path, "rules_path")
    return tools.classify_object(
        object_record, simplification_matches, rules_path, reason
    )


@mcp.tool(name="estimate_effort")
@_audited("estimate_effort")
def estimate_effort(classification: str, complexity_score: float) -> dict[str, Any]:
    """Estimate effort in hours and assign a migration wave."""
    return tools.estimate_effort(classification, complexity_score)


@mcp.tool(name="get_approval_status")
@_audited("get_approval_status")
def get_approval_status(approval_id: str) -> dict[str, Any]:
    """Read the status of an approval request. Read-only."""
    try:
        record = approval.get(approval_id, APPROVALS_PATH)
    except KeyError:
        return {"found": False, "approval_id": approval_id}
    return {
        "found": True,
        "id": record["id"],
        "kind": record["kind"],
        "subject": record["subject"],
        "status": record["status"],
        "approver": record["approver"],
        "reason": record["reason"],
    }
@mcp.tool(name="request_retire_approval")
@_audited("request_retire_approval")
def request_retire_approval(object_name: str) -> dict[str, Any]:
    """Ask a human to approve retiring one object. Creates a PENDING request.

    Call this for every object labelled retire, then put the returned
    approval_id on that item before calling write_plan. This tool cannot
    approve anything; a human approves or rejects in the UI.
    """
    record = approval.request(
        "retire", object_name, path=APPROVALS_PATH, audit_path=AUDIT_PATH
    )
    return {"approval_id": record["id"], "status": record["status"]}








@mcp.tool(name="write_plan")
@_audited("write_plan")
def write_plan(
    classified_items: list[dict[str, Any]],
    output_path: str,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Write the Markdown migration plan. Needs an APPROVED approval_id.

    With no approval_id, a PENDING write_plan request is created and its id
    is returned; a human must approve it in the UI before calling again.
    """
    _check_inside_project(output_path, "output_path")
    try:
        summary = tools.write_plan(
            classified_items,
            output_path,
            approval_id=approval_id,
            approvals_path=APPROVALS_PATH,
            audit_path=AUDIT_PATH,
        )
    except ApprovalError as exc:
        return {"written": False, "approval_id": exc.approval_id, "message": str(exc)}
    return {"written": True, **summary}


if __name__ == "__main__":
    mcp.run()
