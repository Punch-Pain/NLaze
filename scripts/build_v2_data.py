#!/usr/bin/env python3
"""Build v2 training data for the DAgger-style fine-tune (design §9.7 follow-up).

Changes vs data/combined/train.jsonl:
  1. HARD DISTRACTORS (70% of rows, deterministic by input hash): replace the
     random filler distractors with the real retriever's top near-misses
     (excluding gold). Gold keeps its original slot index; residual mass stays
     uniform (same shape as build_dataset.py). Danger rows are untouched —
     their distractors are the point of the slice.
  2. REPLAY (30% of rows): original distractors kept verbatim, so the fine-tune
     does not forget the original distribution.
  3. NEW FLAG/SAFETY ROWS: flag_v5 + safety_v5 pairs whose input is not in
     train, rendered at k=7 (their own near-miss flag distractors first, then
     retriever candidates). p(gold) from the corrected (0.94, 0.98) band.

Output: data/v2/{train,val,test}.jsonl (val/test copied verbatim).

The intent label audit (dropping rows where the incumbent model confidently
disagrees with gold) is a separate post-stop step: scripts/audit_intent_labels.py.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SRC = Path("data/combined")
OUT = Path("data/v2")
FLAG_SRC = Path("data/flag_v5/pairs.jsonl")
SAFETY_SRC = Path("data/safety_v5/pairs.jsonl")
BAND = (0.94, 0.98)
HARD_FRACTION = 0.70


def _h(s: str) -> int:
    return int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")


def p_gold(text: str, correct: str) -> float:
    u = _h(f"eps|{text}|{correct}") / 2 ** 64
    return round(BAND[0] + u * (BAND[1] - BAND[0]), 4)


def render_row(text: str, correct: str, distractors: list[str], meta: dict) -> dict:
    opts = [correct] + [d for d in distractors if d != correct]
    opts = list(dict.fromkeys(opts))[:7]
    keys = [f"option_{i}" for i in range(len(opts))]
    q = p_gold(text, correct)
    p_each = (1.0 - q) / max(1, len(opts) - 1)
    probs = {k: (q if i == 0 else p_each) for i, k in enumerate(keys)}
    return {
        "state": {"text": text},
        "questions": {"correction": {
            "type": "choice",
            "instructions": "What did the user mean to type?",
            "criteria": dict(zip(keys, opts)),
        }},
        "answers": {"correction": {"choice": "option_0", "probabilities": probs}},
        "meta": meta,
    }


def main() -> int:
    from nlaze.candidates import retrieve_candidates

    OUT.mkdir(parents=True, exist_ok=True)
    train_rows = [json.loads(l) for l in (SRC / "train.jsonl").read_text().splitlines() if l.strip()]
    train_inputs = {r["state"]["text"] for r in train_rows}

    stats = {"hard": 0, "replay": 0, "danger_kept": 0, "new_flag": 0, "new_safety": 0}
    out_rows: list[dict] = []
    t0 = time.time()

    for i, r in enumerate(train_rows):
        text = r["state"]["text"]
        meta = r.get("meta", {})
        gold = meta.get("correct", "")
        crit = r["questions"]["correction"]["criteria"]
        keys = list(crit.keys())
        gold_key = r["answers"]["correction"]["choice"]
        gold_idx = keys.index(gold_key) if gold_key in keys else 0
        orig_opts = [crit[k] for k in keys]
        orig_distractors = [o for o in orig_opts if o != gold]

        if meta.get("type") == "danger":
            out_rows.append(r)
            stats["danger_kept"] += 1
            continue

        if _h(text) / 2 ** 64 >= HARD_FRACTION:
            out_rows.append(r)  # replay: untouched
            stats["replay"] += 1
            continue

        # Hard distractors from the real retriever.
        try:
            scored = retrieve_candidates(text, use_zoxide=False)
            hard = [c.cmd for c in scored if c.cmd != gold]
        except Exception:
            hard = []
        distractors = (hard + [d for d in orig_distractors if d not in hard])[:6]
        if len(distractors) < 6:
            out_rows.append(r)
            stats["replay"] += 1
            continue

        new_opts = distractors[:]
        new_opts.insert(gold_idx, gold)
        new_keys = [f"option_{j}" for j in range(len(new_opts))]
        old_probs = r["answers"]["correction"]["probabilities"]
        p_gold_val = old_probs.get(gold_key, 0.97)
        p_each = (1.0 - p_gold_val) / 6
        new_probs = {k: (p_gold_val if j == gold_idx else p_each)
                     for j, k in enumerate(new_keys)}
        out_rows.append({
            "state": {"text": text},
            "questions": {"correction": {
                "type": "choice",
                "instructions": r["questions"]["correction"]["instructions"],
                "criteria": dict(zip(new_keys, new_opts)),
            }},
            "answers": {"correction": {
                "choice": f"option_{gold_idx}", "probabilities": new_probs}},
            "meta": meta,
        })
        stats["hard"] += 1
        if (i + 1) % 5000 == 0:
            print(f"  {i + 1}/{len(train_rows)} rows, {time.time() - t0:.0f}s", flush=True)

    # New flag/safety rows at k=7.
    for src_path, stat_key, subtype in ((FLAG_SRC, "new_flag", "flag"),
                                        (SAFETY_SRC, "new_safety", "safety")):
        if not src_path.exists():
            continue
        for line in src_path.read_text().splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            text, correct = p.get("input", ""), p.get("correct", "")
            if not text or not correct or text in train_inputs:
                continue
            distractors = [d for d in p.get("distractors", []) if d != correct]
            if len(distractors) < 6:
                try:
                    extra = [c.cmd for c in retrieve_candidates(text, use_zoxide=False)
                             if c.cmd != correct and c.cmd not in distractors]
                except Exception:
                    extra = []
                distractors = (distractors + extra)[:6]
            if len(distractors) < 2:
                continue
            meta = {
                "type": p.get("type", "intent"),
                "kind": p.get("kind", "command"),
                "correct": correct,
                "subtype": subtype,
                "weakness": True,
            }
            out_rows.append(render_row(text, correct, distractors, meta))
            train_inputs.add(text)
            stats[stat_key] += 1

    with open(OUT / "train.jsonl", "w", encoding="utf-8") as f:
        for row in out_rows:
            f.write(json.dumps(row) + "\n")
    for split in ("val", "test"):
        shutil.copyfile(SRC / f"{split}.jsonl", OUT / f"{split}.jsonl")
    print(f"v2 data: {len(out_rows)} rows {stats} in {time.time() - t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
