import json

import pytest

from src.approval import (
    APPROVED,
    PENDING,
    REJECTED,
    ApprovalError,
    approve,
    get,
    list_pending,
    plan_hash,
    record_classification,
    reject,
    require_approved,
    request,
)


@pytest.fixture
def stores(tmp_path):
    return {
        "path": tmp_path / "approvals.json",
        "audit_path": tmp_path / "audit.jsonl",
    }


def _audit_records(stores):
    lines = stores["audit_path"].read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_request_creates_pending_record_and_audit_entry(stores):
    record = request("retire", "Z_OLD_REPORT", **stores)
    assert record["status"] == PENDING
    assert record["kind"] == "retire"
    assert record["subject"] == "Z_OLD_REPORT"
    assert get(record["id"], stores["path"])["status"] == PENDING
    (entry,) = _audit_records(stores)
    assert entry["approval_state"] == "pending"
    assert entry["tool"] == "approval.request"


def test_identical_pending_request_is_not_duplicated(stores):
    first = request("retire", "Z_OLD", **stores)
    second = request("retire", "Z_OLD", **stores)
    assert second["id"] == first["id"]
    assert len(json.loads(stores["path"].read_text(encoding="utf-8"))) == 1
    assert _audit_records(stores)[-1]["tool"] == "approval.request_duplicate"


def test_record_classification_twice_gives_one_pending_request(stores):
    first = record_classification({"name": "Z_OLD", "label": "retire"}, **stores)
    second = record_classification({"name": "Z_OLD", "label": "retire"}, **stores)
    assert first == second
    assert len(list_pending(stores["path"])) == 1


def test_new_request_allowed_after_previous_was_decided(stores):
    first = request("retire", "Z_OLD", **stores)
    reject(first["id"], "Lead Architect", "Needs more evidence", **stores)
    second = request("retire", "Z_OLD", **stores)
    assert second["id"] != first["id"]
    assert second["status"] == PENDING


def test_different_plan_hash_is_not_a_duplicate(stores):
    first = request("write_plan", "out/plan.md", plan_digest="aaa", **stores)
    second = request("write_plan", "out/plan.md", plan_digest="bbb", **stores)
    assert first["id"] != second["id"]


def test_request_rejects_unknown_kind(stores):
    with pytest.raises(ValueError, match="kind"):
        request("delete", "Z_X", **stores)


def test_record_classification_adds_pending_only_for_retire(stores):
    keep_id = record_classification({"name": "Z_A", "label": "keep"}, **stores)
    adapt_id = record_classification({"name": "Z_B", "label": "adapt"}, **stores)
    retire_id = record_classification({"name": "Z_C", "label": "retire"}, **stores)
    assert keep_id is None and adapt_id is None
    assert get(retire_id, stores["path"])["status"] == PENDING
    assert get(retire_id, stores["path"])["subject"] == "Z_C"


def test_approve_sets_status_and_approver(stores):
    record = request("retire", "Z_OLD", **stores)
    approved = approve(record["id"], "Lead Architect", **stores)
    assert approved["status"] == APPROVED
    assert approved["approver"] == "Lead Architect"
    assert approved["decided_at"] is not None
    assert get(record["id"], stores["path"])["status"] == APPROVED


def test_approver_name_is_not_redacted_in_audit(stores):
    # "Asha Keyes" contains "key", which is a redacted key name elsewhere.
    # Here it is a value under the "approver" key and must be logged as-is.
    record = request("retire", "Z_OLD", **stores)
    approve(record["id"], "Asha Keyes", **stores)
    decision = _audit_records(stores)[-1]
    assert decision["input_summary"]["approver"] == "Asha Keyes"
    assert "[REDACTED]" not in json.dumps(decision)


def test_reject_sets_status_approver_and_reason(stores):
    record = request("write_plan", "out/plan.md", **stores)
    rejected = reject(record["id"], "Lead Architect", "Scope not agreed", **stores)
    assert rejected["status"] == REJECTED
    assert rejected["approver"] == "Lead Architect"
    assert rejected["reason"] == "Scope not agreed"
    entry = _audit_records(stores)[-1]
    assert entry["input_summary"]["approver"] == "Lead Architect"
    assert entry["input_summary"]["reason"] == "Scope not agreed"
    assert entry["approval_state"] == "rejected"


def test_reject_requires_reason(stores):
    record = request("retire", "Z_OLD", **stores)
    with pytest.raises(ValueError, match="reason"):
        reject(record["id"], "Lead Architect", "   ", **stores)


def test_approve_requires_approver(stores):
    record = request("retire", "Z_OLD", **stores)
    with pytest.raises(ValueError, match="approver"):
        approve(record["id"], "", **stores)


def test_decided_request_cannot_be_decided_again(stores):
    record = request("retire", "Z_OLD", **stores)
    approve(record["id"], "Lead Architect", **stores)
    with pytest.raises(ApprovalError, match="already APPROVED"):
        reject(record["id"], "Lead Architect", "changed mind", **stores)
    assert get(record["id"], stores["path"])["status"] == APPROVED


def test_require_approved_blocks_pending(stores):
    record = request("retire", "Z_OLD", **stores)
    with pytest.raises(ApprovalError, match="PENDING"):
        require_approved(record["id"], "retire", "Z_OLD", **stores)


def test_require_approved_passes_when_approved(stores):
    record = request("retire", "Z_OLD", **stores)
    approve(record["id"], "Lead Architect", **stores)
    require_approved(record["id"], "retire", "Z_OLD", **stores)


def test_require_approved_blocks_mismatched_subject(stores):
    record = request("retire", "Z_OLD", **stores)
    approve(record["id"], "Lead Architect", **stores)
    with pytest.raises(ApprovalError, match="does not match"):
        require_approved(record["id"], "retire", "Z_OTHER", **stores)


def test_require_approved_blocks_unknown_id_and_logs_refusal(stores):
    with pytest.raises(ApprovalError):
        require_approved("nope", "retire", "Z_OLD", **stores)
    refusal = _audit_records(stores)[-1]
    assert refusal["decision"] == "refused"


def test_require_approved_blocks_missing_id(stores):
    with pytest.raises(ApprovalError, match="no approval id"):
        require_approved(None, "retire", "Z_OLD", **stores)


def test_plan_hash_is_stable_and_sensitive_to_changes():
    items = [{"name": "Z_A", "label": "keep", "reason": "ok"}]
    assert plan_hash(items, "out/plan.md") == plan_hash(items, "out/plan.md")
    assert plan_hash(items, "out/plan.md") != plan_hash(items, "out/other.md")
    changed = [{"name": "Z_A", "label": "adapt", "reason": "ok"}]
    assert plan_hash(items, "out/plan.md") != plan_hash(changed, "out/plan.md")


def test_store_is_a_json_list_that_survives_reload(stores):
    record = request("retire", "Z_OLD", **stores)
    stored = json.loads(stores["path"].read_text(encoding="utf-8"))
    assert isinstance(stored, list)
    assert stored[0]["id"] == record["id"]
