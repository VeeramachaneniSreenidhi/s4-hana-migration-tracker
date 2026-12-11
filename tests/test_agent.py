import json
from pathlib import Path

from src.agent import ROOT, format_summary, main, run_pipeline

INVENTORY = ROOT / "data" / "custom_inventory.json"
RULES = ROOT / "data" / "simplification_rules.json"


def _run(tmp_path, inventory=INVENTORY):
    return run_pipeline(
        inventory_path=inventory,
        rules_path=RULES,
        approvals_path=tmp_path / "approvals.json",
        audit_path=tmp_path / "audit.jsonl",
    )


def _audit(tmp_path):
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_sample_run_processes_all_objects(tmp_path):
    summary = _run(tmp_path)
    assert len(summary["items"]) == 12
    assert summary["errors"] == []
    assert summary["label_counts"] == {"retire": 2, "adapt": 2, "keep": 8}


def test_every_retire_is_pending_and_nothing_else_is(tmp_path):
    summary = _run(tmp_path)
    retire_names = {i["name"] for i in summary["items"] if i["label"] == "retire"}
    pending_subjects = {r["subject"] for r in summary["pending"]}
    assert pending_subjects == retire_names
    for item in summary["items"]:
        if item["label"] == "retire":
            assert item["approval_id"] is not None
        else:
            assert item["approval_id"] is None


def test_each_object_gets_one_audit_entry_per_step(tmp_path):
    _run(tmp_path)
    steps = [entry["step"] for entry in _audit(tmp_path)]
    assert steps.count("load") == 1
    for name in ("match", "classify", "estimate", "gate"):
        assert steps.count(name) == 12


def test_retire_gate_entries_are_pending_in_audit(tmp_path):
    _run(tmp_path)
    gate = [e for e in _audit(tmp_path) if e["step"] == "gate"]
    pending = [e for e in gate if e["approval_state"] == "pending"]
    assert len(pending) == 2
    assert all(e["decision"] == "retire" for e in pending)


def test_rerun_does_not_duplicate_pending_requests(tmp_path):
    first = _run(tmp_path)
    second = _run(tmp_path)
    assert len(second["pending"]) == len(first["pending"]) == 2
    ids_first = {i["name"]: i["approval_id"] for i in first["items"]}
    ids_second = {i["name"]: i["approval_id"] for i in second["items"]}
    assert ids_first == ids_second


def test_bad_object_is_recorded_as_error_and_others_still_run(tmp_path):
    records = json.loads(INVENTORY.read_text(encoding="utf-8"))
    records[0]["complexity_score"] = -1
    bad = tmp_path / "inv.json"
    bad.write_text(json.dumps(records), encoding="utf-8")

    summary = _run(tmp_path, inventory=bad)
    assert len(summary["errors"]) == 1
    assert summary["errors"][0]["name"] == records[0]["name"]
    assert len(summary["items"]) == 11
    error_entries = [e for e in _audit(tmp_path) if e["step"] == "error"]
    assert len(error_entries) == 1


def test_summary_lists_counts_and_pending(tmp_path):
    text = format_summary(_run(tmp_path))
    assert "retire   2" in text
    assert "adapt    2" in text
    assert "keep     8" in text
    assert "Pending approvals: 2" in text


def test_cli_runs_with_custom_paths(tmp_path, capsys):
    code = main([
        "--inventory", str(INVENTORY),
        "--rules", str(RULES),
        "--approvals", str(tmp_path / "approvals.json"),
        "--audit", str(tmp_path / "audit.jsonl"),
    ])
    assert code == 0
    assert "Objects processed: 12" in capsys.readouterr().out
