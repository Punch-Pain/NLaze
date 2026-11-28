#!/usr/bin/env python3
"""Convert teacher-output shards into the RLCD training schema for distillation.

Reads `data/teacher_out/*.jsonl` (Method-D teacher soft targets) and writes
`{out}/train.jsonl`, `{out}/val.jsonl`, `{out}/test.jsonl`.

Policy
  * Non-danger rows: teacher soft targets, filtered by --gate. Default gate is
    `agree_stable` (teacher argmax == gold AND rotation-stable), the pre-registered
    distillation gate.
  * Danger rows: the teacher cannot prefer NLaze's `confirm_with_user()` sentinel
    (bake-off top-1 0.338), so by default their target is a ONE-HOT on the gold,
    i.e. the original hard signal is preserved. --danger-mode teacher uses the
    teacher distribution; --danger-mode drop removes them.
  * val/test are copied verbatim from the source set (hard gold labels) so the
    student is evaluated honestly.

Nothing is executed; this is pure JSON re-keying.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from collections import Counter
from pathlib import Path

INSTRUCTIONS = "What did the user mean to type?"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def convert_row(r: dict, probs: list[float]) -> dict:
    opts = r["options"]
    keys = [f"option_{i}" for i in range(len(opts))]
    am = max(range(len(probs)), key=lambda i: probs[i])
    return {
        "state": {"text": r["input"]},
        "questions": {"correction": {
            "type": "choice",
            "instructions": INSTRUCTIONS,
            "criteria": dict(zip(keys, opts)),
        }},
        "answers": {"correction": {
            "choice": keys[am],
            "probabilities": dict(zip(keys, probs)),
        }},
        "meta": {
            "type": r.get("slice", "unknown"),
            "kind": r.get("slice", "unknown"),
            "correct": r["gold"],
            "weakness": False,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards", default="data/teacher_out")
    ap.add_argument("--src", default="data/combined")
    ap.add_argument("--out", default="data/distill")
    ap.add_argument("--gate", choices=["all", "agree", "stable", "agree_stable"],
                    default="agree_stable")
    ap.add_argument("--danger-mode", choices=["hard", "teacher", "drop"], default="hard")
    ap.add_argument("--min-prob", type=float, default=0.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ns = ap.parse_args()

    rows: list[dict] = []
    for p in sorted(Path(ns.shards).glob("*.jsonl")):
        rows.extend(json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()
                    if line.strip())
    if ns.limit > 0:
        rows = rows[: ns.limit]

    kept: list[dict] = []
    stats: Counter = Counter()
    seen: set[str] = set()
    for r in rows:
        sl = r.get("slice", "unknown")
        opts = r["options"]
        gold = r["gold"]
        stats[f"seen/{sl}"] += 1
        if gold not in opts:
            stats["skip/gold_missing"] += 1
            continue
        key = _norm(r["input"])
        if key in seen:
            stats["skip/duplicate_input"] += 1
            continue
        seen.add(key)

        if sl == "danger":
            if ns.danger_mode == "drop":
                stats["skip/danger_dropped"] += 1
                continue
            if ns.danger_mode == "teacher":
                probs = list(r["teacher_probs"])
            else:
                probs = [1.0 if o == gold else 0.0 for o in opts]
            kept.append(convert_row(r, probs))
            stats["kept/danger"] += 1
            continue

        agrees = opts[r["teacher_argmax"]] == gold
        stable = bool(r.get("stable"))
        if ns.gate == "agree" and not agrees:
            stats["skip/gate"] += 1
            continue
        if ns.gate == "stable" and not stable:
            stats["skip/gate"] += 1
            continue
        if ns.gate == "agree_stable" and not (agrees and stable):
            stats["skip/gate"] += 1
            continue
        probs = list(r["teacher_probs"])
        if max(probs) < ns.min_prob:
            stats["skip/min_prob"] += 1
            continue
        kept.append(convert_row(r, probs))
        stats["kept/non_danger"] += 1

    out = Path(ns.out)
    print(f"shard rows: {len(rows)}  kept: {len(kept)}  gate={ns.gate}  "
          f"danger={ns.danger_mode}")
    for k in sorted(stats):
        print(f"  {k}: {stats[k]}")
    if ns.dry_run:
        return 0

    out.mkdir(parents=True, exist_ok=True)
    with open(out / "train.jsonl", "w", encoding="utf-8") as f:
        for row in kept:
            f.write(json.dumps(row) + "\n")
    for split in ("val", "test"):
        shutil.copyfile(Path(ns.src) / f"{split}.jsonl", out / f"{split}.jsonl")
    print(f"wrote {out}/train.jsonl ({len(kept)} rows), val/test copied from {ns.src}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
