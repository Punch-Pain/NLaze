"""TDD for §9.5: read-only PATH candidate index."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from nlaze import index as idx


def _make_bin(d: Path, name: str) -> None:
    p = d / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake_path(tmp_path):
    bin1 = tmp_path / "usr_bin"
    bin2 = tmp_path / "local_bin"
    bin1.mkdir()
    bin2.mkdir()
    for n in ("git", "ls", "keyctl"):
        _make_bin(bin1, n)
    for n in ("claude", "opencode", "mytool"):
        _make_bin(bin2, n)
    return [str(bin1), str(bin2)]


def test_index_covers_all_path_dirs(tmp_path, fake_path):
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite", dirs=fake_path)
    n = ci.build(force=True)
    assert n == 6
    p = ci.priors()
    assert "git" in p and "claude" in p and "mytool" in p
    ci.close()


def test_index_uses_corpus_prior_when_known(tmp_path, fake_path):
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite", dirs=fake_path)
    p = ci.priors()
    assert p["git"] == idx._COMMAND_PRIOR["git"]
    assert p["claude"] == idx.DEFAULT_PRIOR
    ci.close()


def test_index_not_stale_until_path_mtime_changes(tmp_path, fake_path):
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite", dirs=fake_path)
    ci.build(force=True)
    assert ci.stale() is False
    _make_bin(Path(fake_path[1]), "brand_new_tool")
    assert ci.stale() is True
    ci.build()
    assert "brand_new_tool" in ci.priors()
    ci.close()


def test_index_rebuilds_on_generation_bump(tmp_path, fake_path, monkeypatch):
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite", dirs=fake_path)
    ci.build(force=True)
    assert ci.stale() is False
    monkeypatch.setattr(idx, "current_generation", lambda: 99)
    assert ci.stale() is True
    ci.close()


def test_index_ignores_non_executables(tmp_path, fake_path):
    (Path(fake_path[0]) / "README.txt").write_text("not executable\n")
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite", dirs=fake_path)
    ci.build(force=True)
    assert "README.txt" not in ci.priors()
    ci.close()


def test_index_survives_missing_dir(tmp_path):
    ci = idx.CommandIndex(path=tmp_path / "i.sqlite",
                          dirs=[str(tmp_path / "does-not-exist")])
    assert ci.build(force=True) == 0
    assert ci.priors() == {}
    ci.close()


def test_command_priors_falls_back_when_index_unreadable(monkeypatch, tmp_path):
    monkeypatch.setattr(idx, "_cached", None)
    monkeypatch.setenv("NLAZE_INDEX_PATH", "/proc/definitely-not-writable/i.sqlite")
    p = idx.command_priors()
    assert "git" in p
