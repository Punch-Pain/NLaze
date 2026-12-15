# Datasets

NLaze's **source** training data is **not published in this repository**. This file records
where the data comes from so the mix is reproducible and licensing is documented.
**Generated derivatives** produced by this project (teacher outputs, converted
training files, band-repaired and v2 sets) **are published** at
[`punch-pain/NLaze-datasets`](https://huggingface.co/datasets/punch-pain/NLaze-datasets)
under CC BY-SA 4.0 — see [Generated datasets](#generated-datasets-published) below.

- Data files are stored locally under `data/external/`, pinned to upstream commits/tags
  and checksummed in `data/external/MANIFEST.sha256` (internal).
- The dataset build/validation scripts are internal; only the final training script
  ships with a release.
- Everything below was verified at source before use. No-license and
  non-commercial (NC) datasets were excluded.

## Sources

| Dataset | Upstream | License | Pin | Used for |
|---|---|---|---|---|
| Self-synthesized pairs | generated (typo/path/NL synthesis) | ours | — | typo, path, intent |
| nl2bash-custom | HF `AnishJoshi/nl2bash-custom` | MIT (upstream data re-licensed MIT 2020; GPL-3.0 code unused) | pinned | NL → command |
| NL2SH-ALFA | `westenfelder/NL2SH-ALFA` | MIT | pinned | NL → command |
| bash-commands-dataset | HF `aelhalili/bash-commands-dataset` | MIT | `67a539a` | NL → command |
| linux-command-dataset | HF `mecha-org/linux-command-dataset` | Apache-2.0 | `d3883ec` | NL → command |
| Mistake-To-Meaning | HF `ProCreations/Mistake-To-Meaning` | MIT | `7426669` | typo |
| spell-correction | HF `torinriley/spell-correction` | MIT | `4dd6bd9` | typo |
| bash_history | HF `spignelon/bash_history` | MIT | `4683648` | path tokens |
| shell-cmd-instruct | HF `byroneverson/shell-cmd-instruct` | Apache-2.0 | `459157f` | NL → command |
| text-to-command-gemini | HF `sakkke/text-to-command-gemini` | MIT | `b18777b` | NL → command |
| Linux_Terminal_Commands_Dataset | HF `darkknight25/Linux_Terminal_Commands_Dataset` | MIT | `db137e2` | NL → command |
| nl2shell-training-v3 | HF `AryaYT/nl2shell-training-v3` | Apache-2.0 | `d6fc438` | NL → command (dedup-filtered) |
| Command_Generation | HF `neerajnarwal/Command_Generation` | Apache-2.0 | `ee16ec8` | NL → command (Linux-filtered) |
| common-misspellings | Wikimedia Commons / Wikipedia lists | CC BY-SA 4.0 | 2026-09-22 | typo |
| cli-1m | HF `carosh/cli-1m` | Apache-2.0 (card; per-row `license_spdx`, GPL/LGPL excluded upstream; tldr slice CC BY 4.0) | tag `v1.0-rc1` (`99be857`) + sha256 in `data/external/MANIFEST.sha256` | NL → command intents with flag golds (en/bash/permissive slice only) |
| tldr-pages | `tldr-pages/tldr` | CC BY 4.0 | `098d372` | path templates |
| typosquatting | `ecosyste-ms/typosquatting` | CC0 | `fd0bde9` | semantic fixes |
| thefuck rules | `nvbn/thefuck` | MIT | `c7e7e1d8` | flag/semantic fixes |

Evaluated and **not used**: kaggle-misspelled-words (conditional license,
upstream unlicensed), linlm-linux-commands (opaque provenance), nl-shell-multi
(attribution deferral), GitHub Typo Corpus (NC), plus every no-license dataset.

## Attribution

The source data above is used locally for training. **Generated derivatives are
redistributed** (see below), so carry: tldr-pages — CC BY 4.0; Wikipedia lists —
CC BY-SA 4.0 (share-alike: derivatives are published under CC BY-SA 4.0); plus the
MIT / Apache-2.0 / CC0 source notices for the remaining corpora.

## Generated datasets (published)

Published at [`punch-pain/NLaze-datasets`](https://huggingface.co/datasets/punch-pain/NLaze-datasets),
license **CC BY-SA 4.0** (share-alike via the Wikipedia-list rows; teacher outputs
additionally under the Granite model's Apache-2.0 terms). All were audited
2026-12-15 (structural pass: duplicates, gold-in-options, option counts, probs
normalisation — **0 defects in every set**; advisory warnings retained, see below).

| Dataset | What it is | Rows | Audit |
|---|---|---:|---|
| `teacher_out/` | Granite-4.2-8B soft targets over the combined corpus (Method D: numbered options, score the answer-number token; 3 rotations, `stable` flag) | 51,501 (207 shards) | `scripts/audit_dataset.py` pass; teacher/gold agreement 0.866 |
| `distill/train.jsonl` | RLCD conversion of `teacher_out`: gated soft targets, hard-gold fallback, danger one-hot | 51,501 | structural pass, 0 defects |
| `dataonly_fixed/train.jsonl` | Combined corpus with the flag-family smoothing band repaired (0.75–0.90 → 0.94–0.98; research H6) | 51,501 | structural pass, 0 defects |
| `v2/train.jsonl` | Hard retriever distractors (70%) + replay (30%) + unused flag/safety pairs at k=7 | pending build | pending; GPU intent-label audit also pending |

SHA-256 (uploaded files): `distill/train.jsonl`
`1cd339c975244d030dd84c535e0ba60aee369e8400939d759f3ec88fe90ca7c0`;
`dataonly_fixed/train.jsonl`
`8c69748d0d5b676af5c1f63260ffa9a273ab25ef3cc8813eb705150e9e2d6e5e`;
`teacher_out/` concatenated shards
`3ace078e359400c0e8b612a2ae64069490dd8b4feef01563ce85944009e072da`.

Not uploaded: `data/combined/` itself (direct redistribution of the external
corpora above) and the verbatim `val`/`test` copies inside the derivative sets.

Data-quality policy: following Anthropic's *Pretraining Data Can Play a Large
Role in Misalignment* (2026-12-09) and the NLaze mapping in
`docs/archived_and_to_be_deleted/anthropic-data-quality-2026-12-15.md`, suspect rows are **replaced, not
deleted** (v2 hard distractors + verified flag rows); only structural defects
are removal criteria. Advisory findings retained in the published sets:
686 shell-idiom golds, 1,924 rows with a fragment distractor, 57 danger golds
classified HIGH (expected sentinel behaviour).

## Audit status of the source corpus (`data/combined`)

- **Validator contract:** `scripts/validate_dataset.py` (v4/v5 assertions,
  run after every build; see `data/combined/BUILD_LOG.md`).
- **Starvation audit:** `docs/dataset-audit.md` (2026-09-22) — command skew,
  typo/path/flag coverage gaps; addressed by the v5 build.
- **Structural audit (2026-12-15):** 51,501 train rows (intent 30,201 / typo
  11,617 / path 8,314 / danger 1,369); 0 duplicate inputs, 0 missing golds,
  0 bad option counts, 0 duplicate options, 0 malformed probs, 0 empty inputs.
- **Pending:** GPU intent-label audit (`scripts/audit_intent_labels.py`) —
  suspect `intent|mined` labels where incumbent + v5 confidently disagree
  with gold; handled by replacement in v2, not deletion.

## Evaluation data (internal, pending review)

The per-type A/B report (v1 vs v2) and the external probe suite (145
hand-authored held-out items) with its raw results are kept internal under
`docs/`. Reviewed, identifier-pruned markdown summaries will be published in
`reports/`. The probe suite is deliberately excluded from training data.
