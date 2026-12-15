#!/usr/bin/env python3
"""Intent label audit for the v2 fine-tune (DAgger aggregation step 2).

Runs the incumbent checkpoint over train rows with meta.type=intent and
meta.subtype=mined. Rows where the model confidently disagrees with the gold
(conf >= --threshold and argmax != gold) are suspect labels: mined golds are
machine-generated and some are wrong, which caps accuracy. Suspects are
written to data/v2/suspect_labels.jsonl and excluded from
data/v2/train_audited.jsonl (the file the fine-tune actually trains on).

Cross-check with v5: a row is only dropped if BOTH the incumbent and v5
confidently disagree with gold (two independent models, same architecture
family, different training data). Single-model disagreement keeps the row.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import torch
from transformers import AutoTokenizer
from safetensors.torch import load_file
from laya.common import build_model

from scripts.train import BASE_DIR, build_item, collate


def predict(model, items, tok, device):
    out = []
    for i in range(0, len(items), 16):
        b = collate(items[i:i + 16], tok.pad_token_id)
        with torch.no_grad():
            logits, _ = model(b["input_ids"].to(device), b["attention_mask"].to(device),
                              b["marker_pos"].to(device), b["marker_mask"].to(device),
                              b["qtype"].to(device))
        out.extend(logits.float().cpu())
    return out


def load_model(ck: Path, tok, cfg, device):
    m = build_model(cfg, encoder_dir=str(BASE_DIR / "encoder"))
    m.load_state_dict(load_file(str(ck / "model.safetensors")), strict=True)
    m.to(device).eval()
    return m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", default="data/v2/train.jsonl")
    ap.add_argument("--checkpoint", default="models/nlaze-dataonly/checkpoint_best")
    ap.add_argument("--v5", default="models/nlaze-base")
    ap.add_argument("--threshold", type=float, default=0.90)
    ap.add_argument("--out", default="data/v2/train_audited.jsonl")
    ap.add_argument("--suspects", default="data/v2/suspect_labels.jsonl")
    ns = ap.parse_args()

    cfg = json.loads((BASE_DIR / "rl_agent_config.json").read_text())
    tok = AutoTokenizer.from_pretrained(BASE_DIR / "tokenizer")
    device = torch.device("cuda")

    rows = [json.loads(l) for l in Path(ns.train).read_text().splitlines() if l.strip()]
    mined_idx = [i for i, r in enumerate(rows)
                 if r.get("meta", {}).get("type") == "intent"
                 and r.get("meta", {}).get("subtype") == "mined"]
    print(f"intent|mined rows: {len(mined_idx)} / {len(rows)}")
    items = []
    kept_idx = []
    for i in mined_idx:
        it = build_item(rows[i], tok, cfg)
        if it is not None:
            items.append(it)
            kept_idx.append(i)

    def confident_disagreements(model) -> dict[int, float]:
        logits = predict(model, items, tok, device)
        bad = {}
        for j, z in enumerate(logits):
            p = torch.softmax(z, dim=-1)
            conf, pred = p.max(dim=-1)
            if int(pred) != items[j]["label"] and float(conf) >= ns.threshold:
                bad[kept_idx[j]] = round(float(conf), 4)
        return bad

    inc = load_model(Path(ns.checkpoint), tok, cfg, device)
    bad_inc = confident_disagreements(inc)
    del inc
    torch.cuda.empty_cache()
    v5 = load_model(Path(ns.v5), tok, cfg, device)
    bad_v5 = confident_disagreements(v5)
    del v5

    suspects = sorted(set(bad_inc) & set(bad_v5))
    print(f"confident disagreements: incumbent={len(bad_inc)} v5={len(bad_v5)} "
          f"both={len(suspects)}")
    with open(ns.suspects, "w", encoding="utf-8") as f:
        for i in suspects:
            r = rows[i]
            f.write(json.dumps({
                "input": r["state"]["text"], "gold": r["meta"].get("correct", ""),
                "incumbent_conf": bad_inc[i], "v5_conf": bad_v5[i],
            }) + "\n")
    drop = set(suspects)
    with open(ns.out, "w", encoding="utf-8") as f:
        for i, r in enumerate(rows):
            if i not in drop:
                f.write(json.dumps(r) + "\n")
    print(f"wrote {ns.out} ({len(rows) - len(drop)} rows, dropped {len(drop)} suspects)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
