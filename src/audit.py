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
