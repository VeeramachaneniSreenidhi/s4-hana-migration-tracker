"""File-backed architect approval store (approvals.json).

Two kinds of request exist:
  - "retire":     one per object labelled retire, subject = object name
  - "write_plan": one per plan, subject = output path, bound to a hash of
                  the plan items so an approval cannot be reused for a
                  different plan

Requests start PENDING and move once to APPROVED or REJECTED. Every state
change is written to the audit log. The approver name is logged as given.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.audit import DEFAULT_AUDIT_PATH, log_event

DEFAULT_APPROVALS_PATH = Path(__file__).resolve().parent.parent / "approvals.json"
PENDING = "PENDING"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
KINDS = ("retire", "write_plan")
# Who may approve. Set once with:  python -m src.set_approver
APPROVER_CONFIG_PATH = Path(__file__).resolve().parent.parent / "approver_config.json"


class ApprovalError(Exception):
    """Raised when an action is blocked by the approval gate."""

    def __init__(self, message: str, approval_id: str | None = None) -> None:
        super().__init__(message)
        self.approval_id = approval_id


def plan_hash(items: list[dict[str, Any]], output_path: str) -> str:
    """Stable hash of a plan's items and output path."""
    canonical = json.dumps(
        {"output_path": output_path, "items": items},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def request(
    kind: str,
    subject: str,
    plan_digest: str | None = None,
    path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Add a PENDING request and return it.

    If an identical PENDING request (same kind, subject and plan hash)
    already exists, it is returned instead of adding a duplicate.
    """
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if not subject or not subject.strip():
        raise ValueError("subject must be non-empty")

    records = _load(path)
    for existing in records:
        if (
            existing["status"] == PENDING
            and existing["kind"] == kind
            and existing["subject"] == subject
            and existing["plan_hash"] == plan_digest
        ):
            _audit(existing, "request_duplicate", audit_path)
            return existing

    record = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "subject": subject,
        "plan_hash": plan_digest,
        "status": PENDING,
        "approver": None,
        "reason": None,
        "created_at": _now(),
        "decided_at": None,
    }
    records.append(record)
    _save(path, records)
    _audit(record, "request", audit_path)
    return record


def record_classification(
    classification: dict[str, Any],
    path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> str | None:
    """Add a PENDING retire request if the object is labelled retire.

    Returns the request id, or None when no approval is needed.
    """
    if classification["label"] != "retire":
        return None
    record = request("retire", classification["name"], path=path, audit_path=audit_path)
    return record["id"]


def approve(
    approval_id: str,
    approver: str,
    path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Mark a PENDING request APPROVED."""
    if not approver or not approver.strip():
        raise ValueError("approver must be non-empty")
    records = _load(path)
    record = _find(records, approval_id)
    _require_pending(record)

    record.update(status=APPROVED, approver=approver, decided_at=_now())
    _save(path, records)
    _audit(record, "approve", audit_path)
    return record


def reject(
    approval_id: str,
    approver: str,
    reason: str,
    path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Mark a PENDING request REJECTED. A reason is required."""
    if not approver or not approver.strip():
        raise ValueError("approver must be non-empty")
    if not reason or not reason.strip():
        raise ValueError("reason must be non-empty")
    records = _load(path)
    record = _find(records, approval_id)
    _require_pending(record)

    record.update(
        status=REJECTED, approver=approver, reason=reason, decided_at=_now()
    )
    _save(path, records)
    _audit(record, "reject", audit_path)
    return record


def get(approval_id: str, path: Path | str = DEFAULT_APPROVALS_PATH) -> dict[str, Any]:
    return _find(_load(path), approval_id)


def list_pending(path: Path | str = DEFAULT_APPROVALS_PATH) -> list[dict[str, Any]]:
    """Return all PENDING requests in the store."""
    return [record for record in _load(path) if record["status"] == PENDING]


def list_requests(
    kind: str | None = None, path: Path | str = DEFAULT_APPROVALS_PATH
) -> list[dict[str, Any]]:
    """Return every request in the store, optionally filtered by kind."""
    return [r for r in _load(path) if kind is None or r["kind"] == kind]


def require_approved(
    approval_id: str | None,
    kind: str,
    subject: str,
    plan_digest: str | None = None,
    path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> None:
    """Raise ApprovalError unless the request is APPROVED and matches.

    Refusals are written to the audit log before raising.
    """
    if approval_id is None:
        raise ApprovalError(f"{kind} for {subject!r} has no approval id")

    try:
        record = _find(_load(path), approval_id)
    except KeyError as exc:
        _refuse(kind, subject, approval_id, "unknown approval id", audit_path)
        raise ApprovalError(str(exc), approval_id) from exc

    problem = None
    if record["kind"] != kind or record["subject"] != subject:
        problem = "approval does not match this action"
    elif plan_digest is not None and record["plan_hash"] != plan_digest:
        problem = "plan changed since approval was requested"
    elif record["status"] != APPROVED:
        problem = f"status is {record['status']}, not APPROVED"

    if problem:
        _refuse(kind, subject, approval_id, problem, audit_path)
        raise ApprovalError(f"{kind} refused: {problem}", approval_id)


def pin_hash(pin: str) -> str:
    """SHA-256 of a PIN. Only the hash is stored, never the PIN itself."""
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def _approver_config() -> tuple[str, str] | None:
    """Return (approver name, PIN hash), or None if nobody is configured."""
    name = os.environ.get("MIGRATION_APPROVER")
    pin = os.environ.get("MIGRATION_APPROVER_PIN")
    if name and pin:
        return name.strip(), pin_hash(pin)
    if APPROVER_CONFIG_PATH.exists():
        data = json.loads(APPROVER_CONFIG_PATH.read_text(encoding="utf-8"))
        return str(data["name"]).strip(), str(data["pin_sha256"])
    return None


def verify_approver(
    name: str, pin: str, audit_path: Path | str = DEFAULT_AUDIT_PATH
) -> None:
    """Raise ApprovalError unless name and PIN match the configured approver.

    Fails closed: if no approver is configured, nobody can approve.
    Every refused attempt is written to the audit log.
    """
    config = _approver_config()
    if config is None:
        problem = "no approver is configured; run: python -m src.set_approver"
    else:
        allowed_name, allowed_hash = config
        name_ok = name.strip().casefold() == allowed_name.casefold()
        pin_ok = hmac.compare_digest(pin_hash(pin or ""), allowed_hash)
        problem = None if (name_ok and pin_ok) else (
            f"only {allowed_name} can approve or reject, with the correct PIN"
        )
    if problem:
        log_event(
            step="approval",
            tool="approval.verify_approver",
            input_summary={"approver": name},
            output_summary={"refused": problem},
            decision="refused",
            approval_state="rejected",
            path=audit_path,
        )
        raise ApprovalError(problem)


def _refuse(
    kind: str, subject: str, approval_id: str, problem: str, audit_path: Path | str
) -> None:
    log_event(
        step="approval",
        tool=kind,
        input_summary={"subject": subject, "approval_id": approval_id},
        output_summary={"refused": problem},
        decision="refused",
        approval_state="rejected",
        path=audit_path,
    )


def _audit(record: dict[str, Any], action: str, audit_path: Path | str) -> None:
    state = {PENDING: "pending", APPROVED: "approved", REJECTED: "rejected"}[
        record["status"]
    ]
    log_event(
        step="approval",
        tool=f"approval.{action}",
        input_summary={
            "approval_id": record["id"],
            "kind": record["kind"],
            "subject": record["subject"],
            "approver": record["approver"],
            "reason": record["reason"],
        },
        output_summary={"status": record["status"]},
        decision=record["kind"],
        approval_state=state,
        path=audit_path,
    )


def _require_pending(record: dict[str, Any]) -> None:
    if record["status"] != PENDING:
        raise ApprovalError(
            f"request {record['id']} is already {record['status']}", record["id"]
        )


def _find(records: list[dict[str, Any]], approval_id: str) -> dict[str, Any]:
    for record in records:
        if record["id"] == approval_id:
            return record
    raise KeyError(f"unknown approval id: {approval_id}")


def _load(path: Path | str) -> list[dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return []
    return json.loads(target.read_text(encoding="utf-8"))


def _save(path: Path | str, records: list[dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    _replace_with_retry(temp, target)


def _replace_with_retry(temp: Path, target: Path, attempts: int = 20) -> None:
    """os.replace, retried briefly: on Windows another process reading the
    file (a second Streamlit app, the MCP server, antivirus) can lock it."""
    for attempt in range(attempts):
        try:
            os.replace(temp, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.1)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
