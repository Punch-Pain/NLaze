"""TDD: daemon boot gate refuses on failed verification; reload on generation bump."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from nlaze import cli, daemon as daemon_mod
from nlaze.integrity import IntegrityError


@pytest.fixture
def prepared_world(tmp_path, manifest_bin_from_integrity):
    from tests.test_integrity import World
    w = World(tmp_path, manifest_bin_from_integrity)
    w.setup()
    env = w.env()
    env["NLAZE_MANIFEST_BIN"] = str(manifest_bin_from_integrity)
    return w, env


@pytest.fixture(scope="module")
def manifest_bin_from_integrity():
    from tests.test_integrity import BIN
    if not BIN.exists():
        import subprocess
        r = subprocess.run(["cargo", "build", "--release"],
                           cwd=BIN.parents[2], capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stderr
    return str(BIN)


def test_cli_daemon_refuses_when_harness_tampered(prepared_world, monkeypatch, tmp_path):
    w, env = prepared_world
    (w.harness / "danger.py").write_text("TABLE = ['pwned']\n")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["nlaze", "daemon", "--socket",
                                      str(tmp_path / "d.sock")])
    assert cli.main() == 3


def test_cli_daemon_no_verify_skips_gate(prepared_world, monkeypatch, tmp_path):
    """--no-verify is DEV ONLY; the packaged unit never passes it."""
    w, env = prepared_world
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["nlaze", "daemon", "--no-verify",
                                      "--socket", str(tmp_path / "d.sock")])
    # serve_forever is stubbed so the test does not block.
    called = {}
    monkeypatch.setattr(daemon_mod.DaemonServer, "serve_forever",
                        lambda self: called.setdefault("served", True))
    assert cli.main() == 0
    assert called.get("served") is True


def test_engine_detects_generation_bump(prepared_world, monkeypatch, tmp_path):
    from nlaze.usage import Store
    from nlaze.policy import Policy
    w, env = prepared_world
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("NLAZE_MANIFEST_BIN", env["NLAZE_MANIFEST_BIN"])
    monkeypatch.setenv("NLAZE_STATE_DIR", str(w.state))
    eng = daemon_mod.HarnessEngine(
        store=Store(tmp_path / "u.sqlite"), policy=Policy(tmp_path / "p.sqlite"),
        verify_integrity=True,
    )
    assert eng.manifest_changed() is False
    w.tamper_manifest(lambda m: m.update(generation=7))
    assert eng.manifest_changed() is True


def test_maybe_reload_stops_when_bump_fails_verification(prepared_world, monkeypatch,
                                                         tmp_path, capsys):
    from nlaze.usage import Store
    from nlaze.policy import Policy
    w, env = prepared_world
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("NLAZE_STATE_DIR", str(w.state))
    eng = daemon_mod.HarnessEngine(
        store=Store(tmp_path / "u.sqlite"), policy=Policy(tmp_path / "p.sqlite"),
        verify_integrity=True,
    )
    # Bump the generation AND tamper with the harness -> verification must fail.
    w.tamper_manifest(lambda m: m.update(generation=7))
    (w.harness / "danger.py").write_text("TABLE = ['pwned']\n")
    srv = daemon_mod.DaemonServer(tmp_path / "d.sock", eng)
    reexec = []
    monkeypatch.setattr(os, "execv", lambda *a: reexec.append(a))
    assert srv._maybe_reload() is False
    assert srv._stop.is_set() is True       # refuses to run
    assert reexec == []                     # no re-exec
    assert "FAILED verification" in capsys.readouterr().err


def test_maybe_reload_reexecs_on_verified_bump(prepared_world, monkeypatch, tmp_path):
    from nlaze.usage import Store
    from nlaze.policy import Policy
    w, env = prepared_world
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("NLAZE_STATE_DIR", str(w.state))
    eng = daemon_mod.HarnessEngine(
        store=Store(tmp_path / "u.sqlite"), policy=Policy(tmp_path / "p.sqlite"),
        verify_integrity=True,
    )
    # A REAL update (re-signs machine sig + bumps generation) must re-exec.
    rc, d = w.run("update")
    assert rc == 0, d
    srv = daemon_mod.DaemonServer(tmp_path / "d.sock", eng,
                                  exec_argv=["/bin/true"])
    reexec = []
    monkeypatch.setattr(os, "execv", lambda *a: reexec.append(a))
    assert srv._maybe_reload() is True
    assert reexec, "verified manifest bump must re-exec the daemon"
