# Research — what prompted each change

Rule: an entry exists only if it changed NLaze (model or harness). Each entry:
paper/research → what it prompted → the change → measured effect. Orphan
research with no NLaze change does not belong here.

## Laya RLCD recipe (convaiinnovations/laya fine-tune notebook)

- **Prompted:** v1 training.
- **Change:** Gaussian logit noise, proper-scoring reward (log+spherical+RPS),
  GRPO group baseline, soft CE, sigma anneal, AdamW split LRs, LBFGS
  temperature calibration. Ported to single 8GB GPU (micro-batch probe,
  grad accumulation, 8-bit AdamW).
- **Effect:** the recipe behind v1–v6.1. Known limit found later: the
  proper-scoring machinery is inert on near-one-hot targets (v6 audit H5).

## Internal arm audits 1–5 (bias / order / corruption / safety / gate)

- **Prompted:** harness design and v2+ fixes.
- **Change:** option-order is a first-class harness decision (arm2: +11.7pp
  recency, 26.4% flips → 3-rotation probability averaging at serving);
  danger table expanded to arm4's 32 canonical commands (arm4);
  selection/calibration split with sealed probe-v2 (arm1/3/5 protocol).
- **Effect:** serving +2.77pp from rotation averaging (arm2); danger
  coverage 17/32 → 32/32 bases + 90/90 variants, CI-gated.

## Teacher-selection research + bake-off (internal, 2026-10-13)

- **Prompted:** v6 distillation attempt.
- **Change:** Granite-4.2-8B-NVFP4 teacher; Method D scoring (numbered
  options in user turn, score the answer-number token) after list/PMI
  scoring measured 0.34–0.58 vs Method D 0.82 on 50 items; full 2,000-item
  bake-off macro 0.791 / micro 0.888.
- **Effect:** teacher usable on intent/typo/path/flag; danger 0.338
  (sentinel it cannot prefer) — danger stayed with the deterministic table.
  Pre-registered vetoes (danger ≥0.60, flip ≤0.10) were failed and not
  applied; v6 was rejected on paired testing anyway (see CHANGELOG v6).

## H6 finding — smoothing band miscalibration (internal, v6 audit)

- **Prompted:** v6.1 data-only design.
- **Change:** `P_FLAG_BAND` (0.75–0.90) applied to cells that are 99.7%
  accurate → repaired to (0.94–0.98) in `data/dataonly_fixed` (11,889 rows),
  no teacher involved.
- **Effect:** v5's flag-family ECE 0.14–0.16 was ~80% this one constant;
  v6's headline calibration "win" was this repair delivered by a teacher.

## Anthropic — Pretraining Data Can Play a Large Role in Misalignment (2026-12-09)

Goldman-Wetzler et al., Anthropic Alignment Science.
https://alignment.anthropic.com/2026/pretraining-misalignment/

- **Prompted:** v2 data policy.
- **Change:** replace-not-delete. Suspect mined labels and filler distractors
  are replaced with verified hard examples (retriever near-misses, flag
  pairs) keeping row count/order stable, instead of pruning rows outright.
  Structural defects (duplicates, missing gold, malformed probs) are the
  only deletion criteria.
- **Effect:** v2 dataset (52,354 rows) + 378 suspect labels dropped by the
  both-models audit pending replacement. Paper's mechanism: per-category
  classifiers flag high-risk docs → remove + replace with unflagged docs;
  effect scales with amount filtered; loss-masked warning prefixes undo
  most of the increase in their setting.

## Model soups / SWA — Wortsman et al. 2203.05482; Izmailov et al. 1803.05407

- **Prompted:** post-fine-tune checkpoint averaging for v6.1.
- **Change:** WiSE-FT interpolation ep3→ep5 (α=0.75 toward fine-tune) shipped
  as v6.1; greedy soup superseded (ep4 ingredient is overfit).
- **Effect (measured):** full test acc 0.9421 / ECE 0.029 (ep3: 0.9376/0.0226,
  ep5: 0.9414/0.0545); hard-distractor sample 0.969 (ep3: 0.528, ep5: 0.977).
  Papers: soup beats best single model in a sweep (ViT-G 90.94% ImageNet);
  SWA finds flatter minima, better generalization at ~no overhead.

## Set Transformer — Lee et al., arXiv:1810.00825 (spec for v6.2)

- **Prompted:** v6.2 permutation-invariant scoring spec.
- **Change (planned):** score each candidate independently with a shared
  encoder; no option order exists to exploit. Replaces 3-rotation averaging.
- **Effect:** pending (not trained). Internal evidence: arm2 measured
  +11.7pp recency bias, 26.4% rotation flips on v5.

## Confident Learning — Northcutt et al., arXiv:1911.00068 (spec for v6.2)

- **Prompted:** v6.2 label-cleaning spec.
- **Change (planned):** cross-validated confident-learning audit of
  `intent|mined` before training; replace (not delete) suspect labels.
- **Effect:** pending. Paper: finds label errors in presumed-clean MNIST,
  quantifies ImageNet overlap (645 missile→projectile), cleaning before
  training moderately improves ResNet accuracy. Interim: both-models rule
  dropped 378 suspects in v2.

## E1 teacher-temperature sweep (internal, 2026-12-15)

- **Prompted:** distillation go/no-go gate.
- **Change:** none to the model; result recorded here so the gate is not
  re-litigated. T=4 entropy 1.85 bits (passes the 0.8 screen), but argmax
  retention is vacuous — temperature scaling preserves argmax by
  construction, so retention can never fail. Entropy measures spread, not
  usefulness. Distillation claims now require a downstream paired ablation.
- **Effect:** distillation remains rejected unless a T=4-soft ablation beats
  data-only paired on test. LoCa / skew-KL / rotation-averaged targets are
  gated behind that ablation.
