import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src import approval

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "app.py")


@pytest.fixture
def env(tmp_path, monkeypatch):
    paths = {
        "approvals": tmp_path / "approvals.json",
        "audit": tmp_path / "audit.jsonl",
        "plan": tmp_path / "out" / "plan.md",
    }
    monkeypatch.setenv("MIGRATION_APPROVALS", str(paths["approvals"]))
    monkeypatch.setenv("MIGRATION_AUDIT", str(paths["audit"]))
    monkeypatch.setenv("MIGRATION_PLAN", str(paths["plan"]))
    monkeypatch.setenv("MIGRATION_APPROVER", "Lead Architect")
    monkeypatch.setenv("MIGRATION_APPROVER_PIN", "2468")
    return paths


def _app():
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    return at


def _button(at, label):
    return next(b for b in at.button if b.label == label)


def _retire_ids(env):
    records = json.loads(env["approvals"].read_text(encoding="utf-8"))
    return [r["id"] for r in records if r["kind"] == "retire"]


def _sign_in(at, name="Lead Architect", pin="2468"):
    at.text_input(key="approver").input(name).run()
    at.text_input(key="approver_pin").input(pin).run()
    return at


def _run_agent(at):
    _button(at, "Run agent").click().run()
    return at


def test_app_starts_without_errors(env):
    at = _app()
    assert not at.exception
    assert at.text_input(key="approver") is not None


def test_run_agent_shows_results_and_pending_retires(env):
    at = _run_agent(_app())
    assert not at.exception
    results_table = at.dataframe[0].value
    assert len(results_table) == 12
    assert len(_retire_ids(env)) == 2
    approve_buttons = [b for b in at.button if b.label == "Approve"]
    assert len(approve_buttons) == 2


def test_approve_without_approver_is_refused(env):
    at = _run_agent(_app())
    retire_id = _retire_ids(env)[0]
    at.button(key=f"approve_{retire_id}").click().run()
    assert any("approver name" in e.value for e in at.error)
    records = json.loads(env["approvals"].read_text(encoding="utf-8"))
    assert all(r["status"] == "PENDING" for r in records)


def test_approve_with_approver_records_decision(env):
    at = _run_agent(_app())
    _sign_in(at)
    retire_id = _retire_ids(env)[0]
    at.button(key=f"approve_{retire_id}").click().run()
    record = approval.get(retire_id, env["approvals"])
    assert record["status"] == "APPROVED"
    assert record["approver"] == "Lead Architect"


def test_reject_without_reason_is_refused(env):
    at = _run_agent(_app())
    _sign_in(at)
    retire_id = _retire_ids(env)[0]
    at.button(key=f"reject_{retire_id}").click().run()
    assert any("reason" in e.value for e in at.error)
    assert approval.get(retire_id, env["approvals"])["status"] == "PENDING"


def test_write_plan_refuses_until_plan_approved(env):
    at = _run_agent(_app())
    _sign_in(at)
    assert _button(at, "Write plan").disabled

    for retire_id in _retire_ids(env):
        at.button(key=f"approve_{retire_id}").click().run()
    _button(at, "Request plan approval").click().run()
    assert not _button(at, "Write plan").disabled
    _button(at, "Write plan").click().run()

    assert any("Plan not written" in e.value for e in at.error)
    assert not env["plan"].exists()


def test_plan_written_after_all_approvals_and_downloadable(env):
    at = _run_agent(_app())
    _sign_in(at)
    for retire_id in _retire_ids(env):
        at.button(key=f"approve_{retire_id}").click().run()

    _button(at, "Request plan approval").click().run()
    _button(at, "Approve plan").click().run()
    assert approval.get(at.session_state["plan_id"], env["approvals"])["status"] == "APPROVED"

    _button(at, "Write plan").click().run()
    assert env["plan"].exists()
    assert "Migration Plan" in env["plan"].read_text(encoding="utf-8")
    assert any(b.label == "Download plan" for b in at.get("download_button"))


