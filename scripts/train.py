#!/usr/bin/env python3
"""
NLaze fine-tune: Laya base -> nlaze-base on single GPU (RTX 5050).

Ported from the official recipe:
  convaiinnovations/laya -> notebooks/laya_finetune_typed_decisions_2xT4_kaggle.ipynb
  RLCD: Gaussian noise on logits, proper-scoring reward (log+spherical+RPS),
  REINFORCE group baseline (GRPO), + soft cross-entropy, sigma anneal,
  AdamW (encoder 2.5e-5 / head 1e-4), cosine schedule, fp16 GradScaler,
  post-training LBFGS temperature calibration.

Adaptations for 1xGPU 8GB:
  - no DDP; micro-batch auto-probed against VRAM, grad accum sized to
    keep the recipe's effective batch of 64
  - temperature fitted on the CALIBRATION half of the OOD pool (M3:
    selection and calibration never share items — probe-v2 is the final exam)
  - saves in laya.Agent-loadable layout; verifies by loading through
    laya.Agent and sweeping the full test split

Usage:
  python3 train.py --smoke        # 20-step sanity: loss must drop, exit 1 otherwise
  python3 train.py                # full run -> models/nlaze-base/
"""

import os
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import sys, json, time, math, random, argparse
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file
from transformers import AutoTokenizer
from laya.common import build_model, build_sequence, proper_reward, QTYPES, ece_score
from laya.agent import Agent

ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = ROOT / "models" / "laya-fp16"
OUT_DIR = ROOT / "models" / "nlaze-base"
DATA_DIR = ROOT / "data" / "combined"
CAL_POOL = ROOT / "docs" / "reports" / "calibration_pool.jsonl"
# M3 protocol: the pool is split 50/50 stratified (seed 42) into a SELECTION
# half (checkpoint choice + per-epoch slice monitoring) and a CALIBRATION half
# (temperature fit only). Never trained on. probe-v2 is the final exam and is
# NEVER touched by this script. Fallback while the pool is being authored:
# probe-v1, split the same way.

EPOCHS = 6               # v3: lengthier run sanctioned by user; OOD selection
                         # picks the best-calibrated epoch, so extra epochs
                         # cannot breed overconfidence
EFFECTIVE_BATCH = 64      # recipe: 8 micro x 2 GPUs x 4 accum
GROUP_SIZE = 4
LR_ENCODER = 2.5e-5
LR_HEAD = 1.0e-4
SIGMA_START, SIGMA_END = 0.4, 0.1
TEMP_CLAMP = (0.5, 5.0)   # laya.Agent rejects values outside this
MARGIN_M = 0.5             # S1 margin: gold logit must beat best distractor
MARGIN_LAMBDA = 0.5        # weight of the margin term vs the CE part


# ─── Data ───

def build_item(ex, tok, cfg):
    """JSONL example -> training item (notebook Cell 2, choice branch)."""
    q = ex["questions"]["correction"]
    gold = ex["answers"]["correction"]
    t = q["type"]
    crit = q["criteria"]
    keys = list(crit.keys())
    target = [gold["probabilities"].get(k, 0.0) for k in keys]
    s = sum(target)
    target = [v / s for v in target] if s > 0 else [1.0 / len(target)] * len(target)
    label = target.index(max(target))

    seq, markers = build_sequence(
        tok, ex["state"],
        {"t": t, "ins": q["instructions"], "crit": crit},
        cfg["max_len"], cfg["head_max_len"],
    )
    if len(markers) != len(keys):
        return None  # truncated head — skip rather than mislabel
    meta = ex.get("meta", {})
    return {"ids": seq, "markers": markers, "qtype": QTYPES[t],
            "target": target, "label": label,
            "type": meta.get("type", "?"),
            "weakness": bool(meta.get("weakness", False)),
            "subtype": meta.get("subtype") or ""}


def load_split(name, tok, cfg):
    path = DATA_DIR / f"{name}.jsonl"
    items, skipped = [], 0
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        it = build_item(json.loads(line), tok, cfg)
        if it is None:
            skipped += 1
        else:
            items.append(it)
    print(f"  {name}: {len(items)} items ({skipped} skipped: head truncated)")
    return items


