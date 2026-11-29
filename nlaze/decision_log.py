"""Per-user decision log (design §6, spec §9).

Records input hash, lane, rule that fired, model confidence, elapsed µs.
No command text beyond hashes (spec §7). Makes confirm drift, strike precision
and ordering-effect measures computable for the first time.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


def default_log_path() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(xdg) / "nlaze" / "log"


def record(
    *,
    input_hash: str,
    lane: str,
    reason: str = "",
    confidence: float | None = None,
    source: str = "",
    elapsed_us: int | None = None,
    path: Path | None = None,
) -> None:
    p = path or default_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": int(time.time()),
        "event": "decision",
        "input_hash": input_hash,
        "lane": lane,
        "reason": reason,
        "confidence": confidence,
        "source": source,
        "elapsed_us": elapsed_us,
    }
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read(path: Path | None = None) -> list[dict]:
    p = path or default_log_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out
