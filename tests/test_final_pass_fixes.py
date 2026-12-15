"""TDD for the defects found by the final sandbox pass (pass 4)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nlaze.candidates import retrieve_candidates
from nlaze import cli


# --- B5: the index must not rewrite a head that already resolves ------------

def test_index_does_not_rewrite_a_resolving_head():
    """`opencode --remove-databse` must not become `opencode2 --remove-databse`."""
    import shutil
    if shutil.which("opencode") is None:
        pytest.skip("opencode not installed in this environment")
    cmds = [c.cmd for c in retrieve_candidates("opencode --remove-databse", use_zoxide=False)]
    assert not any(c.startswith("opencode2 ") for c in cmds), cmds


def test_index_does_not_pad_a_resolving_head_with_siblings():
    """`grep -r foo .` must not pick up egrep/fgrep/pgrep/zgrep."""
    import shutil
    if shutil.which("grep") is None:
        pytest.skip("grep not installed")
    cmds = [c.cmd for c in retrieve_candidates("grep -r foo .", use_zoxide=False)]
    assert not any(c.split()[0] in {"egrep", "fgrep", "pgrep", "zgrep"} for c in cmds), cmds


def test_index_still_repairs_an_unknown_head():
    """`opncode` (head does not resolve) must still be repaired to `opencode`."""
    import shutil
    if shutil.which("opencode") is None:
        pytest.skip("opencode not installed")
    cmds = [c.cmd for c in retrieve_candidates("opncode --remove-database", use_zoxide=False)]
    assert any(c.startswith("opencode ") for c in cmds), cmds


# --- B7: feedback entries are labelled, not "?" -----------------------------

def test_feedback_log_lane_is_feedback(tmp_path, monkeypatch):
    from nlaze import decision_log
    from nlaze.daemon import HarnessEngine
    from nlaze.policy import Policy
    from nlaze.usage import Store
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    eng = HarnessEngine(store=Store(tmp_path / "u.sqlite"),
                        policy=Policy(tmp_path / "p.sqlite"))
    eng.handle_request({"op": "feedback", "input": "x", "correction": "y", "accepted": True})
    rows = [r for r in decision_log.read() if r.get("event") == "decision"]
    assert rows and rows[-1]["lane"] == "feedback"
    assert rows[-1]["source"] == "feedback"


# --- B3: the Python local fallback must pass the integrity gate -------------

def test_cli_fallback_refuses_on_integrity_failure(tmp_path, monkeypatch, capsys):
    """With no daemon and a failing gate, `hook-postexec` must not serve."""
    monkeypatch.setenv("NLAZE_SOCKET_PATH", str(tmp_path / "none.sock"))
    monkeypatch.setenv("NLAZE_MANIFEST_BIN", "/nonexistent/nlaze-manifest")
    monkeypatch.setattr(sys, "argv", ["nlaze", "--json", "hook-postexec",
                                      "--status", "1", "--", "gti status"])
    rc = cli.main()
    assert rc == 3
    assert "git status" not in capsys.readouterr().out


# --- B2/B8: distinct exit code + socket cleanup on failed reload ------------

def test_failed_reload_stops_with_distinct_signal(tmp_path, monkeypatch, capsys):
    from nlaze.daemon import DaemonServer, HarnessEngine
    from nlaze.policy import Policy
    from nlaze.usage import Store
    eng = HarnessEngine(store=Store(tmp_path / "u.sqlite"),
                        policy=Policy(tmp_path / "p.sqlite"))
    srv = DaemonServer(tmp_path / "d.sock", eng)
    eng.manifest_changed = lambda: True
    monkeypatch.setattr("nlaze.integrity.verify",
                        lambda **kw: {"ok": False, "failed": "harness",
                                      "detail": "changed: danger.py"})
    assert srv._maybe_reload() is False
    assert srv._integrity_failed is True
    assert srv._stop.is_set() is True
    assert not (tmp_path / "d.sock").exists()   # socket unlinked -> client silence
    assert "FAILED verification" in capsys.readouterr().err


def test_init_unit_pins_paths_and_prevents_restart_on_integrity(tmp_path, monkeypatch):
    import sys as _sys
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(_sys, "argv", ["nlaze", "init"])
    assert cli.main() == 0
    unit = (tmp_path / "cfg" / "systemd" / "user" / "nlaze.service").read_text()
    assert "RestartPreventExitStatus=3" in unit
    assert "NLAZE_HARNESS_ROOT=/usr/lib/nlaze/nlaze" in unit
    assert "NLAZE_STATE_DIR=/var/lib/nlaze" in unit


# --- daemon lifecycle (verification list item: doctor --fix / init --enable) -

def test_doctor_fix_removes_stale_socket(tmp_path, monkeypatch, capsys):
    import sys as _sys
    run_dir = tmp_path / "run" / "nlaze"
    run_dir.mkdir(parents=True)
    sock = run_dir / "daemon.sock"
    sock.write_text("")  # stale: file exists, nothing listening
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(_sys, "argv", ["nlaze", "doctor", "--fix"])
    assert cli.main() == 0
    assert not sock.exists()
    assert "removed stale socket" in capsys.readouterr().out


def test_init_enable_invokes_systemctl(tmp_path, monkeypatch, capsys):
    import sys as _sys
    calls = []

    class R:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(_sys, "argv", ["nlaze", "init", "--enable"])
    assert cli.main() == 0
    assert any(c[:3] == ["systemctl", "--user", "daemon-reload"] for c in calls)
    assert any("enable" in c for c in calls)
    assert "enabled and started" in capsys.readouterr().out
