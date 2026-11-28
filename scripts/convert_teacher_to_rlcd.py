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


def convert_row(r: dict, probs: list[float], meta_extra: dict | None = None) -> dict:
    opts = r["options"]
    keys = [f"option_{i}" for i in range(len(opts))]
    am = max(range(len(probs)), key=lambda i: probs[i])
    meta = {
        "type": r.get("slice", "unknown"),
        "kind": r.get("slice", "unknown"),
        "correct": r["gold"],
        "weakness": False,
        "subtype": "",
    }
    if meta_extra:
        meta["weakness"] = bool(meta_extra.get("weakness", False))
        meta["subtype"] = meta_extra.get("subtype") or ""
        meta["kind"] = meta_extra.get("kind") or meta["kind"]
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
        "meta": meta,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards", default="data/teacher_out")
    ap.add_argument("--src", default="data/combined")
    ap.add_argument("--meta-src", default="data/combined/train.jsonl",
                    help="source rows for weakness/subtype/kind metadata ('' to skip)")
    ap.add_argument("--out", default="data/distill")
    ap.add_argument("--gate", choices=["all", "agree", "stable", "agree_stable"],
                    default="agree_stable")
    ap.add_argument("--danger-mode", choices=["hard", "teacher", "drop"], default="hard")
    ap.add_argument("--fallback", choices=["hard", "drop"], default="hard",
                    help="rows that fail the gate: keep with a hard gold target, or drop")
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

    meta_map: dict[str, dict] = {}
    if ns.meta_src and Path(ns.meta_src).exists():
        for line in Path(ns.meta_src).read_text(encoding="utf-8").splitlines():
            if line.strip():
                ex = json.loads(line)
                meta_map[_norm(ex["state"]["text"])] = ex.get("meta", {})
        print(f"meta join: {len(meta_map)} source rows")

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
            kept.append(convert_row(r, probs, meta_map.get(key)))
            stats["kept/danger"] += 1
            continue

        agrees = opts[r["teacher_argmax"]] == gold
        stable = bool(r.get("stable"))
        gate_ok = (ns.gate == "all"
                   or (ns.gate == "agree" and agrees)
                   or (ns.gate == "stable" and stable)
                   or (ns.gate == "agree_stable" and agrees and stable))
        probs = list(r["teacher_probs"])
        if gate_ok and max(probs) >= ns.min_prob:
            stats["kept/soft"] += 1
        elif ns.fallback == "hard":
            probs = [1.0 if o == gold else 0.0 for o in opts]
            stats["kept/hard_fallback"] += 1
        else:
            stats["skip/gate"] += 1
            continue
        kept.append(convert_row(r, probs, meta_map.get(key)))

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
