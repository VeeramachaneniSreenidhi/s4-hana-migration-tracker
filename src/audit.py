"""Append-only audit log for the migration planner.

Each agent step is written as one JSON line to audit.jsonl. Inputs and
outputs are summarised, not copied: secret-looking keys are redacted,
long strings are truncated and lists are reduced to their length.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_AUDIT_PATH = Path(__file__).resolve().parent.parent / "audit.jsonl"
APPROVAL_STATES = ("not_required", "pending", "approved", "rejected")
MAX_STRING_LENGTH = 200
SECRET_KEY_PARTS = ("key", "token", "secret", "password", "passwd", "credential", "auth")
REDACTED = "[REDACTED]"


def summarize(value: Any) -> Any:
    """Return a loggable version of a value: redacted, truncated, reduced."""
    if isinstance(value, dict):
        return {
            str(k): REDACTED if _is_secret_key(str(k)) else summarize(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return {"count": len(value)}
    if isinstance(value, str):
        if len(value) > MAX_STRING_LENGTH:
            return value[:MAX_STRING_LENGTH] + f"...[{len(value)} chars]"
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return f"<{type(value).__name__}>"


def log_event(
    step: int | str,
    tool: str,
    input_summary: Any,
    output_summary: Any,
    decision: str | None,
    approval_state: str,
    path: Path | str = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Append one audit record and return it."""
    if approval_state not in APPROVAL_STATES:
        raise ValueError(f"approval_state must be one of {APPROVAL_STATES}")

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "step": step,
        "tool": tool,
        "input_summary": summarize(input_summary),
        "output_summary": summarize(output_summary),
        "decision": decision,
        "approval_state": approval_state,
    }

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in SECRET_KEY_PARTS)


def read_recent(path: Path | str, limit: int = 20) -> list[dict[str, Any]]:
    """Return the last `limit` audit records, newest first.

    Lines that are not valid JSON are skipped rather than breaking the view.
    """
    target = Path(path)
    if not target.exists():
        return []
    records = []
    for line in target.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(records))


def table_row(record: dict[str, Any]) -> dict[str, Any]:
    """Flatten one audit record into the columns shown in the UI table."""
    inputs = record.get("input_summary") or {}
    obj = inputs.get("name") or inputs.get("subject") or "-"
    approver = inputs.get("approver") or "-"
    return {
        "time": record.get("timestamp", ""),
        "step": record.get("step", ""),
        "tool": record.get("tool", ""),
        "object": obj,
        "decision": record.get("decision") or "-",
        "approval_state": record.get("approval_state", ""),
        "approver": approver,
    }