def load_probe_selection(tok, cfg):
    """OOD pool -> (selection_half, calibration_half), stratified 50/50 seed 42.

    Selection half: per-epoch checkpoint choice + per-slice monitoring.
    Calibration half: temperature fit only (M3 — the two never share items).
    """
    src = CAL_POOL
    if not src.exists():
        src = ROOT / "docs" / "reports" / "probe_suite.jsonl"
        print(f"  WARNING: {CAL_POOL.name} missing — falling back to {src.name}")
    if not src.exists():
        print("  WARNING: no OOD pool — selection/temp fall back to val")
        return [], []
    items = []
    for line in src.read_text().splitlines():
        if not line.strip():
            continue
        it = build_item(json.loads(line), tok, cfg)
        if it is not None:
            items.append(it)
    rng = random.Random(42)
    by_type = {}
    for it in items:
        by_type.setdefault(it["type"], []).append(it)
    sel, cal = [], []
    for t in sorted(by_type):
        grp = by_type[t]
        rng.shuffle(grp)
        cut = len(grp) // 2
        sel += grp[:cut]
        cal += grp[cut:]
    print(f"  OOD pool {src.name}: {len(items)} items -> "
          f"sel {len(sel)} / cal {len(cal)} (stratified seed 42)")
    return sel, cal


# ─── Weighted resampling: the 5-arm ratio ablation, applied at TRAIN time ───
# The corpus is never rewritten; the chosen ratio becomes a per-epoch draw.
# Semantics match the ablation harness: quota per (cell, subtype) bucket
# proportional to (cell weight x subtype boost), sampled WITHOUT replacement
# while the bucket lasts and WITH replacement beyond it.

def cell_of(item):
    return f"{item['type']}|{'weak' if item['weakness'] else 'strong'}"


def weighted_epoch(items, spec, seed):
    """One epoch's worth of item indices under the ratio spec."""
    w = {k: float(v) for k, v in spec.get("weights", {}).items()}
    boost = {k: float(v) for k, v in (spec.get("subtype_boost") or {}).items()}
    buckets = {}
    for i, it in enumerate(items):
        buckets.setdefault((cell_of(it), it["subtype"]), []).append(i)
    mass = {key: max(0.0, w.get(key[0], 1.0) * boost.get(key[1], 1.0)) * len(idxs)
            for key, idxs in buckets.items()}
    total = sum(mass.values())
    n = len(items)
    rng = random.Random(seed)
    picked = []
    for key, idxs in buckets.items():
        if total <= 0 or mass[key] <= 0:
            continue
        quota = int(round(n * mass[key] / total))
        if quota <= 0:
            continue
        picked.extend(rng.sample(idxs, quota) if quota <= len(idxs)
                      else rng.choices(idxs, k=quota))
    rng.shuffle(picked)
    picked = picked[:n]
    if len(picked) < n:                       # degenerate spec: uniform top-up
        flat = [i for idxs in buckets.values() for i in idxs]
        rng.shuffle(flat)
        while len(picked) < n:
            take = min(n - len(picked), len(flat))
            picked.extend(flat[:take])
            flat = flat[take:] or flat
    return picked


def epoch_mix(items, idxs):
    """Realized cell shares of a drawn epoch (for the train log)."""
    counts = {}
    for i in idxs:
        it = items[i]
        key = f"{cell_of(it)}/{it['subtype'] or 'plain'}"
        counts[key] = counts.get(key, 0) + 1
    n = max(1, len(idxs))
    return " ".join(f"{k} {v / n:.3f}" for k, v in sorted(counts.items()))


def collate(items, pad_id):
    n, L = len(items), max(len(it["ids"]) for it in items)
    kmax = max(len(it["markers"]) for it in items)
    ids = torch.full((n, L), pad_id, dtype=torch.long)
    att = torch.zeros((n, L), dtype=torch.long)
    mpos = torch.zeros((n, kmax), dtype=torch.long)
    mmask = torch.zeros((n, kmax), dtype=torch.bool)
    target = torch.zeros((n, kmax), dtype=torch.float32)
    for i, it in enumerate(items):
        ids[i, : len(it["ids"])] = torch.tensor(it["ids"])
        att[i, : len(it["ids"])] = 1
        k = len(it["markers"])
        mpos[i, :k] = torch.tensor(it["markers"])
        mmask[i, :k] = True
        target[i, : k] = torch.tensor(it["target"], dtype=torch.float32)
    return {
        "input_ids": ids, "attention_mask": att,
        "marker_pos": mpos, "marker_mask": mmask, "target": target,
        "qtype": torch.tensor([it["qtype"] for it in items]),
        "label": torch.tensor([it["label"] for it in items]),
    }


def fwd(model, batch, device):
    with torch.autocast("cuda", dtype=torch.float16):
        logits, act = model(
            batch["input_ids"].to(device), batch["attention_mask"].to(device),
            batch["marker_pos"].to(device), batch["marker_mask"].to(device),
            batch["qtype"].to(device),
        )
    return logits, act


