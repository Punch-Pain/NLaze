"""TDD for §9.3: root integrity manifest, dual Ed25519 keys (AND logic).

Both keys must verify; either failing => daemon refuses to run + logged.
Harness code re-hashed at every boot; weights hashed once at update only.
All state lives in tmp dirs via env overrides — never /usr or /var.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "rust" / "nlaze-manifest" / "target" / "release" / "nlaze-manifest"


@pytest.fixture(scope="module")
def manifest_bin():
    if not BIN.exists():
        r = subprocess.run(
            ["cargo", "build", "--release"],
            cwd=ROOT / "rust" / "nlaze-manifest", capture_output=True,
            text=True, timeout=300,
        )
        assert r.returncode == 0, f"cargo build failed:\n{r.stdout}\n{r.stderr}"
    return str(BIN)


class World:
    """A fake installed NLaze: harness dir, weights, state dir, release keys."""

    def __init__(self, tmp: Path, binary: str):
        self.tmp = tmp
        self.binary = binary
        self.harness = tmp / "usr" / "lib" / "nlaze" / "nlaze"
        self.weights = tmp / "usr" / "lib" / "nlaze" / "models" / "model.safetensors"
        self.state = tmp / "var" / "lib" / "nlaze"
        self.upstream_pub = tmp / "usr" / "lib" / "nlaze" / "upstream.pub"
        self.release_sig = tmp / "usr" / "lib" / "nlaze" / "release.sig"
        self.harness.mkdir(parents=True)
        self.weights.parent.mkdir(parents=True)
        (self.harness / "danger.py").write_text("TABLE = []\n")
        (self.harness / "lanes.py").write_text("class Lane: pass\n")
        (self.harness / "fish").mkdir()
        (self.harness / "fish" / "nlaze.fish").write_text("function hook\nend\n")
        self.weights.write_bytes(b"fake-weights-" * 100)

    def env(self) -> dict:
        return {
            **os.environ,
            "NLAZE_HARNESS_ROOT": str(self.harness),
            "NLAZE_WEIGHTS": str(self.weights),
            "NLAZE_STATE_DIR": str(self.state),
            "NLAZE_UPSTREAM_PUB": str(self.upstream_pub),
            "NLAZE_RELEASE_SIG": str(self.release_sig),
        }

    def run(self, *args: str) -> tuple[int, dict]:
        r = subprocess.run([self.binary, *args], env={**self.env(), "NLAZE_RELEASE": "1"},
                           capture_output=True, text=True, timeout=10)
        try:
            data = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            data = {"raw": r.stdout, "err": r.stderr}
        return r.returncode, data

    def tamper_manifest(self, fn):
        """Simulate a ROOT-level tamper (the manifest is 0444 for normal users)."""
        p = self.state / "manifest.json"
        os.chmod(p, 0o644)
        m = json.loads(p.read_text())
        fn(m)
        p.write_text(json.dumps(m))
        os.chmod(p, 0o444)

    def setup(self):
        # 1. release-time keys (upstream private key never ships)
        key_dir = self.tmp / "release-keys"
        rc, d = self.run("gen-keys", "--dir", str(key_dir), "--upstream", "1")
        assert rc == 0, d
        upstream_key = key_dir / "upstream.key"
        # 2. release signature over harness + weights digests
        rc, d = self.run("sign-release", "--key", str(upstream_key),
                         "--out", str(self.release_sig))
        assert rc == 0, d
        assert self.upstream_pub.exists()
        # 3. install/update: machine key + manifest
        rc, d = self.run("update")
        assert rc == 0, d
        return key_dir


@pytest.fixture
def world(tmp_path, manifest_bin):
    w = World(tmp_path, manifest_bin)
    w.setup()
    return w


def test_verify_passes_with_both_keys(world):
    rc, d = world.run("verify")
    assert rc == 0, d
    assert d["ok"] is True
    assert d["harness_files"] == 3
    assert d["generation"] == 1


def test_tampered_harness_file_refuses(world):
    (world.harness / "danger.py").write_text("TABLE = ['pwned']\n")
    rc, d = world.run("verify")
    assert rc == 1
    assert d["ok"] is False
    assert d["failed"] == "harness"
    assert "danger.py" in d["detail"]


def test_added_harness_file_refuses(world):
    (world.harness / "evil.py").write_text("evil()\n")
    rc, d = world.run("verify")
    assert rc == 1
    assert d["failed"] == "harness"


def test_missing_upstream_signature_refuses(world):
    world.tamper_manifest(lambda m: m.update(upstream_sig="00" * 64))
    rc, d = world.run("verify")
    assert rc == 1
    assert d["ok"] is False
    assert d["failed"] == "upstream"


def test_forged_machine_signature_refuses(world):
    world.tamper_manifest(lambda m: m.update(machine_sig="00" * 64))
    rc, d = world.run("verify")
    assert rc == 1
    assert d["ok"] is False
    assert d["failed"] == "machine"


def test_modified_generation_without_resigning_refuses(world):
    world.tamper_manifest(lambda m: m.update(generation=999))
    rc, d = world.run("verify")
    assert rc == 1
    assert d["failed"] in ("machine", "upstream")


def test_update_bumps_generation_and_still_verifies(world):
    rc, d = world.run("update")
    assert rc == 0, d
    rc, d = world.run("verify")
    assert rc == 0
    assert d["generation"] == 2


def test_weights_not_rehashed_at_boot(world):
    """Tamper weights after update: boot verify does NOT re-hash them (by design)."""
    world.weights.write_bytes(b"tampered" * 100)
    rc, d = world.run("verify")
    # Signature is over the stored digest, not the live file -> still ok.
    assert rc == 0, d
    assert d["ok"] is True


def test_weights_tampered_before_update_caught(manifest_bin, tmp_path):
    """Update hashes weights once and checks the upstream signature over them."""
    w = World(tmp_path, manifest_bin)
    key_dir = tmp_path / "release-keys"
    rc, d = w.run("gen-keys", "--dir", str(key_dir), "--upstream", "1")
    assert rc == 0
    rc, d = w.run("sign-release", "--key", str(key_dir / "upstream.key"),
                  "--out", str(w.release_sig))
    assert rc == 0
    w.weights.write_bytes(b"different-weights" * 100)
    rc, d = w.run("update")
    assert rc == 1
    assert d["failed"] == "error"
    assert "UPSTREAM SIGNATURE INVALID" in d["detail"]


def test_missing_manifest_refuses(manifest_bin, tmp_path):
    w = World(tmp_path, manifest_bin)
    rc, d = w.run("verify")
    assert rc == 1
    assert d["ok"] is False
    assert d["failed"] == "manifest"
