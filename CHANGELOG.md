# Changelog — NLaze models

One entry per model version, oldest first (append new versions at the end):
what changed vs the previous version, what it scored, what it failed at.
Research that prompted each change lives in `RESEARCH.md`. Harness-only
changes are listed under the model they shipped with.

## v1 — first trained model

- **Changed:** first fine-tune of the Laya base on limited synthetic data
  (typo/path/NL synthesis), RLCD recipe.
- **Scores:** reported acc 0.988 / ECE 0.0017 — on an earlier 4,744-item
  eval set, not comparable to later 6,438-item numbers.
- **Failed:** train/test overlap inflated the score; degenerate confidence
  (`ce 0.0000` in train log). Why it was built this way: fastest path to a
  working corrector; the overlap and calibration defects were found by the
  arm-1..5 audits and fixed in v2+ (sealed probe, selection/calibration split).

## v2

- Superseded. No reliable standalone score retained; kept for lineage only.

## v3

- **Changed vs v2:** lengthier run, OOD selection introduced.
- **Scores:** typo 95.6%, path 100%, danger 86.7% (per-slice, retrospective).
- **Failed:** intent/flag starved by the mix.

## v4

- **Changed vs v3:** intent/flag weakness expansion.
- **Scores:** intent 68→72%, flag 20→30% (vs v3); own-split acc 0.9487.
- **Failed:** weakness overshoot concentrated in intent (43% of train).

## v5 — `nlaze-base` (shipped baseline)

- **Changed vs v4:** B-r1 ratio spec (weakness reallocation), safety/flag
  data expansion, calibration-pool selection (ep2 chosen).
- **Scores:** test acc **0.9390**, agent ECE **0.0347**, raw ECE 0.0394,
  p50 18.8ms. Selection-half best score 0.746 (acc 0.826, ECE 0.080).
- **Failed:** flag-family cells 14pp underconfident (P_FLAG_BAND too soft —
  fixed in v6.1); danger behaviour is a sentinel lookup, not a concept
  (covered by the deterministic harness table instead).

## v6 — distilled student (rejected, not shipped as successor)

Base: `models/nlaze-distill`, Granite-4.2-8B teacher (Method D), gated soft
targets, ep4 selected.

- **Changed vs v5:** teacher soft targets on gate-passed rows, hard gold
  elsewhere; danger kept one-hot (teacher cannot prefer the sentinel).
- **Scores:** test acc 0.9424 vs v5 0.9390 (**+22 items, McNemar p=0.173 —
  not significant**); raw ECE 0.0316 (better); agent ECE 0.0563 (worse —
  fitted T=1.69 on 164 OOD items); OOD pool regressed (danger 0.867→0.767,
  flag 0.750→0.679); p50 18.9ms.
- **Failed:** soft labels carried 0.23 bits at T=1 (label replacement, not
  dark knowledge); the real gain was the H6 smoothing repair, obtainable
  with no teacher. Verdict: distillation rejected; v6.1 is data-only.

## v6.1 — data-only refined student (training/fine-tune in progress)

Base: `models/nlaze-dataonly` (ep3 best) + fine-tune on audited v2 data.
Upload pending paired evaluation.

- **Changed:** no teacher. Source corpus with the flag-family smoothing band
  repaired (0.75–0.90 → 0.94–0.98, 11,889 rows) — v5 was 14pp underconfident
  on cells that are 99.7% accurate. Ships at temperature 1.0 (the fitted
  164-item temperature degraded ECE on v6; `train.py` now asserts
  calibrated ≤ raw ECE).
- **v2 fine-tune data:** hard retriever distractors (70% of rows), replay
  (30%), +688 flag / +165 safety rows at k=7, 378 suspect mined labels
  dropped (both-models confident disagreement).
- **Scores (selection half, n=161):** ep1 0.642 → ep2 0.711 → ep3 **0.714**
  (acc 0.820, ECE 0.105) → ep4 0.650 (overfit: train loss 0.011, ECE 0.145).
  Test-set paired scores pending.
- **Planned immediately after fine-tune:** checkpoint averaging (ep3+ep4+
  fine-tuned, greedy soup) and retriever flag-token repair. See RESEARCH.md.
- **Failed/stuck:** intent slice flat at 0.67 across ep1–ep3; intent|mined
  remains the bottleneck (43% of test errors in v6 analysis).

## v6.2 — spec only (not trained)

Planned changes (require pre-training edits, hence a new version):

- **Permutation-invariant candidate scoring** — score each candidate
  independently (shared encoder, no option order) instead of rotation
  averaging. Eliminates the 26% rotation flip rate by construction.
  (Set Transformer principle; see RESEARCH.md.)
- **Confident learning at scale** — cross-validated label audit of
  `intent|mined` before training, replacing suspect labels (not deleting).
- **Retriever gold-recall gate** — serving eval must report gold-in-shortlist
  on the serving distribution (head/path/flag typos), not only test-set
  single-order accuracy. Flag-token repair ships in 6.1 (below); 6.2 measures it.
- **Ablation protocol fix** — temperature-sweep "argmax retention" is vacuous
  (temperature preserves argmax by construction); distillation claims require
  a downstream paired ablation, not an entropy screen.

## Harness changes shipped alongside models (summary)

- v6 harness (with v5/v6): allowlist + deny list, danger hard veto (32/32
  arm4 bases, 90/90 variants), first-argument validity, 3-rotation serving.
- Serving stack (with v6.1): Rust `nlaze-hook` (0.70ms vs 63.5ms Python),
  dual-key root integrity manifest + boot gate + graceful reload, PATH
  candidate index, per-user decision log, pacman/rpm/deb hooks.
  See `docs/spec-v6-2026-11-08.md` v4 for the contract.
