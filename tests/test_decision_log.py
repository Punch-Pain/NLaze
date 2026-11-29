"""TDD for §9.6: per-user decision log."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nlaze import decision_log
from nlaze.daemon import HarnessEngine
from nlaze.policy import Policy
from nlaze.usage import Store


def test_record_writes_no_command_text(tmp_path):
    p = tmp_path / "log"
    decision_log.record(input_hash="abc123", lane="auto", reason="direct serve",
                        confidence=0.99, source="direct_serve", elapsed_us=120,
                        path=p)
    entry = json.loads(p.read_text().splitlines()[0])
    assert entry["event"] == "decision"
    assert entry["input_hash"] == "abc123"
    assert entry["lane"] == "auto"
    assert entry["confidence"] == 0.99
    assert entry["elapsed_us"] == 120
    # no raw command text anywhere in the log
    assert "gti status" not in p.read_text()


def test_read_skips_malformed_lines(tmp_path):
    p = tmp_path / "log"
    p.write_text('{"ok": 1}\nnot json\n{"ok": 2}\n')
    assert len(decision_log.read(path=p)) == 2


def test_read_missing_file_is_empty(tmp_path):
    assert decision_log.read(path=tmp_path / "nope") == []


def test_engine_logs_every_postexec_decision(tmp_path, monkeypatch):
    p = tmp_path / "state" / "nlaze" / "log"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    eng = HarnessEngine(store=Store(tmp_path / "u.sqlite"),
                        policy=Policy(tmp_path / "p.sqlite"))
    eng.handle_request({"op": "postexec", "cmd": "gti status", "status": 1})
    eng.handle_request({"op": "postexec", "cmd": "grep foo .", "status": 1})
    rows = [r for r in decision_log.read(path=p) if r.get("event") == "decision"]
    assert len(rows) == 2
    assert all("input_hash" in r and "lane" in r for r in rows)
    assert p.exists()


def test_feedback_is_logged(tmp_path, monkeypatch):
    p = tmp_path / "state" / "nlaze" / "log"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    eng = HarnessEngine(store=Store(tmp_path / "u.sqlite"),
                        policy=Policy(tmp_path / "p.sqlite"))
    eng.handle_request({"op": "feedback", "input": "x", "correction": "y",
                        "accepted": True})
    assert any(r.get("event") == "decision" for r in decision_log.read(path=p))


def test_ping_is_not_logged(tmp_path, monkeypatch):
    p = tmp_path / "state" / "nlaze" / "log"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    eng = HarnessEngine(store=Store(tmp_path / "u.sqlite"),
                        policy=Policy(tmp_path / "p.sqlite"))
    eng.handle_request({"op": "ping"})
    assert not p.exists()
