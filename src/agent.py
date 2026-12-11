"""Deterministic migration agent.

Runs, for each object in the inventory:
    load (once) -> match -> classify -> estimate -> gate

Each step is its own function and writes one audit entry. Retire labels
are sent to the approval gate, which records them as PENDING. Nothing is
approved or written here. Run from the command line with:

    python -m src.agent
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from typing import Any

from src import approval
from src.approval import DEFAULT_APPROVALS_PATH
from src.audit import DEFAULT_AUDIT_PATH, log_event
from src.tools import (
    classify_object,
    estimate_effort,
    load_inventory,
    match_simplification,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INVENTORY = ROOT / "data" / "custom_inventory.json"
DEFAULT_RULES = ROOT / "data" / "simplification_rules.json"


def step_load(inventory_path: Path, audit_path: Path) -> list[dict[str, Any]]:
    objects = load_inventory(str(inventory_path))
    log_event(
        "load", "load_inventory",
        {"inventory_path": str(inventory_path)},
        {"count": len(objects)},
        None, "not_required", path=audit_path,
    )
    return objects


def step_match(
    obj: dict[str, Any], rules_path: Path, audit_path: Path
) -> list[dict[str, str]]:
    matches = match_simplification(obj, str(rules_path))
    log_event(
        "match", "match_simplification",
        {"name": obj["name"]},
        {"rule_ids": [m["rule_id"] for m in matches]},
        None, "not_required", path=audit_path,
    )
    return matches


def step_classify(
    obj: dict[str, Any],
    matches: list[dict[str, str]],
    rules_path: Path,
    audit_path: Path,
) -> dict[str, Any]:
    classification = classify_object(obj, matches, str(rules_path))
    log_event(
        "classify", "classify_object",
        {"name": obj["name"], "rule_ids": classification["rule_ids"]},
        {"reason": classification["reason"]},
        classification["label"], "not_required", path=audit_path,
    )
    return classification


def step_estimate(
    obj: dict[str, Any], classification: dict[str, Any], audit_path: Path
) -> dict[str, Any]:
    estimate = estimate_effort(classification["label"], obj["complexity_score"])
    log_event(
        "estimate", "estimate_effort",
        {"name": obj["name"], "complexity_score": obj["complexity_score"]},
        estimate,
        None, "not_required", path=audit_path,
    )
    return estimate


def step_gate(
    classification: dict[str, Any], approvals_path: Path, audit_path: Path
) -> str | None:
    """Send retire labels to the approval gate. Returns the request id."""
    approval_id = approval.record_classification(
        classification, path=approvals_path, audit_path=audit_path
    )
    state = "pending" if approval_id else "not_required"
    log_event(
        "gate", "record_classification",
        {"name": classification["name"], "label": classification["label"]},
        {"approval_id": approval_id},
        classification["label"], state, path=audit_path,
    )
    return approval_id


def run_pipeline(
    inventory_path: Path = DEFAULT_INVENTORY,
    rules_path: Path = DEFAULT_RULES,
    approvals_path: Path = DEFAULT_APPROVALS_PATH,
    audit_path: Path = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Run the pipeline over every object and return a summary.

    A ValueError on one object is logged and recorded as an error; the
    remaining objects still run.
    """
    objects = step_load(inventory_path, audit_path)
    items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for obj in objects:
        try:
            matches = step_match(obj, rules_path, audit_path)
            classification = step_classify(obj, matches, rules_path, audit_path)
            estimate = step_estimate(obj, classification, audit_path)
            approval_id = step_gate(classification, approvals_path, audit_path)
        except ValueError as exc:
            log_event(
                "error", "pipeline",
                {"name": obj.get("name", "?")},
                {"error": str(exc)},
                "error", "not_required", path=audit_path,
            )
            errors.append({"name": str(obj.get("name", "?")), "error": str(exc)})
            continue

        items.append(
            {
                "name": obj["name"],
                "type": obj["type"],
                "complexity_score": obj["complexity_score"],
                "label": classification["label"],
                "rule_ids": classification["rule_ids"],
                "reason": classification["reason"],
                "wave": estimate["wave"],
                "effort_hours": estimate["effort_hours"],
                "approval_id": approval_id,
            }
        )

    return {
        "items": items,
        "errors": errors,
        "label_counts": dict(Counter(item["label"] for item in items)),
        "pending": approval.list_pending(approvals_path),
    }


def format_summary(summary: dict[str, Any]) -> str:
    counts = summary["label_counts"]
    lines = [
        "Migration agent summary",
        "-----------------------",
        f"Objects processed: {len(summary['items'])}",
        f"Errors:            {len(summary['errors'])}",
        "Labels:",
    ]
    for label in ("retire", "adapt", "keep"):
        lines.append(f"  {label:<8} {counts.get(label, 0)}")

    pending = summary["pending"]
    lines.append(f"Pending approvals: {len(pending)}")
    for record in pending:
        lines.append(f"  {record['id']}  {record['kind']:<10} {record['subject']}")

    for error in summary["errors"]:
        lines.append(f"Error on {error['name']}: {error['error']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the migration agent.")
    parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--approvals", type=Path, default=DEFAULT_APPROVALS_PATH)
    parser.add_argument("--audit", type=Path, default=DEFAULT_AUDIT_PATH)
    args = parser.parse_args(argv)

    summary = run_pipeline(
        inventory_path=args.inventory,
        rules_path=args.rules,
        approvals_path=args.approvals,
        audit_path=args.audit,
    )
    print(format_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
