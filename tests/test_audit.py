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
