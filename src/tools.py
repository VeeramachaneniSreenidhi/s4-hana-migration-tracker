"""Pure tool logic for the S/4HANA Migration Planner.

The five tools from spec.md. No MCP wiring here, so tests and evals can
import them directly.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src import approval
from src.approval import APPROVED, DEFAULT_APPROVALS_PATH, PENDING, ApprovalError, plan_hash
from src.audit import DEFAULT_AUDIT_PATH

MAX_BATCH_OBJECTS = 500
VALID_LABELS = ("retire", "adapt", "keep")
WAVE_BY_LABEL = {
    "retire": "Wave 0 Retire",
    "keep": "Wave 1 Quick Keep",
    "adapt": "Wave 2 Adapt",
}
# Objects whose retire was rejected are kept and listed for review.
REVIEW_WAVE = "Retire rejected - keep for review"
# Effort model: base hours per label plus hours per complexity point.
EFFORT_BASE_HOURS = {"retire": 0.5, "keep": 1.0, "adapt": 4.0}
EFFORT_PER_COMPLEXITY = {"retire": 0.5, "keep": 1.0, "adapt": 2.0}
# Unused for this many days with zero executions counts as retire.
UNUSED_DAYS_THRESHOLD = 365

REQUIRED_OBJECT_KEYS = (
    "name",
    "type",
    "description",
    "loc",
    "last_used_days",
    "exec_count",
    "complexity_score",
    "references",
)
REPORT_EXTENSIONS = (".md", ".json")
RULE_KEYS = ("rule_id", "object_type", "title", "sap_note", "disposition")


def load_inventory(inventory_path: str) -> list[dict[str, Any]]:
    """Read and validate a custom object inventory JSON file."""
    path = Path(inventory_path)
    if ".." in path.parts:
        raise ValueError("inventory_path must not contain '..'")
    if not path.is_file():
        raise FileNotFoundError(f"inventory file not found: {inventory_path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"inventory is not valid JSON: {exc}") from exc

    if not isinstance(data, list):
        raise ValueError("inventory must be a JSON array of objects")
    if not data:
        raise ValueError("inventory is empty")
    if len(data) > MAX_BATCH_OBJECTS:
        raise ValueError(
            f"batch has {len(data)} objects; limit is {MAX_BATCH_OBJECTS}"
        )

    for index, obj in enumerate(data):
        if not isinstance(obj, dict):
            raise ValueError(f"object at index {index} is not a JSON object")
        missing = [key for key in REQUIRED_OBJECT_KEYS if key not in obj]
        if missing:
            raise ValueError(
                f"object {obj.get('name', index)!r} is missing fields: {missing}"
            )
    return data


def match_simplification(
    object_record: dict[str, Any], rules_path: str
) -> list[dict[str, str]]:
    """Return simplification rules whose object type appears in the object.

    A rule matches when every underscore-separated part of its object_type
    (e.g. "VBRK_VBRP" -> VBRK, VBRP) appears among the object's name parts
    or its references.
    """
    rules = _load_rules(rules_path)
    tokens = {part.upper() for part in str(object_record["name"]).split("_")}
    tokens |= {str(ref).upper() for ref in object_record["references"]}

    matches = []
    for rule in rules:
        parts = {part.upper() for part in rule["object_type"].split("_")}
        if parts <= tokens:
            matches.append(
                {
                    "rule_id": rule["rule_id"],
                    "title": rule["title"],
                    "sap_note": rule["sap_note"],
                    "disposition": rule["disposition"],
                }
            )
    return matches


def classify_object(
    object_record: dict[str, Any],
    simplification_matches: list[dict[str, str]],
    rules_path: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Label an object retire, adapt or keep, with a non-empty reason.

    Rules:
      - exec_count == 0 and last_used_days > UNUSED_DAYS_THRESHOLD -> retire
      - otherwise any match with disposition ADAPT or REVIEW -> adapt
      - otherwise -> keep

    If `reason` is given it must be non-empty; otherwise a technical reason
    is generated. Every rule ID must exist in the rules file.
    """
    if reason is not None and not reason.strip():
        raise ValueError("reason must be non-empty")

    known_ids = {rule["rule_id"] for rule in _load_rules(rules_path)}
    unknown = [
        match["rule_id"]
        for match in simplification_matches
        if match["rule_id"] not in known_ids
    ]
    if unknown:
        raise ValueError(f"unknown simplification rule IDs: {unknown}")

    name = object_record["name"]
    exec_count = object_record["exec_count"]
    last_used = object_record["last_used_days"]
    rule_ids = [match["rule_id"] for match in simplification_matches]

    if exec_count == 0 and last_used > UNUSED_DAYS_THRESHOLD:
        label = "retire"
        generated = (
            f"{name} has 0 executions and was last used {last_used} days ago; "
            "no active use to migrate"
        )
    elif any(m["disposition"] in ("ADAPT", "REVIEW") for m in simplification_matches):
        label = "adapt"
        generated = (
            f"{name} matches simplification rule(s) {', '.join(rule_ids)} "
            "that require changes for S/4HANA"
        )
    else:
        label = "keep"
        generated = (
            f"{name} is actively used ({exec_count} executions) and has no "
            "simplification matches"
        )

    return {
        "name": name,
        "label": label,
        "reason": reason if reason is not None else generated,
        "rule_ids": rule_ids,
    }


