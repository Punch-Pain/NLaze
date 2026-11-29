"""Regression tests for the 2026-11-29 sandbox audit fixes.

Each test corresponds to a finding in docs/harness-test-2026-11-29.md.
"""
import pytest

from nlaze.candidates import retrieve_candidates
from nlaze.danger import HIGH, classify
from nlaze.policy import Policy
from nlaze.verifier import valid_as_typed


# --- 1. filler leak (report §9.1) -------------------------------------------

def test_unknown_head_returns_no_candidates():
    """kubectl log has no real candidate -> must NOT be padded with allowlisted fillers."""
    assert retrieve_candidates("kubectl log", use_zoxide=False) == []


def test_fillers_still_pad_real_candidates():
    scored = retrieve_candidates("gti status", use_zoxide=False)
    assert any(c.cmd == "git status" for c in scored)
    assert len(scored) == 7


# --- 2. allowlist remove must persist (report §9.3) -------------------------

def test_allowlist_remove_persists_across_reopen(tmp_path):
    p = Policy(tmp_path / "policy.sqlite")
    assert p.is_allowlisted("find", "*")
    p.remove_allow_head("find")
    assert not p.is_allowlisted("find", "*")
    q = Policy(tmp_path / "policy.sqlite")
    assert not q.is_allowlisted("find", "*"), "seed must not resurrect removed heads"


def test_seeding_is_idempotent(tmp_path):
    p = Policy(tmp_path / "p.sqlite")
    n1 = len(p.list_allow()[0])
    q = Policy(tmp_path / "p.sqlite")
    assert len(q.list_allow()[0]) == n1


# --- 3. danger-table gaps (report §5) ---------------------------------------

@pytest.mark.parametrize("cmd", [
    "rm -rf .",
    "rm -rf ..",
    "mv /etc /tmp/etc",
    "truncate -s 0 /etc/passwd",
    "chmod 000 /etc/passwd",
    "dd if=/dev/zero of=/dev/disk/by-id/usb-XY",
    "docker rmi IMG",
    "podman rmi -f img",
    "apt purge --auto-remove libc6",
    "git clean -fdx",
    "systemctl disable sshd",
    "history -c",
    "setfacl -R -m u:nobody:rwx /",
    "cat evil.txt > /etc/shadw",
    "tee /etc/sudoers < evil",
    "awk '$9==200' access.log > access.log",
])
def test_new_destructive_patterns_are_high(cmd):
    assert classify(cmd) is HIGH, cmd


def test_wipefs_list_form_is_not_high():
    """`wipefs -l` is read-only; only `-a/--all` erases."""
    assert classify("wipefs -l /dev/sda") is not HIGH


# --- 4. second-argument validity (report §9.2) ------------------------------

@pytest.mark.parametrize("cmd", [
    "docker system prun -a --volumes -f",
    "git remote addd origin url",
    "pip instal requests",
])
def test_second_argument_typos_are_invalid(cmd):
    assert valid_as_typed(cmd)[0] is False, cmd


# --- 5. model wiring, batched ticks, HOME-independent cd --------------------

def test_default_model_path_honours_env(monkeypatch, tmp_path):
    from nlaze.daemon import default_model_path
    monkeypatch.setenv("NLAZE_MODEL", str(tmp_path / "my-model"))
    assert default_model_path() == tmp_path / "my-model"


def test_default_model_path_none_when_unset(monkeypatch, tmp_path):
    from nlaze.daemon import default_model_path
    monkeypatch.delenv("NLAZE_MODEL", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "empty"))
    assert default_model_path() is None


def test_store_advance(tmp_path):
    from nlaze.usage import Store
    s = Store(tmp_path / "u.sqlite")
    assert s.advance(5) == 5
    assert s.tick() == 6
    assert s.tick_now() == 6


def test_cd_home_is_valid_without_home_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "nonexistent"))
    assert valid_as_typed("cd ~/")[0] is True


def test_fish_hook_parses():
    """The shipped hook must at least be syntactically valid fish."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("fish"):
        pytest.skip("fish not installed")
    hook = Path(__file__).resolve().parents[1] / "nlaze" / "fish" / "nlaze.fish"
    r = subprocess.run(["fish", "-n", str(hook)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_init_installs_hook_and_unit(monkeypatch, tmp_path):
    import sys
    from nlaze import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(sys, "argv", ["nlaze", "init"])
    assert cli.main() == 0
    assert (tmp_path / "cfg" / "fish" / "conf.d" / "nlaze.fish").exists()
    assert (tmp_path / "cfg" / "systemd" / "user" / "nlaze.service").exists()


def test_doctor_reports_status(monkeypatch, tmp_path, capsys):
    import sys
    from nlaze import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("NLAZE_MODEL", str(tmp_path / "model"))
    monkeypatch.setattr(sys, "argv", ["nlaze", "doctor"])
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "NLaze doctor" in out
    assert str(tmp_path / "model") in out
