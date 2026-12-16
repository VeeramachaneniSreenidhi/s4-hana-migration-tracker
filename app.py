"""Streamlit UI for the S/4HANA Migration Planner (checkpoint 2).

Start with:  streamlit run app.py

Store locations can be overridden with environment variables, which the
tests use so they never touch the demo files:
    MIGRATION_APPROVALS, MIGRATION_AUDIT, MIGRATION_PLAN
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st

from src import approval
from src.agent import DEFAULT_INVENTORY, DEFAULT_RULES, ROOT, run_pipeline
from src.approval import ApprovalError
from src.audit import DEFAULT_AUDIT_PATH, read_recent, table_row
from src.tools import build_plan_items, write_plan

APPROVALS_PATH = Path(os.environ.get("MIGRATION_APPROVALS", approval.DEFAULT_APPROVALS_PATH))
AUDIT_PATH = Path(os.environ.get("MIGRATION_AUDIT", DEFAULT_AUDIT_PATH))
PLAN_PATH = Path(os.environ.get("MIGRATION_PLAN", ROOT / "output" / "migration_plan.md"))
AUDIT_TAIL_LINES = 20


def _approver() -> str:
    return st.session_state.get("approver", "").strip()


def _require_approver() -> bool:
    if not _approver():
        st.error("Enter the approver name at the top of the page first.")
        return False
    try:
        approval.verify_approver(
            _approver(), st.session_state.get("approver_pin", ""), audit_path=AUDIT_PATH
        )
    except ApprovalError as exc:
        st.error(f"Not allowed: {exc}")
        return False
    return True


def _plan_items() -> list[dict]:
    return st.session_state.get("items", [])


def _reset_demo() -> None:
    for path in (APPROVALS_PATH, AUDIT_PATH, PLAN_PATH):
        if path.exists():
            path.unlink()
    for key in ("items", "errors", "plan_id", "plan_bytes", "label_counts"):
        st.session_state.pop(key, None)


def _run_agent() -> None:
    summary = run_pipeline(
        inventory_path=DEFAULT_INVENTORY,
        rules_path=DEFAULT_RULES,
        approvals_path=APPROVALS_PATH,
        audit_path=AUDIT_PATH,
    )
    st.session_state["items"] = summary["items"]
    st.session_state["errors"] = summary["errors"]
    st.session_state["label_counts"] = summary["label_counts"]
    # A new run changes the plan contents, so any earlier plan request is stale.
    st.session_state.pop("plan_id", None)
    st.session_state.pop("plan_bytes", None)


def _decide_retire(record: dict, action: str, reason: str = "") -> bool:
    try:
        if action == "approve":
            approval.approve(record["id"], _approver(), path=APPROVALS_PATH, audit_path=AUDIT_PATH)
        else:
            approval.reject(record["id"], _approver(), reason, path=APPROVALS_PATH, audit_path=AUDIT_PATH)
    except (ApprovalError, ValueError) as exc:
        st.error(str(exc))
        return False
    return True


def _request_plan() -> bool:
    try:
        plan_items = build_plan_items(_plan_items(), APPROVALS_PATH)
    except ApprovalError as exc:
        st.error(f"Plan not requested: {exc}")
        return False
    record = approval.request(
        "write_plan",
        str(PLAN_PATH),
        plan_digest=approval.plan_hash(plan_items, str(PLAN_PATH)),
        path=APPROVALS_PATH,
        audit_path=AUDIT_PATH,
    )
    st.session_state["plan_id"] = record["id"]
    st.session_state.pop("plan_bytes", None)
    return True


def _decide_plan(action: str, reason: str = "") -> bool:
    plan_id = st.session_state["plan_id"]
    try:
        if action == "approve":
            approval.approve(plan_id, _approver(), path=APPROVALS_PATH, audit_path=AUDIT_PATH)
        else:
            approval.reject(plan_id, _approver(), reason, path=APPROVALS_PATH, audit_path=AUDIT_PATH)
    except (ApprovalError, ValueError) as exc:
        st.error(str(exc))
        return False
    return True


def _write_plan() -> None:
    try:
        # Rebuilt from the current decisions: if they changed, the plan hash
        # no longer matches the approved request and the write is refused.
        plan_items = build_plan_items(_plan_items(), APPROVALS_PATH)
        write_plan(
            plan_items,
            str(PLAN_PATH),
            approval_id=st.session_state["plan_id"],
            approvals_path=APPROVALS_PATH,
            audit_path=AUDIT_PATH,
        )
        st.session_state["plan_bytes"] = PLAN_PATH.read_bytes()
    except (ApprovalError, ValueError) as exc:
        st.session_state.pop("plan_bytes", None)
        st.error(f"Plan not written: {exc}")


def _results_section() -> None:
    st.subheader("Results")
    items = _plan_items()
    if not items:
        st.info("Run the agent to see results.")
        return
    rows = [
        {
            "object": item["name"],
            "type": item["type"],
            "label": item["label"],
            "reason": item["reason"],
            "rule ID": ", ".join(item["rule_ids"]) or "-",
            "effort (h)": item["effort_hours"],
        }
        for item in items
    ]
    st.dataframe(rows, hide_index=True)
    for error in st.session_state.get("errors", []):
        st.error(f"{error['name']}: {error['error']}")


def _retire_section() -> None:
    st.subheader("Retire approvals")
    records = approval.list_requests("retire", path=APPROVALS_PATH)
    if not records:
        st.info("No retire approvals yet. Run the agent first.")
        return
    for record in records:
        with st.container(border=True):
            st.markdown(f"**{record['subject']}** — status: `{record['status']}`")
            if record["status"] != approval.PENDING:
                if record["approver"]:
                    st.caption(f"Decided by {record['approver']}. {record['reason'] or ''}")
                continue
            cols = st.columns([1, 2, 1])
            if cols[0].button("Approve", key=f"approve_{record['id']}"):
                if _require_approver() and _decide_retire(record, "approve"):
                    st.rerun()
            reason = cols[1].text_input("Rejection reason", key=f"reason_{record['id']}")
            if cols[2].button("Reject", key=f"reject_{record['id']}"):
                if _require_approver() and _decide_retire(record, "reject", reason):
                    st.rerun()


def _plan_section() -> None:
    st.subheader("Plan")
    plan_id = st.session_state.get("plan_id")
    has_items = bool(_plan_items())

    if st.button("Request plan approval", disabled=not has_items):
        if _request_plan():
            st.rerun()
    if not has_items:
        st.caption("Run the agent before requesting plan approval.")

    if plan_id:
        record = approval.get(plan_id, path=APPROVALS_PATH)
        st.markdown(f"Plan request `{plan_id}` — status: `{record['status']}`")
        if record["status"] == approval.PENDING:
            cols = st.columns([1, 2, 1])
            if cols[0].button("Approve plan"):
                if _require_approver() and _decide_plan("approve"):
                    st.rerun()
            reason = cols[1].text_input("Plan rejection reason", key="plan_reason")
            if cols[2].button("Reject plan"):
                if _require_approver() and _decide_plan("reject", reason):
                    st.rerun()
        elif record["approver"]:
            st.caption(f"Decided by {record['approver']}. {record['reason'] or ''}")

    if st.button("Write plan", disabled=plan_id is None):
        _write_plan()

    if st.session_state.get("plan_bytes"):
        st.success(f"Plan written to {PLAN_PATH}")
        st.download_button(
            "Download plan",
            data=st.session_state["plan_bytes"],
            file_name=PLAN_PATH.name,
            mime="text/markdown",
        )

def _agent_plan_section() -> None:
    """Plan requests made by Claude through the MCP write_plan tool."""
    own_id = st.session_state.get("plan_id")
    records = [
        r for r in approval.list_requests("write_plan", path=APPROVALS_PATH)
        if r["id"] != own_id
    ]
    if not records:
        return
    st.subheader("Plan requests from Claude (MCP)")
    for record in records:
        with st.container(border=True):
            st.markdown(
                f"**{record['subject']}** — id `{record['id']}` — status: `{record['status']}`"
            )
            if record["status"] != approval.PENDING:
                if record["approver"]:
                    st.caption(f"Decided by {record['approver']}. {record['reason'] or ''}")
                continue
            cols = st.columns([1, 2, 1])
            if cols[0].button("Approve", key=f"approve_plan_{record['id']}"):
                if _require_approver() and _decide_retire(record, "approve"):
                    st.rerun()
            reason = cols[1].text_input("Rejection reason", key=f"plan_reason_{record['id']}")
            if cols[2].button("Reject", key=f"reject_plan_{record['id']}"):
                if _require_approver() and _decide_retire(record, "reject", reason):
                    st.rerun()







def _audit_section() -> None:
    st.subheader("Audit log")
    records = read_recent(AUDIT_PATH, AUDIT_TAIL_LINES)
    if not records:
        st.info("No audit entries yet.")
        return
    st.caption(f"Last {len(records)} entries, newest first.")
    st.dataframe([table_row(r) for r in records], hide_index=True)
    with st.expander("Raw JSON"):
        raw = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
        st.code(raw, language="json")


def main() -> None:
    st.set_page_config(page_title="S/4HANA Migration Planner", layout="wide")
    st.title("S/4HANA Migration Planner")

    st.text_input("Approver name", key="approver", placeholder="e.g. Lead SAP Solution Architect")
    st.text_input("Approver PIN", key="approver_pin", type="password")

    if st.button("Run agent", type="primary"):
        _run_agent()

    _results_section()
    _retire_section()
    _plan_section()
    _agent_plan_section()
    _audit_section()

    st.divider()
    if st.button("Reset demo"):
        _reset_demo()
        st.rerun()


main()
