import json
from datetime import datetime

import pytest

from src.audit import MAX_STRING_LENGTH, REDACTED, log_event, summarize


def _read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_log_event_writes_required_fields(tmp_path):
    path = tmp_path / "audit.jsonl"
    log_event(
        step=1,
        tool="load_inventory",
        input_summary={"inventory_path": "data/custom_inventory.json"},
        output_summary={"count": 12},
        decision=None,
        approval_state="not_required",
        path=path,
    )
    (record,) = _read_lines(path)
    assert set(record) == {
        "timestamp",
        "step",
        "tool",
        "input_summary",
        "output_summary",
        "decision",
        "approval_state",
    }
    assert record["step"] == 1
    assert record["tool"] == "load_inventory"
    assert record["output_summary"] == {"count": 12}
    assert record["approval_state"] == "not_required"


def test_timestamp_is_iso_utc(tmp_path):
    path = tmp_path / "audit.jsonl"
    log_event(1, "t", {}, {}, None, "not_required", path=path)
    (record,) = _read_lines(path)
    parsed = datetime.fromisoformat(record["timestamp"])
    assert parsed.utcoffset().total_seconds() == 0


def test_appends_without_overwriting(tmp_path):
    path = tmp_path / "audit.jsonl"
    log_event(1, "load_inventory", {}, {}, None, "not_required", path=path)
    log_event(2, "classify_object", {}, {}, "retire", "pending", path=path)
    records = _read_lines(path)
    assert [r["step"] for r in records] == [1, 2]
    assert records[1]["decision"] == "retire"


def test_secret_keys_are_redacted(tmp_path):
    path = tmp_path / "audit.jsonl"
    log_event(
        1,
        "load_inventory",
        {"api_key": "sk-live-123", "DB_PASSWORD": "hunter2", "path": "data/x.json"},
        {"Authorization": "Bearer abc"},
        None,
        "not_required",
        path=path,
    )
    raw = path.read_text(encoding="utf-8")
    assert "sk-live-123" not in raw
    assert "hunter2" not in raw
    assert "Bearer abc" not in raw
    (record,) = _read_lines(path)
    assert record["input_summary"]["api_key"] == REDACTED
    assert record["input_summary"]["path"] == "data/x.json"


def test_long_strings_are_truncated():
    result = summarize("x" * (MAX_STRING_LENGTH + 50))
    assert result.startswith("x" * MAX_STRING_LENGTH)
    assert "[250 chars]" in result


def test_lists_are_reduced_to_count():
    assert summarize([{"name": "Z_A"}, {"name": "Z_B"}]) == {"count": 2}


def test_invalid_approval_state_is_rejected(tmp_path):
    path = tmp_path / "audit.jsonl"
    with pytest.raises(ValueError, match="approval_state"):
        log_event(1, "write_plan", {}, {}, None, "maybe", path=path)
    assert not path.exists()


def test_read_recent_returns_last_n_newest_first(tmp_path):
    from src.audit import read_recent

    path = tmp_path / "audit.jsonl"
    for i in range(25):
        log_event(i, "t", {"name": f"Z_{i}"}, {}, None, "not_required", path=path)
    recent = read_recent(path, limit=20)
    assert len(recent) == 20
    assert [r["step"] for r in recent][:2] == [24, 23]
    assert recent[-1]["step"] == 5


def test_read_recent_handles_missing_file_and_bad_lines(tmp_path):
    from src.audit import read_recent

    assert read_recent(tmp_path / "nope.jsonl") == []
    path = tmp_path / "audit.jsonl"
    log_event(1, "t", {}, {}, None, "not_required", path=path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    assert len(read_recent(path)) == 1


def test_table_row_picks_object_and_approver():
    from src.audit import table_row

    approval_row = table_row({
        "timestamp": "2026-12-11T10:00:00+00:00",
        "step": "approval",
        "tool": "approval.approve",
        "input_summary": {"subject": "Z_OLD", "approver": "Asha Keyes"},
        "decision": "retire",
        "approval_state": "approved",
    })
    assert approval_row["object"] == "Z_OLD"
    assert approval_row["approver"] == "Asha Keyes"
    assert approval_row["decision"] == "retire"

    load_row = table_row({
        "timestamp": "t", "step": "load", "tool": "load_inventory",
        "input_summary": {"inventory_path": "x"}, "decision": None,
        "approval_state": "not_required",
    })
    assert load_row["object"] == "-"
    assert load_row["approver"] == "-"
    assert load_row["decision"] == "-"
