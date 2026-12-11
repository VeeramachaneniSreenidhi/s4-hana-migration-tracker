import json
from pathlib import Path

import pytest

from src import approval
from src.approval import ApprovalError, approve, get, reject
from src.tools import (
    MAX_BATCH_OBJECTS,
    classify_object,
    estimate_effort,
    load_inventory,
    match_simplification,
    write_plan,
)

ROOT = Path(__file__).resolve().parent.parent
INVENTORY = str(ROOT / "data" / "custom_inventory.json")
RULES = str(ROOT / "data" / "simplification_rules.json")


def _obj(name="Z_TEST_REPORT", **overrides):
    record = {
        "name": name,
        "type": "REPORT",
        "description": "test object",
        "loc": 100,
        "last_used_days": 10,
        "exec_count": 50,
        "complexity_score": 2,
        "references": [],
    }
    record.update(overrides)
    return record


def _by_name(name):
    for obj in load_inventory(INVENTORY):
        if obj["name"] == name:
            return obj
    raise KeyError(name)


# --- load_inventory -------------------------------------------------------

def test_load_inventory_reads_sample_file():
    objects = load_inventory(INVENTORY)
    assert len(objects) == 12


def test_load_inventory_rejects_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_inventory(str(tmp_path / "nope.json"))


def test_load_inventory_rejects_invalid_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_inventory(str(bad))


def test_load_inventory_rejects_non_list(tmp_path):
    path = tmp_path / "obj.json"
    path.write_text(json.dumps({"name": "Z_X"}), encoding="utf-8")
    with pytest.raises(ValueError, match="JSON array"):
        load_inventory(str(path))


def test_load_inventory_rejects_missing_field(tmp_path):
    record = _obj()
    del record["complexity_score"]
    path = tmp_path / "inv.json"
    path.write_text(json.dumps([record]), encoding="utf-8")
    with pytest.raises(ValueError, match="complexity_score"):
        load_inventory(str(path))


