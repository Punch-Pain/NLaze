#!/usr/bin/env python3
"""Evaluate a checkpoint on the calibration-pool SELECTION half.

This is the same set train.py uses for epoch selection, so comparing checkpoints
here is apples-to-apples and does not touch the test split (no leakage).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import torch
from transformers import AutoTokenizer
from safetensors.torch import load_file
from laya.common import build_model

from scripts.train import BASE_DIR, load_probe_selection, predict_logits, metrics


def evaluate(ck: Path, tok, cfg, device) -> dict:
    model = build_model(cfg, encoder_dir=str(BASE_DIR / "encoder"))
    sd = load_file(str(ck / "model.safetensors"))
    model.load_state_dict(sd, strict=True)
    model.to(device).eval()
    sel, _ = load_probe_selection(tok, cfg)
    logits = predict_logits(model, sel, tok, tok.pad_token_id, device)
    m = metrics(logits, sel)
    return {"checkpoint": str(ck), "n": m["n"], "acc": round(m["accuracy"], 4),
            "ece": round(m["ece"], 4), "score": round(m["accuracy"] - m["ece"], 4)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("checkpoints", nargs="+")
    ns = ap.parse_args()
    cfg = json.loads((BASE_DIR / "rl_agent_config.json").read_text())
    tok = AutoTokenizer.from_pretrained(BASE_DIR / "tokenizer")
    device = torch.device("cuda")
    out = []
    for c in ns.checkpoints:
        out.append(evaluate(Path(c), tok, cfg, device))
        torch.cuda.empty_cache()
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
