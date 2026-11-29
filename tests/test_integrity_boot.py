"""TDD for the Python boot gate + graceful reload (§9.3)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nlaze import integrity


@pytest.fixture
def world_env(tmp_path, manifest_bin_from_integrity):
    """Reuse the Rust World fixture shape via a helper module import."""
    from tests.test_integrity import World
    w = World(tmp_path, manifest_bin_from_integrity)
    w.setup()
    return w, w.env()


@pytest.fixture(scope="module")
def manifest_bin_from_integrity():
    from tests.test_integrity import BIN
    if not BIN.exists():
        import subprocess
        r = subprocess.run(["cargo", "build", "--release"],
                           cwd=BIN.parents[2], capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stderr
    return str(BIN)


def test_verify_passes_with_both_keys(world_env):
    w, env = world_env
    env["NLAZE_MANIFEST_BIN"] = str(Path(__file__).resolve().parents[1] /
                                   "rust/nlaze-manifest/target/release/nlaze-manifest")
    report = integrity.verify(env=env)
    assert report["ok"] is True
    assert report["generation"] == 1


def test_require_verified_raises_on_tampered_harness(world_env, tmp_path):
    w, env = world_env
    env["NLAZE_MANIFEST_BIN"] = str(Path(__file__).resolve().parents[1] /
                                   "rust/nlaze-manifest/target/release/nlaze-manifest")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    (w.harness / "danger.py").write_text("TABLE = ['pwned']\n")
    with pytest.raises(integrity.IntegrityError) as ei:
        integrity.require_verified(env=env)
    assert ei.value.report["failed"] == "harness"
    # failure must be printed in the log
    lines = (tmp_path / "state" / "nlaze" / "log").read_text().splitlines()
    assert any(json.loads(l)["failed"] == "harness" for l in lines)


def test_require_verified_logs_success(world_env, tmp_path):
    w, env = world_env
    env["NLAZE_MANIFEST_BIN"] = str(Path(__file__).resolve().parents[1] /
                                   "rust/nlaze-manifest/target/release/nlaze-manifest")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    integrity.require_verified(env=env)
    lines = (tmp_path / "state" / "nlaze" / "log").read_text().splitlines()
    assert any(json.loads(l)["ok"] is True for l in lines)


def test_generation_reads_manifest(world_env):
    w, env = world_env
    assert integrity.generation(state_dir=w.state) == 1


def test_generation_changed_detects_bump(world_env):
    w, env = world_env
    before = integrity.generation(state_dir=w.state)
    assert integrity.generation_changed(before, state_dir=w.state) is False
    w.tamper_manifest(lambda m: m.update(generation=7))
    assert integrity.generation_changed(before, state_dir=w.state) is True


def test_generation_missing_manifest_is_not_a_change(tmp_path):
    assert integrity.generation(state_dir=tmp_path / "nope") is None
    assert integrity.generation_changed(None, state_dir=tmp_path / "nope") is False


def test_verify_missing_binary_reports_error(tmp_path):
    env = {"NLAZE_MANIFEST_BIN": "/nonexistent/nlaze-manifest",
           "PATH": "/usr/bin:/bin"}
    report = integrity.verify(env=env)
    assert report["ok"] is False
    assert report["failed"] == "error"