def batch_loss(model, batch, device, sigma, micro_accum):
    """Notebook loss: GRPO REINFORCE + soft CE, pre-divided by GRAD_ACCUM."""
    logits, act = fwd(model, batch, device)
    logits = logits.float()
    mask = batch["marker_mask"].to(device)
    k = mask.sum(-1, keepdim=True).float()
    target = batch["target"].to(device)

    eps = torch.randn((GROUP_SIZE,) + logits.shape, device=device) * sigma * mask
    eps = (eps - eps.sum(-1, keepdim=True) / k) * mask
    z = logits.detach().unsqueeze(0) + eps
    q = torch.softmax(z.masked_fill(~mask, -1e4), -1)

    with torch.no_grad():
        r = proper_reward(q, target.unsqueeze(0), batch["qtype"].to(device), mask,
                          w_sph=0.75, w_rps=1.0)
        adv = r - r.mean(0, keepdim=True)
        adv = adv / (adv.std() + 1e-6)

    logp = -(((z - logits.unsqueeze(0)) ** 2) * mask).sum(-1) / (2 * sigma ** 2)
    loss_rl = -(adv * logp).mean()
    loss_ce = -(target * torch.log_softmax(logits.masked_fill(~mask, -1e4), -1)).sum(-1).mean()
    # S1 margin (research): the gold logit (argmax of the soft target) must
    # clear the best distractor by MARGIN_M — attacks the top-3-vs-top-1 gap
    # (97.5% vs 75.6% on probe-v2: the answer is in there, ranking fails).
    gold_i = target.argmax(-1)
    z_gold = logits.gather(1, gold_i[:, None]).squeeze(1)
    best_neg = logits.clone()
    best_neg[torch.arange(logits.size(0), device=device), gold_i] = -1e4
    loss_margin = torch.relu(MARGIN_M - (z_gold - best_neg.max(-1).values)).mean()
    loss = ((loss_rl + 1.0 * loss_ce + MARGIN_LAMBDA * loss_margin)
            / micro_accum + 0.0 * act.sum())
    return loss, r.mean().item(), loss_ce.item(), loss_margin.item()


# ─── Metrics / calibration ───

@torch.no_grad()
def predict_logits(model, items, tok, pad_id, device, chunk=16):
    out = []
    for i in range(0, len(items), chunk):
        b = collate(items[i:i + chunk], pad_id)
        l, _ = fwd(model, b, device)
        l = l.float().cpu()
        for j, it in enumerate(items[i:i + chunk]):
            k = len(it["markers"])
            out.append(l[j, :k])
    return out


def metrics(logits_list, items):
    accs, softs, briers, confs = [], [], [], []
    for z, it in zip(logits_list, items):
        p = torch.softmax(z, -1)
        t = torch.tensor(it["target"])
        accs.append(float(p.argmax() == it["label"]))
        softs.append(float((p * t).sum()))
        briers.append(float(((p - t) ** 2).sum()))
        confs.append(float(p.max()))
    confs_t, accs_t = torch.tensor(confs), torch.tensor(accs)
    ece = ece_score(confs_t.numpy(), accs_t.numpy())
    return {"n": len(items), "accuracy": float(sum(accs) / len(accs)),
            "soft_accuracy": float(sum(softs) / len(softs)),
            "brier": float(sum(briers) / len(briers)), "ece": float(ece)}


def fit_one_temp(sel):
    """Notebook Cell 3 verbatim: LBFGS fit of scalar temperature."""
    if len(sel) < 10:
        return 1.0
    kmax = max(len(z) for z, _ in sel)
    Z = torch.full((len(sel), kmax), -1e4)
    T = torch.zeros((len(sel), kmax))
    for i, (z, t) in enumerate(sel):
        Z[i, :len(z)] = torch.tensor(z)
        T[i, :len(t)] = torch.tensor(t, dtype=torch.float32)
    log_t = torch.zeros(1, requires_grad=True)
    opt = torch.optim.LBFGS([log_t], lr=0.1, max_iter=100)
    def closure():
        opt.zero_grad()
        loss = -(T * torch.log_softmax(Z / log_t.exp(), -1)).sum(-1).mean()
        loss.backward()
        return loss
    opt.step(closure)
    return float(log_t.exp().item())


def save_checkpoint(model, tok, path, meta):
    path.mkdir(exist_ok=True)
    sd = {k: v.half().contiguous().cpu() for k, v in model.state_dict().items()}
    save_file(sd, str(path / "model.safetensors"))
    model.encoder.config.save_pretrained(str(path / "encoder"))
    tok.save_pretrained(str(path / "tokenizer"))
    with open(path / "checkpoint_meta.json", "w") as f:
        json.dump(meta, f, indent=2)


# ─── Main ───

