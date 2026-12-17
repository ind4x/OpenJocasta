from jocasta.server import jocasta_brain


def test_self_coding_is_off_unless_opted_in(monkeypatch):
    monkeypatch.delenv("JOCASTA_SELF_DEV", raising=False)
    said = jocasta_brain._run_tool_raw(
        "t", "self_dev", {"action": "start", "request": "x"}
    )
    assert "switched off" in said
