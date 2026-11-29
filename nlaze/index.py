"""Read-only PATH candidate index (design §5, spec §7).

Scans every `$PATH` directory for executable names — `/usr/bin` where most
action commands live, plus user-local bins (`~/.local/bin`, pnpm, flatpak
exports) so `whereis claude`-style installs are covered. Never executes
anything; only `os.scandir` + `os.access`.

Cached in `$XDG_CACHE_HOME/nlaze/index.sqlite`. Rebuilt when a PATH directory's
mtime changes or when the root manifest generation is bumped by a package hook.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from nlaze.candidates import _COMMAND_PRIOR  # published prevalence prior

DEFAULT_PRIOR = 0.03  # installed but not in the corpus prior

DDL = """
CREATE TABLE IF NOT EXISTS commands (
    name TEXT PRIMARY KEY,
    prior REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""


def default_index_path() -> Path:
    override = os.environ.get("NLAZE_INDEX_PATH")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(xdg) / "nlaze" / "index.sqlite"


def path_dirs() -> list[str]:
    raw = os.environ.get("PATH", "")
    return [p for p in raw.split(os.pathsep) if p]


def _signature(dirs: list[str]) -> str:
    parts = []
    for d in dirs:
        try:
            parts.append(f"{d}:{os.stat(d).st_mtime_ns}")
        except OSError:
            parts.append(f"{d}:missing")
    return "|".join(parts)


def current_generation() -> int:
    try:
        from nlaze.integrity import generation
        return int(generation() or 0)
    except Exception:
        return 0


class CommandIndex:
    def __init__(self, path: str | Path | None = None, dirs: list[str] | None = None):
        self.path = Path(path) if path is not None else default_index_path()
        self.dirs = dirs if dirs is not None else path_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(DDL)

    def _meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta(k,v) VALUES(?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))
        self.db.commit()

    def stale(self) -> bool:
        return (self._meta("path_signature") != _signature(self.dirs)
                or int(self._meta("generation") or "0") != current_generation()
                or self.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 0)

    def build(self, force: bool = False) -> int:
        """Scan PATH dirs read-only; returns the number of indexed commands."""
        if not force and not self.stale():
            return self.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        found: dict[str, float] = {}
        for d in self.dirs:
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        try:
                            if not entry.is_file() or not os.access(entry.path, os.X_OK):
                                continue
                        except OSError:
                            continue
                        name = entry.name
                        # First PATH entry wins (matches shell resolution).
                        found.setdefault(name, _COMMAND_PRIOR.get(name, DEFAULT_PRIOR))
            except OSError:
                continue
        self.db.execute("DELETE FROM commands")
        self.db.executemany(
            "INSERT INTO commands(name, prior) VALUES(?,?)", list(found.items()))
        self.db.commit()
        self._set_meta("path_signature", _signature(self.dirs))
        self._set_meta("generation", str(current_generation()))
        return len(found)

    def priors(self) -> dict[str, float]:
        self.build()
        return {name: prior for name, prior in self.db.execute(
            "SELECT name, prior FROM commands")}

    def close(self) -> None:
        self.db.close()


_cached: CommandIndex | None = None


def command_priors() -> dict[str, float]:
    """Process-wide index; falls back to the hardcoded corpus prior on any error.

    The fallback keeps the harness fully functional on read-only / broken
    installs (the index is a cache, not a security boundary).
    """
    global _cached
    try:
        if _cached is None:
            _cached = CommandIndex()
        p = _cached.priors()
        return p if p else dict(_COMMAND_PRIOR)
    except Exception:
        return dict(_COMMAND_PRIOR)
