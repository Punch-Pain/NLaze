# Game-changers for NLaze — verified candidates (2026-12-15)

Subagent dispatch failed (free-tier limit); researched in-session via arXiv
abstracts + one new measurement on this repo. Only techniques with large
reported effects in analogous settings are listed as game-changers; the rest
of the previous lists (LoCa, skew-KL, Dirichlet calibration, rotation-averaged
targets) remain gated improvements, not game-changers.

## New measurement: retriever gold recall (missed by prior audits)

`retrieve_candidates` on a random 1,000-row test sample (seed 42):
**gold-in-shortlist 0.8%** (typo 3.6%, path 0.6%, intent 0%, danger 0%).
The retriever repairs the head token (and argv[1]/[2] for git/docker/pip) but
not flags/args deeper in the line: `find . -maxdeptH ...` → `file/free/head ...`,
`fossil add` → `[]`, `dump backup.tar` → `zdump/du/grep/cp`. Intent rows are
NL→command pairs the retriever cannot generate by design.

Caveat: the test distribution ≠ serving distribution (serving inputs are failed
commands, mostly head/path typos where the retriever works — sandbox E2E
26/26). But flag-typo failures at serving get garbage head-swap suggestions
today. This is the largest serving-side gap found since the harness audits.

## Ranked game-changers

### 1. Checkpoint averaging (model soups / SWA) — cheapest, do first
- Wortsman et al., *Model Soups* (arXiv:2203.05482): averaging fine-tuned
  weights beats the best single model in a hyperparameter sweep; ViT-G soup
  90.94% ImageNet top-1 (SOTA at the time); gains extend OOD and zero-shot.
- Izmailov et al., *Averaging Weights Leads to Wider Optima and Better
  Generalization* (arXiv:1803.05407): SWA along the SGD trajectory finds
  flatter minima, improves test accuracy across CIFAR-10/100/ImageNet,
  ~no computational overhead.
- NLaze fit: average dataonly ep3+ep4 (same lineage/basin) and later
  fine-tune checkpoints; greedy-soup selection (add a checkpoint only if the
  selection-half score improves). Directly defuses the 161-item selection
  noise — no selection needed for ingredients already trained.
- Cost: minutes of GPU. Kill criterion: soup ≤ best single checkpoint paired
  on the 6,438-item test. Caveat: ep4 is overfit (loss 0.011); greedy soup
  exists precisely to reject bad ingredients.

### 2. Retriever flag/arg repair (gold recall)
- Principle: hard-negative retrieval (DPR, arXiv:2004.04906; ANCE,
  arXiv:2007.00808) — systems fail on near-misses, not random negatives.
  NLaze v2 already applies this training-side; serving-side retriever does not.
- NLaze fit: index flag names per command at index build (read-only
  `--help`/man scrape, same trust model as the PATH scan); fuzzy-repair flag
  tokens; when the head resolves and the defect is deeper, stop proposing
  head swaps (return flag repairs or `[]`).
- Cost: engineering, no GPU. Kill criterion: typo-slice gold-in-shortlist
  stays <50% on the 1,000-row sample after flag repair.

### 3. Permutation-invariant candidate scoring
- Lee et al., *Set Transformer* (arXiv:1810.00825): attention-based
  permutation-invariant set encoding (ISAB/PMA blocks).
- NLaze fit: score each candidate independently with a shared encoder
  (input × candidate), no option order — flip rate becomes 0% by
  construction, replacing 3-rotation averaging (+2.77pp, arm2) and its 3×
  serving cost. Internal evidence is stronger than external: arm2 measured
  +11.7pp recency bias and 26.4% rotation flips on v5.
- Cost: architecture change + retrain (~4 h GPU). Kill criterion: invariant
  model ≤ rotation-averaged current model paired on test.

### 4. Confident learning at scale (label cleaning)
- Northcutt et al., *Confident Learning* (arXiv:1911.00068): finds label
  errors in presumed-clean MNIST; quantifies ImageNet ontological overlap
  (645 "missile" images mislabeled as parent "projectile"); cleaning before
  training moderately increases ResNet accuracy.
- NLaze fit: intent|mined (2,914 train rows) — incumbent confidently disagrees
  with gold on 1,007 (34%, inflated by v2 distractor change), both-models on
  378 (dropped). Full cross-validated cleanlab needs k-fold retrains;
  three-model disagreement (v5 + incumbent + fine-tuned) is the cheap proxy.
- Game-changing only if true label-error rate >~10%. Kill criterion:
  cross-validated estimate <5% ⇒ stop, keep both-models rule.

## Missed errors found today

1. **Retriever gold recall ~0 on test distribution** (above) — prior E2E only
   exercised head/path/subcommand typos.
2. **E1 retention criterion is vacuous**: temperature scaling preserves argmax
   by construction, so "argmax retention at T=4" can never fail. The entropy
   screen alone cannot validate distillation; only the downstream ablation can.
3. **Soup ingredient selection on 161 items would overfit the selection half**
   if done naively — use greedy soup on selection, confirm paired on test.

## Rejected as game-changers (remain gated improvements)

LoCa rectification, skew-KL/GKD loss, Dirichlet calibration, rotation-averaged
corpus targets (~28 h GPU), full CV cleanlab (unless #4's estimate justifies
it), weights re-hash at boot (accepted limitation). Context conditioning
(spec §5.3) is likely the largest *model* win but is a v7 architecture change,
not a technique that can be dropped into 6.1.
