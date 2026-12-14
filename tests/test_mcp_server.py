"""Tests for the s12-planner MCP server wiring.

All writes go to a temporary directory; the real approvals.json and
audit.jsonl are never touched.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from src import approval
from src.approval import plan_hash
from src.mcp_tools import server as mcp_server

EXPECTED_TOOLS = {
    "load_inventory",
    "match_simplification",
    "classify_object",
    "estimate_effort",
    "get_approval_status",
    "request_retire_approval",
    "write_plan",
}


@pytest.fixture
def paths(tmp_path, monkeypatch):
    approvals = tmp_path / "approvals.json"
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setattr(mcp_server, "APPROVALS_PATH", approvals)
    monkeypatch.setattr(mcp_server, "AUDIT_PATH", audit)
    monkeypatch.setattr(mcp_server, "ALLOWED_ROOTS", [mcp_server.ROOT, tmp_path])
    return approvals, audit, tmp_path


def _items():
    return [
        {
            "name": "ZKEEP_REPORT",
            "label": "keep",
            "wave": "Wave 1 Quick Keep",
            "effort_hours": 3.0,
            "reason": "actively used",
        }
    ]


def _audit_tools(audit: Path) -> list[str]:
    return [json.loads(line)["tool"] for line in audit.read_text().splitlines()]


def test_exposes_exactly_the_six_tools_and_no_approval_tools():
    names = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert names == EXPECTED_TOOLS
    assert "approve" not in names
    assert "reject" not in names


def test_server_name():
    assert mcp_server.mcp.name == "s12-planner"


def test_write_plan_without_approval_creates_pending_and_does_not_write(paths):
    approvals, audit, tmp = paths
    out = str(tmp / "plan.md")

    result = mcp_server.write_plan(_items(), out)

    assert result["written"] is False
    assert result["approval_id"]
    assert not Path(out).exists()
    record = approval.get(result["approval_id"], approvals)
    assert record["status"] == "PENDING"


def test_write_plan_with_pending_approval_is_refused(paths):
    approvals, audit, tmp = paths
    out = str(tmp / "plan.md")
    items = _items()
    record = approval.request(
        "write_plan", out, plan_digest=plan_hash(items, out), path=approvals,
        audit_path=audit,
    )

    result = mcp_server.write_plan(items, out, approval_id=record["id"])

    assert result["written"] is False
    assert not Path(out).exists()


def test_write_plan_with_approved_approval_writes_the_plan(paths):
    approvals, audit, tmp = paths
    out = str(tmp / "plan.md")
    items = _items()
    record = approval.request(
        "write_plan", out, plan_digest=plan_hash(items, out), path=approvals,
        audit_path=audit,
    )
    approval.approve(record["id"], "architect", path=approvals, audit_path=audit)

    result = mcp_server.write_plan(items, out, approval_id=record["id"])

    assert result["written"] is True
    assert Path(out).exists()


def test_write_plan_refuses_approval_for_a_changed_plan(paths):
    approvals, audit, tmp = paths
    out = str(tmp / "plan.md")
    record = approval.request(
        "write_plan", out, plan_digest=plan_hash(_items(), out), path=approvals,
        audit_path=audit,
    )
    approval.approve(record["id"], "architect", path=approvals, audit_path=audit)
    changed = _items()
    changed[0]["reason"] = "edited after approval"

    result = mcp_server.write_plan(changed, out, approval_id=record["id"])

    assert result["written"] is False
    assert not Path(out).exists()


def test_get_approval_status_is_read_only(paths):
    approvals, audit, tmp = paths
    record = approval.request(
        "retire", "ZOLD_REPORT", path=approvals, audit_path=audit
    )

    status = mcp_server.get_approval_status(record["id"])

    assert status["found"] is True
    assert status["status"] == "PENDING"
    assert approval.get(record["id"], approvals)["status"] == "PENDING"


def test_get_approval_status_unknown_id(paths):
    assert mcp_server.get_approval_status("nope")["found"] is False


def test_every_tool_call_is_audited_with_mcp_prefix(paths):
    _, audit, tmp = paths
    mcp_server.estimate_effort("keep", 2.0)
    mcp_server.get_approval_status("nope")
    with pytest.raises(ValueError):
        mcp_server.estimate_effort("bogus", 1.0)

    tools_logged = _audit_tools(audit)
    assert tools_logged == [
        "mcp.estimate_effort",
        "mcp.get_approval_status",
        "mcp.estimate_effort",
    ]
    assert all(tool.startswith("mcp.") for tool in tools_logged)


def test_failed_call_is_audited_with_error(paths):
    _, audit, _ = paths
    with pytest.raises(ValueError):
        mcp_server.estimate_effort("bogus", 1.0)

    record = json.loads(audit.read_text().splitlines()[-1])
    assert record["tool"] == "mcp.estimate_effort"
    assert "error" in record["output_summary"]