def main():
    global DATA_DIR, OUT_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true", help="20-step sanity run")
    ap.add_argument("--micro-batch", type=int, default=0, help="0 = auto-probe")
    ap.add_argument("--epochs", type=int, default=EPOCHS)
    ap.add_argument("--resume", action="store_true",
                    help="resume from models/nlaze-base/checkpoint_latest")
    ap.add_argument("--sample-spec", default="docs/reports/ratio_specs/B-r1.json",
                    help="ratio-ablation spec (train-time weighted resampling)")
    ap.add_argument("--no-weighted", action="store_true",
                    help="ignore the spec: plain shuffle every epoch (v4 behaviour)")
    ap.add_argument("--data-dir", default=str(DATA_DIR),
                    help="directory holding train/val/test.jsonl")
    ap.add_argument("--out-dir", default=str(OUT_DIR),
                    help="checkpoint/output directory")
    ap.add_argument("--keep-epochs", action="store_true",
                    help="also save checkpoint_epN for every epoch (disk-heavy)")
    args = ap.parse_args()

    DATA_DIR = Path(args.data_dir)
    OUT_DIR = Path(args.out_dir)

    device = torch.device("cuda")
    torch.backends.cudnn.benchmark = True
    props = torch.cuda.get_device_properties(0)
    print(f"GPU: {props.name} | {props.total_memory / 1e9:.1f} GB total | "
          f"free {torch.cuda.mem_get_info()[0] / 1e9:.2f} GB")

    with open(BASE_DIR / "rl_agent_config.json") as f:
        cfg = json.load(f)
    tok = AutoTokenizer.from_pretrained(BASE_DIR / "tokenizer")
    print(f"Preprocessing (max_len={cfg['max_len']}, head_max_len={cfg['head_max_len']})...")
    train_items = load_split("train", tok, cfg)
    val_items = load_split("val", tok, cfg)
    test_items = load_split("test", tok, cfg)
    sel_items, cal_items = load_probe_selection(tok, cfg)

    spec = None
    if not args.no_weighted:
        spec_path = ROOT / args.sample_spec
        if spec_path.exists():
            with open(spec_path) as f:
                spec = json.load(f)
            print(f"Ratio spec: {args.sample_spec} | "
                  f"weights {spec.get('weights')} | "
                  f"boosts {spec.get('subtype_boost')}")
        else:
            print(f"WARNING: no spec at {args.sample_spec} — plain shuffle")

    if args.smoke:
        random.seed(0)
        train_items = random.sample(train_items, min(512, len(train_items)))
        val_items = val_items[:64]

    model = build_model(cfg, encoder_dir=str(BASE_DIR / "encoder"))
    start_epoch, resume_step, resumed = 0, 0, False
    if args.resume:
        ck = OUT_DIR / "checkpoint_latest"
        if not (ck / "model.safetensors").exists():
            sys.exit(f"--resume: no checkpoint at {ck}")
        weights = load_file(str(ck / "model.safetensors"))
        meta = json.loads((ck / "checkpoint_meta.json").read_text())
        start_epoch = meta["epoch"]          # completed epochs
        resume_step = meta["global_step"]
        resumed = True
        print(f"RESUME: {start_epoch}/{args.epochs} epochs done, "
              f"step {resume_step} <- {ck}")
    else:
        weights = load_file(BASE_DIR / "model.safetensors")
    model.load_state_dict(weights, strict=True)   # fp16 file casts into fp32 params
    model.encoder.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False})
    model.head_checkpointing = True   # no-op on package forward; harmless
    model.to(device).train()
    n_params = sum(p.numel() for p in model.parameters())
    print(f"Model: {n_params / 1e6:.0f}M params loaded from {BASE_DIR.name}")

    enc = [p for n, p in model.named_parameters() if "encoder." in n]
    head = [p for n, p in model.named_parameters() if "encoder." not in n]
    groups = [{"params": enc, "lr": LR_ENCODER}, {"params": head, "lr": LR_HEAD}]
    try:
        import bitsandbytes as bnb
        optimizer = bnb.optim.AdamW8bit(groups, weight_decay=0.01)
        OPT_NAME = "adamw8bit (bitsandbytes)"
    except Exception as e:
        optimizer = torch.optim.AdamW(groups, weight_decay=0.01)
        OPT_NAME = f"adamw32 fallback ({e})"
    scaler = torch.amp.GradScaler("cuda", enabled=True)

    # Materialize optimizer states FIRST with an honest full step at micro=1.
    # GradScaler legitimately skips optimizer.step() while fp16 grads overflow
    # (halving scale each time) — if we probed first we'd measure a GPU with
    # no optimizer states and lie about capacity (this exact bug OOM'd us once).
    micro = args.micro_batch or 1
    for attempt in range(8):
        b = collate(train_items[:1], tok.pad_token_id)
        loss, _, _, _ = batch_loss(model, b, device, SIGMA_START, 1)
        scaler.scale(loss).backward()
        scaler.unscale_(optimizer)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        scaler.step(optimizer)
        scaler.update()
        optimizer.zero_grad(set_to_none=True)
        model.zero_grad(set_to_none=True)
        if len(optimizer.state) > 0:
            if attempt:
                print(f"  states materialized after {attempt} scaler backoff(s)")
            break
    else:
        sys.exit("could not materialize optimizer states (persistent inf grads)")
    print(f"optimizer: {OPT_NAME} | baseline after states: "
          f"{torch.cuda.max_memory_allocated() / 1e9:.2f} GB peak")

    if not args.micro_batch:
        # probe downward: largest micro-batch whose fwd+bwd fits (no step —
        # weights untouched, states already allocated above)
        for cand in [32, 16, 8, 4, 2]:
            try:
                torch.cuda.reset_peak_memory_stats()
                b = collate(train_items[:cand], tok.pad_token_id)
                loss, _, _, _ = batch_loss(model, b, device, SIGMA_START, 1)
                scaler.scale(loss).backward()
                peak = torch.cuda.max_memory_allocated() / 1e9
                free = torch.cuda.mem_get_info()[0] / 1e9
                print(f"  probe micro={cand}: peak {peak:.2f} GB "
                      f"(free {free:.2f} GB) -> OK")
                micro = cand
                model.zero_grad(set_to_none=True)
                optimizer.zero_grad(set_to_none=True)
                torch.cuda.empty_cache()
                break
            except torch.cuda.OutOfMemoryError:
                print(f"  probe micro={cand}: OOM, trying smaller...")
                model.zero_grad(set_to_none=True)
                optimizer.zero_grad(set_to_none=True)
                torch.cuda.empty_cache()
                continue
        else:
            sys.exit("no batch size fits")

    accum = max(1, round(EFFECTIVE_BATCH / micro))
    per_epoch = len(train_items) // (micro * accum)
    total_updates = max(1, per_epoch * args.epochs)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        optimizer, T_max=total_updates, eta_min=1e-6)
    for _ in range(resume_step):              # fast-forward cosine to saved step
        scheduler.step()
    print(f"micro={micro} accum={accum} effective={micro * accum} | "
          f"{per_epoch} updates/epoch x {args.epochs} = {total_updates} | "
          f"peak so far {torch.cuda.max_memory_allocated() / 1e9:.2f} GB")

    # ─── Smoke: 20 optimizer steps, loss must drop ───
    if args.smoke:
        random.seed(1)
        losses = []
        optimizer.zero_grad(set_to_none=True)
        steps_done = 0
        while steps_done < 20:
            if spec is not None:
                sm_idx = weighted_epoch(train_items, spec, 1 + steps_done)
                sm_items = [train_items[i] for i in sm_idx]
            else:
                random.shuffle(train_items)
                sm_items = train_items
            for i in range(0, len(sm_items), micro):
                if steps_done >= 20:
                    break
                b = collate(sm_items[i:i + micro], tok.pad_token_id)
                loss, _, _, _ = batch_loss(model, b, device, SIGMA_START, accum)
                scaler.scale(loss).backward()
                if (i // micro + 1) % accum == 0:
                    scaler.unscale_(optimizer)
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                    scaler.step(optimizer)
                    scaler.update()
                    scheduler.step()
                    optimizer.zero_grad(set_to_none=True)
                    steps_done += 1
                    losses.append(loss.item() * accum)
        peak = torch.cuda.max_memory_allocated() / 1e9
        first, last = sum(losses[:5]) / 5, sum(losses[-5:]) / 5
        nan = any(math.isnan(x) or math.isinf(x) for x in losses)
        print(f"SMOKE: 20 steps | loss first5={first:.4f} last5={last:.4f} | "
              f"peak {peak:.2f} GB")
        ok = (not nan) and last < first and peak < props.total_memory / 1e9
        print("SMOKE PASS" if ok else "SMOKE FAIL")
        sys.exit(0 if ok else 1)

    # ─── Full training ───
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    log_path = OUT_DIR / "train.log"
    def log(msg):
        print(msg, flush=True)
        with open(log_path, "a") as f:
            f.write(msg + "\n")

    log(f"train {'RESUME' if resumed else 'start'}: {len(train_items)} items | "
        f"micro={micro} accum={accum} | epochs={args.epochs} "
        f"(from epoch {start_epoch + 1}) | effective={micro * accum}")
    t0 = time.time()
    global_step = resume_step
    sel_history, best_score, best_epoch = [], -1e9, None
    if resumed:
        bmeta_p = OUT_DIR / "checkpoint_best" / "checkpoint_meta.json"
        if bmeta_p.exists():
            bm = json.loads(bmeta_p.read_text())
            sm = bm.get("selection_metrics") or {}
            if sm:
                best_score = float(sm["accuracy"]) - float(sm["ece"])
                best_epoch = int(bm["epoch"])
                print(f"RESUME best so far: epoch {best_epoch} "
                      f"score {best_score:.3f}")

    for epoch in range(start_epoch, args.epochs):
        random.seed(42 + epoch)
        if spec is not None:
            epoch_idx = weighted_epoch(train_items, spec, 42 + epoch)
            epoch_items = [train_items[i] for i in epoch_idx]
            log(f"  ep{epoch + 1} draw ({len(epoch_idx)} items): {epoch_mix(train_items, epoch_idx)}")
        else:
            random.shuffle(train_items)
            epoch_items = train_items
        progress = epoch / max(1, args.epochs - 1)
        sigma = SIGMA_START + (SIGMA_END - SIGMA_START) * progress
        epoch_loss, n_b = 0.0, 0
        optimizer.zero_grad(set_to_none=True)
        accum_i = 0

        for i in range(0, len(epoch_items), micro):
            chunk = epoch_items[i:i + micro]
            if not chunk:
                continue
            b = collate(chunk, tok.pad_token_id)
            loss, rew, ce, mg = batch_loss(model, b, device, sigma, accum)
            scaler.scale(loss).backward()
            accum_i += 1

            if accum_i % accum == 0 or (i + micro) >= len(epoch_items):
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                scaler.step(optimizer)
                scaler.update()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1

            epoch_loss += loss.item() * accum
            n_b += 1
            if n_b % 100 == 0:
                log(f"  ep{epoch + 1}/{args.epochs} step {global_step} | "
                    f"loss {loss.item() * accum:.4f} | ce {ce:.4f} | rew {rew:.3f} "
                    f"| mar {mg:.3f} | "
                    f"sigma {sigma:.2f} | lr {scheduler.get_last_lr()[0]:.2e} | "
                    f"vram {torch.cuda.max_memory_allocated() / 1e9:.2f} GB | "
                    f"{time.time() - t0:.0f}s")

        avg = epoch_loss / max(1, n_b)
        log(f"=== epoch {epoch + 1}/{args.epochs} done in {time.time() - t0:.0f}s "
            f"| avg loss {avg:.4f} ===")

        meta = {"epoch": epoch + 1, "total_epochs": args.epochs,
                "avg_loss": avg, "global_step": global_step}
        save_checkpoint(model, tok, OUT_DIR / "checkpoint_latest", meta)
        # per-epoch retention for the warm-start scan: keep every epoch so a
        # downstream eval can pick a malleable ~90%-competence checkpoint
        if args.keep_epochs:
            save_checkpoint(model, tok, OUT_DIR / f"checkpoint_ep{epoch + 1}", meta)

        # OOD selection on the SELECTION half of the calibration pool: choose
        # the shipped epoch by competence+calibration on DISTRIBUTION-SHIFTED
        # data (never in-family val — v1/v2 Goodharted there), with a
        # per-slice breakdown so every epoch's regressions are visible
        # ("monitor each epoch, see where the weaknesses are").
        if sel_items:
            model.eval()
            s_logits = predict_logits(model, sel_items, tok, tok.pad_token_id, device)
            sm = metrics(s_logits, sel_items)
            slices = {}
            for t in sorted({it["type"] for it in sel_items}):
                idx = [j for j, it in enumerate(sel_items) if it["type"] == t]
                if len(idx) >= 5:
                    tm = metrics([s_logits[j] for j in idx],
                                 [sel_items[j] for j in idx])
                    slices[t] = {"n": tm["n"], "acc": round(tm["accuracy"], 4),
                                 "ece": round(tm["ece"], 4)}
            score = sm["accuracy"] - sm["ece"]
            sel_history.append(
                {"epoch": epoch + 1, **{k: round(v, 4) for k, v in sm.items()},
                 "score": round(score, 4), "slices": slices})
            log(f"  select ep{epoch + 1}: acc {sm['accuracy']:.3f} "
                f"ece {sm['ece']:.3f} score {score:.3f} | "
                + " ".join(f"{t}:{s['acc']:.2f}/{s['ece']:.3f}"
                           for t, s in slices.items()))
            if score > best_score:
                best_score, best_epoch = score, epoch + 1
                save_checkpoint(model, tok, OUT_DIR / "checkpoint_best",
                                {**meta, "selection_metrics": sm,
                                 "selection_rule":
                                     "argmax(acc-ece) calibration-pool selection half"})
                log(f"  -> NEW BEST checkpoint (selection score {score:.3f})")
            model.train()

    # ─── Restore the BEST epoch by OOD selection (not the last one) ───
    best_ck = OUT_DIR / "checkpoint_best" / "model.safetensors"
    if best_epoch is not None and best_ck.exists():
        model.load_state_dict(load_file(str(best_ck)), strict=True)
        log(f"restored best checkpoint: epoch {best_epoch} "
            f"(selection score {best_score:.3f})")

    # ─── Eval (raw, t=1) ───
    log("\nEvaluating raw model (pre-calibration)...")
    model.eval()
    val_logits = predict_logits(model, val_items, tok, tok.pad_token_id, device)
    test_logits = predict_logits(model, test_items, tok, tok.pad_token_id, device)
    val_m, test_m = metrics(val_logits, val_items), metrics(test_logits, test_items)
    log(f"  val : {json.dumps(val_m)}")
    log(f"  test: {json.dumps(test_m)}")

    # ─── Temperature fit on the CALIBRATION half (M3: split from selection) ───
    # (v1 fitted 3.22 on in-family val and still had ECE 0.47 OOD: the fit
    #  calibrated to the wrong world. Soft targets + OOD fit fix the loop.)
    temp_src, temp_items, temp_logits = "val", val_items, val_logits
    if cal_items:
        temp_src, temp_items = "calibration-pool(cal half)", cal_items
        temp_logits = predict_logits(model, cal_items, tok, tok.pad_token_id, device)
    fit_pairs = [(z.numpy(), it["target"]) for z, it in zip(temp_logits, temp_items)
                 if it["qtype"] == 0]
    fitted = fit_one_temp(fit_pairs)
    fitted = min(max(fitted, TEMP_CLAMP[0]), TEMP_CLAMP[1])
    log(f"choice temperature fitted on {len(fit_pairs)} {temp_src} items: {fitted:.3f}")
    # Slice-conditional temperatures (M3): fitted per type where n>=30.
    # Stock laya.Agent only applies the pooled scalar (cfg.temperature) — the
    # per-slice values are recorded as diagnostics for the daemon-era gate
    # layer, they are NOT applied to the shipped model.
    slice_temps = {}
    if temp_src.startswith("calibration"):
        for t in sorted({it["type"] for it in temp_items}):
            grp = [(z.numpy(), it["target"]) for z, it in zip(temp_logits, temp_items)
                   if it["qtype"] == 0 and it["type"] == t]
            if len(grp) >= 30:
                st = min(max(fit_one_temp(grp), TEMP_CLAMP[0]), TEMP_CLAMP[1])
                slice_temps[t] = round(st, 4)
                log(f"  slice T[{t}] = {st:.3f} (n={len(grp)}) [diagnostic]")
    pool_raw_m = pool_cal_m = None
    slice_cal = {}
    if temp_items is not val_items:
        pool_raw_m = {k: (round(v, 4) if isinstance(v, float) else v)
                      for k, v in metrics(temp_logits, temp_items).items()}
        pool_cal_m = {k: (round(v, 4) if isinstance(v, float) else v)
                      for k, v in metrics([z / fitted for z in temp_logits],
                                          temp_items).items()}
        log(f"  pool raw       : {json.dumps(pool_raw_m)}")
        log(f"  pool calibrated: {json.dumps(pool_cal_m)}")
        for t in sorted({it["type"] for it in temp_items}):
            idx = [j for j, it in enumerate(temp_items) if it["type"] == t]
            if len(idx) >= 10:
                tm = metrics([temp_logits[j] / fitted for j in idx],
                             [temp_items[j] for j in idx])
                slice_cal[t] = {"n": tm["n"], "acc": round(tm["accuracy"], 4),
                                "ece": round(tm["ece"], 4)}
                log(f"  cal slice[{t}]: acc {tm['accuracy']:.3f} "
                    f"ece {tm['ece']:.3f} n {tm['n']}")

    temps = list(cfg.get("temperature", [1.2, 1.2, 1.2]))
    # C4/E0 (research-v6-audit): the LBFGS fit on the 164-item OOD cal-half is
    # systematically too hot for the 94%-accurate in-distribution test set
    # (v6: fitted 1.69, agent ECE 0.0316 -> 0.0564). Ship the raw model's
    # calibration; keep the fitted value as a diagnostic only.
    SHIP_TEMPERATURE = 1.0
    temps[0] = SHIP_TEMPERATURE
    cfg["temperature"] = temps
    cfg["temperature_by_options"] = {}   # stale base buckets must not override
    cfg["fine_tuned"] = True
    cfg["model_name"] = OUT_DIR.name
    cfg["training"] = {
        "recipe": "rlcd-grpo+ce (official laya notebook, single GPU port)",
        "base": "convaiinnovations/laya",
        "dataset": "nlaze-combined v4 (datasets.md)",
        "items_train": len(train_items), "epochs": args.epochs,
        "effective_batch": micro * accum, "lr_encoder": LR_ENCODER,
        "lr_head": LR_HEAD, "sigma": [SIGMA_START, SIGMA_END],
        "optimizer": OPT_NAME, "resumed_from_epoch": start_epoch if resumed else None,
        "margin": {"m": MARGIN_M, "lambda": MARGIN_LAMBDA},
        "temperature_fit": {"split": temp_src, "n": len(fit_pairs),
                            "fitted_diagnostic": round(fitted, 4),
                            "applied": SHIP_TEMPERATURE,
                            "reason": "C4: 164-item OOD cal-half fit degrades "
                                      "in-distribution ECE; raw calibration shipped",
                            "slice_temperatures": slice_temps},
        "selection": {"rule": "argmax(acc - ece) on calibration-pool SELECTION half",
                      "best_epoch": best_epoch, "history": sel_history,
                      "pool": {"sel": len(sel_items), "cal": len(cal_items)}},
        "soft_targets": True,
        "sample_spec": ({"path": args.sample_spec,
                         "weights": (spec or {}).get("weights"),
                         "subtype_boost": (spec or {}).get("subtype_boost")}
                        if spec is not None else None),
        "hours": round((time.time() - t0) / 3600, 2),
    }

    # ─── Save final (Agent-loadable layout) ───
    sd = {k: v.half().contiguous().cpu() for k, v in model.state_dict().items()}
    save_file(sd, str(OUT_DIR / "model.safetensors"))
    model.encoder.config.save_pretrained(str(OUT_DIR / "encoder"))
    tok.save_pretrained(str(OUT_DIR / "tokenizer"))
    with open(OUT_DIR / "rl_agent_config.json", "w") as f:
        json.dump(cfg, f, indent=2)
    log(f"saved final model -> {OUT_DIR}")

    # ─── Verify through stock laya.Agent + full test sweep ───
    del optimizer, scaler, scheduler
    torch.cuda.empty_cache()
    log("\nLoading through stock laya.Agent for verification...")
    agent = Agent(str(OUT_DIR), device="cuda")

    accs, confs, corrects, lats = [], [], [], []
    for line in (DATA_DIR / "test.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        ex = json.loads(line)
        t0p = time.perf_counter()
        res = agent.predict(ex["state"], ex["questions"])
        dt = (time.perf_counter() - t0p) * 1000
        lats.append(dt)
        ans = res["answers"]["correction"]
        gold = ex["answers"]["correction"]
        keys = list(ex["questions"]["correction"]["criteria"].keys())
        p = [ans["probabilities"].get(k, 0.0) for k in keys]
        g = [gold["probabilities"].get(k, 0.0) for k in keys]
        pred_i, gold_i = keys.index(ans["choice"]), g.index(max(g))
        ok = float(pred_i == gold_i)
        accs.append(ok)
        corrects.append(ok)
        confs.append(max(p))

    import numpy as np
    agent_acc = float(np.mean(accs))
    agent_ece = float(ece_score(np.array(confs), np.array(corrects)))
    # C4/E0 pre-flight: the shipped calibrator must never be worse than the
    # raw model. With temperature[0]=1.0 this is trivially true; it fails loudly
    # if someone reintroduces a fitted temperature.
    raw_ece = float(test_m["ece"])
    assert agent_ece <= raw_ece + 0.01, (
        f"shipped temperature degrades ECE: agent {agent_ece:.4f} "
        f"vs raw {raw_ece:.4f} (temperature={cfg['temperature']})")
    lats.sort()
    report = {
        "model": OUT_DIR.name, "split": "test",
        "n": len(accs),
        "agent_accuracy": round(agent_acc, 4),
        "agent_ece": round(agent_ece, 4),
        "raw_test_metrics": {k: (round(v, 4) if isinstance(v, float) else v)
                             for k, v in test_m.items()},
        "val_metrics": {k: (round(v, 4) if isinstance(v, float) else v)
                        for k, v in val_m.items()},
        "temperature_choice": SHIP_TEMPERATURE,
        "temperature_fitted_diagnostic": round(fitted, 4),
        "temperature_fit_split": temp_src,
        "slice_temperatures": slice_temps,
        "selection": {"best_epoch": best_epoch,
                      "rule": "argmax(acc-ece) on calibration-pool selection half",
                      "history": sel_history},
        "pool_raw": pool_raw_m,
        "pool_calibrated": pool_cal_m,
        "pool_slices_calibrated": slice_cal,
        "sample_spec": args.sample_spec if spec is not None else None,
        "latency_p50_ms": round(lats[len(lats) // 2], 1),
        "latency_p95_ms": round(lats[int(len(lats) * 0.95)], 1),
        "hours": round((time.time() - t0) / 3600, 2),
    }
    with open(OUT_DIR / "eval_report.json", "w") as f:
        json.dump(report, f, indent=2)
    log(f"\nAGENT VERIFIED — test accuracy {agent_acc:.3f} | ECE {agent_ece:.3f} "
        f"| p50 {report['latency_p50_ms']}ms")
    log(f"report -> {OUT_DIR / 'eval_report.json'}")


if __name__ == "__main__":
    main()