def test_load_inventory_rejects_oversized_batch(tmp_path):
    path = tmp_path / "big.json"
    path.write_text(
        json.dumps([_obj(f"Z_OBJ_{i}") for i in range(MAX_BATCH_OBJECTS + 1)]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="limit"):
        load_inventory(str(path))


def test_load_inventory_rejects_path_traversal():
    with pytest.raises(ValueError, match=r"\.\."):
        load_inventory("../secrets.json")


# --- match_simplification -------------------------------------------------

def test_matnr_object_matches_matnr_rule():
    matches = match_simplification(_by_name("Z_MM_MATNR_VALIDATE"), RULES)
    assert [m["rule_id"] for m in matches] == ["SI_MATNR_01"]


def test_billing_smartform_matches_vbrk_vbrp_rule():
    matches = match_simplification(_by_name("Y_SD_INVOICE_SMARTFORM"), RULES)
    assert [m["rule_id"] for m in matches] == ["SI_SD_FK_02"]
    assert matches[0]["disposition"] == "REVIEW"


def test_object_without_related_tables_has_no_matches():
    assert match_simplification(_by_name("Z_BP_VENDOR_LEGACY_API"), RULES) == []


def test_match_requires_all_parts_of_rule_type():
    # VBRK_VBRP needs both VBRK and VBRP; VBRK alone is not enough.
    record = _obj("Z_ONLY_VBRK", references=["VBRK"])
    assert match_simplification(record, RULES) == []


# --- classify_object ------------------------------------------------------

def test_unused_object_is_retire():
    record = _by_name("Z_BP_VENDOR_LEGACY_API")
    result = classify_object(record, [], RULES)
    assert result["label"] == "retire"
    assert result["reason"]


def test_matched_review_rule_is_adapt():
    record = _by_name("Y_SD_INVOICE_SMARTFORM")
    matches = match_simplification(record, RULES)
    result = classify_object(record, matches, RULES)
    assert result["label"] == "adapt"
    assert result["rule_ids"] == ["SI_SD_FK_02"]


def test_active_object_without_matches_is_keep():
    record = _by_name("Y_SD_PRICING_ENHANCE")
    result = classify_object(record, [], RULES)
    assert result["label"] == "keep"


def test_zero_exec_but_recent_use_is_not_retire():
    record = _obj(exec_count=0, last_used_days=30)
    assert classify_object(record, [], RULES)["label"] == "keep"


def test_empty_reason_is_rejected():
    with pytest.raises(ValueError, match="reason"):
        classify_object(_obj(), [], RULES, reason="")


def test_whitespace_reason_is_rejected():
    with pytest.raises(ValueError, match="reason"):
        classify_object(_obj(), [], RULES, reason="   ")


def test_supplied_reason_is_kept():
    result = classify_object(_obj(), [], RULES, reason="Reviewed by architect")
    assert result["reason"] == "Reviewed by architect"


def test_unknown_rule_id_is_rejected():
    fake = [{"rule_id": "SI_MADE_UP_99", "disposition": "ADAPT"}]
    with pytest.raises(ValueError, match="SI_MADE_UP_99"):
        classify_object(_obj(), fake, RULES)


# --- estimate_effort ------------------------------------------------------

@pytest.mark.parametrize(
    "label, wave",
    [
        ("retire", "Wave 0 Retire"),
        ("keep", "Wave 1 Quick Keep"),
        ("adapt", "Wave 2 Adapt"),
    ],
)
def test_wave_follows_label(label, wave):
    assert estimate_effort(label, 2)["wave"] == wave


def test_effort_grows_with_complexity():
    low = estimate_effort("adapt", 1)["effort_hours"]
    high = estimate_effort("adapt", 4)["effort_hours"]
    assert high > low


def test_invalid_label_is_rejected():
    with pytest.raises(ValueError):
        estimate_effort("delete", 2)


def test_negative_complexity_is_rejected():
    with pytest.raises(ValueError):
        estimate_effort("keep", -1)


# --- write_plan -----------------------------------------------------------

def _item(label="keep", reason="ok", name="Z_A"):
    effort = estimate_effort(label, 2)
    return {
        "name": name,
        "label": label,
        "reason": reason,
        "wave": effort["wave"],
        "effort_hours": effort["effort_hours"],
    }


def _stores(tmp_path):
    return {
        "approvals_path": tmp_path / "approvals.json",
        "audit_path": tmp_path / "audit.jsonl",
    }


def _approved_plan_id(items, out, stores):
    """Request a plan approval, approve it, and return the approval id."""
    with pytest.raises(ApprovalError) as exc:
        write_plan(items, str(out), **stores)
    approve(
        exc.value.approval_id, "Lead Architect",
        path=stores["approvals_path"], audit_path=stores["audit_path"],
    )
    return exc.value.approval_id


def test_write_plan_writes_markdown_and_counts(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    items = [_item("keep", name="Z_A"), _item("adapt", name="Z_B")]
    plan_id = _approved_plan_id(items, out, stores)
    summary = write_plan(items, str(out), approval_id=plan_id, **stores)
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    assert "| Z_A | keep |" in text and "| Z_B | adapt |" in text
    assert summary["total"] == 2
    assert summary["keep"] == 1 and summary["adapt"] == 1
    assert summary["retire"] == 0


def test_write_plan_without_approval_creates_pending_request(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    with pytest.raises(ApprovalError, match="PENDING") as exc:
        write_plan([_item()], str(out), **stores)
    assert not out.exists()
    assert get(exc.value.approval_id, stores["approvals_path"])["status"] == "PENDING"


def test_write_plan_rejects_empty_reason(tmp_path):
    with pytest.raises(ValueError, match="empty reason"):
        write_plan([_item(reason="")], str(tmp_path / "plan.md"), **_stores(tmp_path))


def test_write_plan_rejects_bad_extension(tmp_path):
    with pytest.raises(ValueError, match="must end with"):
        write_plan([_item()], str(tmp_path / "plan.txt"), **_stores(tmp_path))


def test_write_plan_rejects_path_traversal(tmp_path):
    with pytest.raises(ValueError, match=r"\.\."):
        write_plan([_item()], "../plan.md", **_stores(tmp_path))


def test_write_plan_refuses_changed_plan(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    plan_id = _approved_plan_id([_item(name="Z_A")], out, stores)
    with pytest.raises(ApprovalError, match="plan changed"):
        write_plan([_item(name="Z_OTHER")], str(out), approval_id=plan_id, **stores)
    assert not out.exists()


def test_write_plan_refuses_rejected_plan(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    items = [_item()]
    with pytest.raises(ApprovalError) as exc:
        write_plan(items, str(out), **stores)
    reject(
        exc.value.approval_id, "Lead Architect", "Scope unclear",
        path=stores["approvals_path"], audit_path=stores["audit_path"],
    )
    with pytest.raises(ApprovalError, match="REJECTED"):
        write_plan(items, str(out), approval_id=exc.value.approval_id, **stores)
    assert not out.exists()


def test_write_plan_needs_approved_retire_for_retire_items(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    retire_item = _item("retire", name="Z_OLD")
    items = [retire_item]
    plan_id = _approved_plan_id(items, out, stores)
    with pytest.raises(ApprovalError, match="retire"):
        write_plan(items, str(out), approval_id=plan_id, **stores)
    assert not out.exists()


# --- build_plan_items and review section ---------------------------------

from src.tools import REVIEW_WAVE, build_plan_items  # noqa: E402


def _agent_item(name, label, approval_id=None, complexity=2):
    effort = estimate_effort(label, complexity)
    return {
        "name": name,
        "type": "REPORT",
        "complexity_score": complexity,
        "label": label,
        "rule_ids": [],
        "reason": f"{name} reason",
        "wave": effort["wave"],
        "effort_hours": effort["effort_hours"],
        "approval_id": approval_id,
    }


def test_build_plan_items_refuses_while_retire_pending(tmp_path):
    stores = _stores(tmp_path)
    rid = approval.request("retire", "Z_OLD", path=stores["approvals_path"], audit_path=stores["audit_path"])["id"]
    items = [_agent_item("Z_OLD", "retire", approval_id=rid)]
    with pytest.raises(ApprovalError, match="still PENDING"):
        build_plan_items(items, stores["approvals_path"])


def test_build_plan_items_moves_rejected_retire_to_review(tmp_path):
    stores = _stores(tmp_path)
    rid = approval.request("retire", "Z_OLD", path=stores["approvals_path"], audit_path=stores["audit_path"])["id"]
    reject(rid, "Lead Architect", "Still used by month-end", path=stores["approvals_path"], audit_path=stores["audit_path"])
    built = build_plan_items([_agent_item("Z_OLD", "retire", approval_id=rid)], stores["approvals_path"])
    assert built[0]["label"] == "keep"
    assert built[0]["wave"] == REVIEW_WAVE
    assert "Still used by month-end" in built[0]["reason"]
    assert built[0]["effort_hours"] == estimate_effort("keep", 2)["effort_hours"]


def test_approve_one_reject_one_plan_writes_with_rejected_in_review(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    store, audit = stores["approvals_path"], stores["audit_path"]
    keep_id = approval.request("retire", "Z_APPROVED", path=store, audit_path=audit)["id"]
    drop_id = approval.request("retire", "Z_REJECTED", path=store, audit_path=audit)["id"]
    approval.approve(keep_id, "Lead Architect", path=store, audit_path=audit)
    reject(drop_id, "Lead Architect", "Needed for audit trail", path=store, audit_path=audit)

    agent_items = [
        _agent_item("Z_APPROVED", "retire", approval_id=keep_id),
        _agent_item("Z_REJECTED", "retire", approval_id=drop_id),
        _agent_item("Y_ACTIVE", "keep"),
    ]
    plan_items = build_plan_items(agent_items, store)

    with pytest.raises(ApprovalError) as exc:
        write_plan(plan_items, str(out), **stores)
    approve(exc.value.approval_id, "Lead Architect", path=store, audit_path=audit)

    summary = write_plan(plan_items, str(out), approval_id=exc.value.approval_id, **stores)
    assert summary["retire"] == 1
    assert summary["review"] == 1

    text = out.read_text(encoding="utf-8")
    main_part, review_part = text.split("## Retire rejected - keep for review")
    assert "| Z_APPROVED | retire | Wave 0 Retire |" in main_part
    assert "Z_REJECTED" not in main_part
    assert "| Z_REJECTED | keep | Retire rejected - keep for review |" in review_part
    assert "Needed for audit trail" in review_part


def test_any_change_to_plan_items_invalidates_plan_approval(tmp_path):
    out = tmp_path / "plan.md"
    stores = _stores(tmp_path)
    items = [_item("keep", name="Z_A")]
    with pytest.raises(ApprovalError) as exc:
        write_plan(items, str(out), **stores)
    approve(exc.value.approval_id, "Lead Architect",
            path=stores["approvals_path"], audit_path=stores["audit_path"])

    changed = [{**items[0], "reason": "decision changed"}]
    with pytest.raises(ApprovalError, match="plan changed"):
        write_plan(changed, str(out), approval_id=exc.value.approval_id, **stores)
    assert not out.exists()