def estimate_effort(classification: str, complexity_score: float) -> dict[str, Any]:
    """Estimate effort in hours and assign a migration wave."""
    if classification not in VALID_LABELS:
        raise ValueError(f"classification must be one of {VALID_LABELS}")
    if complexity_score < 0:
        raise ValueError("complexity_score must be >= 0")

    hours = (
        EFFORT_BASE_HOURS[classification]
        + EFFORT_PER_COMPLEXITY[classification] * complexity_score
    )
    return {
        "effort_hours": round(hours, 1),
        "wave": WAVE_BY_LABEL[classification],
    }


def build_plan_items(
    items: list[dict[str, Any]],
    approvals_path: Path | str = DEFAULT_APPROVALS_PATH,
) -> list[dict[str, Any]]:
    """Turn agent results into plan items, using the retire decisions.

    - Retire with an APPROVED decision stays a retire.
    - Retire with a REJECTED decision becomes a keep in REVIEW_WAVE, with
      the rejection reason, so the plan can be written.
    - Any retire still PENDING raises: a plan cannot be requested until
      every retire is decided.
    """
    plan: list[dict[str, Any]] = []
    for item in items:
        if item["label"] != "retire":
            plan.append(dict(item))
            continue

        record = approval.get(item["approval_id"], approvals_path)
        if record["status"] == PENDING:
            raise ApprovalError(
                f"retire of {item['name']!r} is still PENDING; decide it first",
                record["id"],
            )
        if record["status"] == APPROVED:
            plan.append(dict(item))
            continue

        effort = estimate_effort("keep", item["complexity_score"])
        plan.append(
            {
                **item,
                "label": "keep",
                "wave": REVIEW_WAVE,
                "effort_hours": effort["effort_hours"],
                "reason": (
                    f"Retire rejected by {record['approver']}: {record['reason']}"
                ),
            }
        )
    return plan


def write_plan(
    classified_items: list[dict[str, Any]],
    output_path: str,
    approval_id: str | None = None,
    approvals_path: Path | str = DEFAULT_APPROVALS_PATH,
    audit_path: Path | str = DEFAULT_AUDIT_PATH,
) -> dict[str, Any]:
    """Write a Markdown migration plan and return summary counts.

    Every item must carry a non-empty `reason`. The write is gated:
      - with no approval_id, a PENDING write_plan request is created and
        PlanNotApprovedError is raised with its id;
      - with an approval_id, that request must be APPROVED for this exact
        plan (matched by hash), and every retire item must carry its own
        APPROVED retire approval in `approval_id` on the item.
    """
    path = Path(output_path)
    if ".." in path.parts:
        raise ValueError("output_path must not contain '..'")
    if path.suffix not in REPORT_EXTENSIONS:
        raise ValueError(f"output_path must end with one of {REPORT_EXTENSIONS}")

    counts = {label: 0 for label in VALID_LABELS}
    for item in classified_items:
        if not str(item.get("reason", "")).strip():
            raise ValueError(f"item {item.get('name', '?')!r} has an empty reason")
        if item.get("label") not in counts:
            raise ValueError(f"invalid label for {item.get('name', '?')!r}: {item.get('label')}")

    digest = plan_hash(classified_items, output_path)
    if approval_id is None:
        record = approval.request(
            "write_plan", output_path, plan_digest=digest,
            path=approvals_path, audit_path=audit_path,
        )
        raise ApprovalError(
            f"plan {output_path!r} is PENDING approval", record["id"]
        )

    approval.require_approved(
        approval_id, "write_plan", output_path, plan_digest=digest,
        path=approvals_path, audit_path=audit_path,
    )
    for item in classified_items:
        if item["label"] == "retire":
            approval.require_approved(
                item.get("approval_id"), "retire", item["name"],
                path=approvals_path, audit_path=audit_path,
            )

    for item in classified_items:
        counts[item["label"]] += 1
    main_rows = [i for i in classified_items if i["wave"] != REVIEW_WAVE]
    review_rows = [i for i in classified_items if i["wave"] == REVIEW_WAVE]

    lines = ["# Migration Plan", ""] + _plan_table(main_rows)
    if review_rows:
        lines += ["", "## Retire rejected - keep for review", ""]
        lines += _plan_table(review_rows)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "output_path": str(path),
        "total": len(classified_items),
        "review": len(review_rows),
        **counts,
    }


def _plan_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Object | Label | Wave | Effort (h) | Reason |",
        "|---|---|---|---|---|",
    ]
    for item in rows:
        reason = str(item["reason"]).strip()
        lines.append(
            f"| {item['name']} | {item['label']} | {item['wave']} | "
            f"{item['effort_hours']} | {reason} |"
        )
    return lines


def _load_rules(rules_path: str) -> list[dict[str, Any]]:
    path = Path(rules_path)
    if ".." in path.parts:
        raise ValueError("rules_path must not contain '..'")
    if not path.is_file():
        raise FileNotFoundError(f"rules file not found: {rules_path}")
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"rules file is not valid JSON: {exc}") from exc
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules file must be a non-empty JSON array")
    seen: set[str] = set()
    for index, rule in enumerate(rules):
        missing = [key for key in RULE_KEYS if key not in rule]
        if missing:
            raise ValueError(f"rule at index {index} is missing fields: {missing}")
        if rule["rule_id"] in seen:
            raise ValueError(f"duplicate rule ID in rules file: {rule['rule_id']}")
        seen.add(rule["rule_id"])
    return rules
