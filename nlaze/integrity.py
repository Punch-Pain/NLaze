"""Boot-time integrity gate and graceful reload (design §3, §6).

`nlazed` MUST call require_verified() before serving. Any failed key or changed
harness file => refuse to run, print to the log, and leave the terminal silent
(design decision 9). The daemon stays Python; the crypto lives in the statically
linked Rust `nlaze-manifest` binary.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path


class IntegrityError(RuntimeError):
    def __init__(self, report: dict):
        self.report = report
        super().__init__(
            f"NLaze integrity check failed [{report.get('failed')}]: "
            f"{report.get('detail')}"
        )


def default_manifest_bin() -> str:
    return os.environ.get("NLAZE_MANIFEST_BIN", "nlaze-manifest")


def default_state_dir() -> Path:
    return Path(os.environ.get("NLAZE_STATE_DIR", "/var/lib/nlaze"))


def default_log_path() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(xdg) / "nlaze" / "log"


def verify(*, env: dict | None = None) -> dict:
    """Run `nlaze-manifest verify`; always returns a report dict, never raises."""
    e = dict(os.environ if env is None else env)
    binary = e.get("NLAZE_MANIFEST_BIN", default_manifest_bin())
    try:
        r = subprocess.run(
            [binary, "verify"], env=e,
            capture_output=True, text=True, timeout=10,
        )
        lines = [ln for ln in r.stdout.strip().splitlines() if ln.strip()]
        report = json.loads(lines[-1]) if lines else {"ok": False, "failed": "error",
                                                     "detail": "no output"}
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        report = {"ok": False, "failed": "error", "detail": str(exc)}
    return report


def log_integrity(report: dict, *, path: Path | None = None) -> None:
    """Append the verification event to the per-user log (no command content)."""
    p = path or default_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": int(time.time()), "event": "integrity_verify",
             "ok": bool(report.get("ok")), "failed": report.get("failed"),
             "detail": report.get("detail"),
             "generation": report.get("generation")}
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def require_verified(*, env: dict | None = None, log: bool = True) -> dict:
    """Boot gate. Raises IntegrityError and logs on any failure."""
    e = dict(os.environ if env is None else env)
    xdg = e.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    log_path = Path(xdg) / "nlaze" / "log"
    report = verify(env=e)
    if log:
        log_integrity(report, path=log_path)
    if not report.get("ok"):
        raise IntegrityError(report)
    return report


def generation(*, state_dir: Path | None = None) -> int | None:
    p = (state_dir or default_state_dir()) / "manifest.json"
    try:
        return int(json.loads(p.read_text(encoding="utf-8"))["generation"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def generation_changed(last: int | None, *, state_dir: Path | None = None) -> bool:
    """True iff the manifest generation moved (package hook updated it)."""
    cur = generation(state_dir=state_dir)
    return cur is not None and cur != last
