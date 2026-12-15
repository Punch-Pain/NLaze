# v6.1 evaluation — E1 result and technique viability (2026-12-15)

Independent verification of the two external suggestion lists against this repo,
plus the E1 teacher-temperature sweep run today (CPU, parallel with the v2
fine-tune). Companion: `docs/research-v6-audit-2026-11-29.md`,
`docs/anthropic-data-quality-2026-12-15.md`.

## E1 — teacher-temperature sweep (DONE, free)

From cached `teacher_probs` in `data/teacher_out` (51,501 rows):
`z = log(p)`, `p_T = softmax(z/T)`. Gate-passed = stable ∧ argmax==gold (40,610 rows).

| T | entropy (all) | entropy (gate) | argmax retention | mean max p |
|---:|---:|---:|---:|---:|
| 1 | 0.259 bits | 0.140 bits | 1.000 | 0.939 |
| 2 | 0.851 bits | 0.682 bits | 1.000 | 0.826 |
| 4 | 1.950 bits | 1.852 bits | 1.000 | 0.564 |
| 8 | 2.573 bits | 2.545 bits | 1.000 | 0.334 |

**Verdict: passes the 0.8-bit screen at T=4, but the screen is weak.**
Argmax retention is mathematically guaranteed under temperature scaling
(softmax(z/T) preserves argmax for any T>0), so that half of E1 is vacuous.
Entropy at T=4 measures spread, not usefulness — the spread may be position
noise (arm2) rather than dark knowledge. E1 is a *necessary* gate (no entropy
⇒ no dark knowledge ⇒ stop), not a sufficient one. Passing it means
distillation is **not ruled out**, not that it works. The deciding experiment
remains the downstream ablation: T=4 soft targets vs T=1 vs data-only, paired.

## Verification of the external lists — what holds, what doesn't

| claim | verdict | evidence |
|---|---|---|
| Selection noise overstated for paired comparisons | **Correct in principle** | ep3 vs ep4 acc diff is 4 net items (132 vs 128/161); score diff is mostly ECE (0.105 vs 0.145). Paired McNemar on the selection half is queued on GPU after the fine-tune (CPU attempt timed out). ep3 vs ep2 (0.714 vs 0.711) is genuinely noise. |
| E1 0.8-bit threshold is heuristic, not law | **Correct** | See above: retention vacuous, entropy ≠ signal. |
| Pool enlargement assumes a generator that may not exist | **Correct** | No script writes `calibration_pool.jsonl` (grep: references only). Enlargement needs a new generator; fallback = bootstrap CIs on 161 + paired 6,438-item test as primary metric. The arm2 470-item pool (`probe_suite.jsonl`) exists as a second instrument. |
| No serving-metric eval for v6.1 | **Correct** | Queued after fine-tune: 3-rotation paired eval across v5/v6/v6.1-ep3/fine-tuned (~15 min GPU). |
| 1,007 incumbent disagreements remain | **Correct, with nuance** | Incumbent was trained on v1 distractors; v2 hard distractors inflate disagreement. Both-models rule (378 dropped) is the conservative interim. |
| Daemon lifecycle gaps | **Was correct; now fixed** | `doctor --fix` + `init --enable` committed (`ddd32f7`, 369 tests). |
| Weights trusted from update | **Correct; accepted** | Documented limitation (spec §9bis). Optional size+prefix check deferred post-6.1. |

## Technique viability (fit into 6.1)

| technique | verdict | when |
|---|---|---|
| Teacher-T sweep (E1) | **Done.** Not ruled out, not validated. | — |
| LoCa rectification | Sound; removes the binary-gate ceiling. Needs converter change + ~4 h GPU run. | Only if ablation shows soft targets help at all |
| Skew-KL / GKD (JSD) loss | Sound for a 421M student vs 8.8B teacher; riskiest (RLCD loss surgery in `train.py`). | Only if E1-ablation passes AND data-only loses |
| Dirichlet/vector calibration + shrinkage | Sound; per-slice T spread (0.5–2.34) is class-wise. Needs enlarged pool first. Interim T=1.0 already ships. | After pool decision |
| Cleanlab-style audit | Both-models rule done (378 dropped). Full CV cleanlab = k-fold retrains. | Delayed; only if intent still bottleneck after fine-tune |
| Rotation-averaged corpus targets (7 rot) | Most expensive (~28 h GPU). Serving already averages at inference. | Delayed/gated; only if ablation justifies |
| Weights size+prefix check | Cheap insurance, schema change to manifest. | Deferred post-6.1 |

## Plan from here

1. **Now (done):** E1 sweep; daemon lifecycle (`doctor --fix`, `init --enable`).
2. **Fine-tune finishes** (~1 h): v2 audited data, from ep3 best, guard at 0.714.
3. **GPU queue, in order:** paired selection-half McNemar (ep3 vs ep4 vs fine-tuned)
   → serving-metric 3-rotation eval (v5/v6/v6.1/fine-tuned, paired on 6,438 test)
   → calibration decision (bootstrap CIs on 161; enlarged pool only if a
   generator is built).
4. **Upload winner as v6.1** (separate HF entry + manifest + model card).
5. **Gated:** LoCa → skew-KL → rotation-averaged targets, only if a T=4-soft
   ablation beats data-only paired. Otherwise distillation stays rejected and
   v6.1 data-only is the model.