def test_audit_table_shows_last_20_newest_first(env):
    at = _run_agent(_app())
    assert not at.exception
    lines = env["audit"].read_text(encoding="utf-8").splitlines()
    assert len(lines) > 20

    audit_table = at.dataframe[-1].value
    assert len(audit_table) == 20
    assert list(audit_table.columns) == [
        "time", "step", "tool", "object", "decision", "approval_state", "approver",
    ]
    newest = json.loads(lines[-1])
    assert audit_table.iloc[0]["tool"] == newest["tool"]
    assert audit_table.iloc[0]["time"] == newest["timestamp"]


def test_audit_raw_json_is_in_expander_and_matches_table(env):
    at = _run_agent(_app())
    assert not at.exception
    (raw,) = [c for c in at.code]
    shown = raw.value.splitlines()
    assert len(shown) == 20
    assert json.loads(shown[0])["tool"] == json.loads(env["audit"].read_text(encoding="utf-8").splitlines()[-1])["tool"]


def test_reset_demo_clears_store_audit_and_plan(env):
    at = _run_agent(_app())
    _sign_in(at)
    for retire_id in _retire_ids(env):
        at.button(key=f"approve_{retire_id}").click().run()
    _button(at, "Request plan approval").click().run()
    _button(at, "Approve plan").click().run()
    _button(at, "Write plan").click().run()
    assert env["approvals"].exists() and env["audit"].exists() and env["plan"].exists()

    _button(at, "Reset demo").click().run()
    assert not env["approvals"].exists()
    assert not env["audit"].exists()
    assert not env["plan"].exists()
    assert "plan_bytes" not in at.session_state


def test_plan_requires_all_retires_decided(env):
    at = _run_agent(_app())
    _button(at, "Request plan approval").click().run()
    assert any("still PENDING" in e.value for e in at.error)
    assert "plan_id" not in at.session_state


def test_approve_one_reject_one_then_plan_writes_with_review_section(env):
    at = _run_agent(_app())
    _sign_in(at)
    first, second = _retire_ids(env)
    at.button(key=f"approve_{first}").click().run()
    at.text_input(key=f"reason_{second}").input("Still needed for the audit trail").run()
    at.button(key=f"reject_{second}").click().run()
    assert approval.get(first, env["approvals"])["status"] == "APPROVED"
    assert approval.get(second, env["approvals"])["status"] == "REJECTED"

    _button(at, "Request plan approval").click().run()
    assert not at.error
    _button(at, "Approve plan").click().run()
    _button(at, "Write plan").click().run()

    assert not any("Plan not written" in e.value for e in at.error)
    text = env["plan"].read_text(encoding="utf-8")
    assert "## Retire rejected - keep for review" in text
    review = text.split("## Retire rejected - keep for review")[1]
    assert "Still needed for the audit trail" in review


def test_other_person_cannot_approve(env):
    at = _run_agent(_app())
    _sign_in(at, name="Nijayithi Nikhith", pin="2468")
    retire_id = _retire_ids(env)[0]
    at.button(key=f"approve_{retire_id}").click().run()
    assert any("Not allowed" in e.value for e in at.error)
    assert approval.get(retire_id, env["approvals"])["status"] == "PENDING"


def test_wrong_pin_cannot_approve(env):
    at = _run_agent(_app())
    _sign_in(at, pin="0000")
    retire_id = _retire_ids(env)[0]
    at.button(key=f"approve_{retire_id}").click().run()
    assert any("Not allowed" in e.value for e in at.error)
    assert approval.get(retire_id, env["approvals"])["status"] == "PENDING"


def test_no_approver_configured_blocks_everyone(env, monkeypatch, tmp_path):
    monkeypatch.delenv("MIGRATION_APPROVER")
    monkeypatch.delenv("MIGRATION_APPROVER_PIN")
    monkeypatch.setattr(approval, "APPROVER_CONFIG_PATH", tmp_path / "none.json")
    with pytest.raises(approval.ApprovalError, match="no approver is configured"):
        approval.verify_approver("Lead Architect", "2468", audit_path=tmp_path / "a.jsonl")
