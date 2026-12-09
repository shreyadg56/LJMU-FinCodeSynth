# Reproducing Phase 1 (1A → 1F)

Everything in Phase 1 is a deterministic program over pinned inputs. This page lists the environment, the seeds,
the ordered commands and how to check that a rebuild is byte-identical to the frozen release.

## 1. Environment

| Item | Value (as recorded in every artefact's `environment` block) |
|---|---|
| Python | CPython 3.13.5 (`.venv-py313`) |
| Libraries | pinned in `requirements-phase1.txt`: pandas 3.0.3, numpy 2.5.1, pyarrow 24.0.0, sqlparse 0.6.1, PyYAML 6.0.2, nbformat 5.10.4, nbclient 0.10.2, ipykernel 6.29.5, pytest 8.3.5, requests 2.32.4 (jsonschema arrives with nbformat) |
| SQLite | 3.49.1 (bundled with Python) |
| Platform used | macOS arm64. The sandbox's Linux-only limits (`RLIMIT_AS`, thread cap) are untested. |
| Not needed | matplotlib, scikit-learn, scipy. Figures are stdlib SVG (`fincode_synth.eda.svgchart`). |

```bash
python3.13 -m venv .venv-py313
.venv-py313/bin/pip install -r requirements-phase1.txt
export PYTHONPATH=src            # every command below runs from the repository root
```

Each artefact records the git commit, `dirty` (any tracked change) and `code_dirty` (changes under `src/`,
`configs/`, `tests/` or the requirement files). `curation.run` refuses to freeze when `code_dirty` is true, so the
manifest always names the code that produced it.

## 2. Seeds

| Step | Seed | Where |
|---|---|---|
| v1 generator (audited in 1A) | 42 | `fincode_synth.data.generate_synthetic_dataset` |
| 1C synthetic v2 | 20260101 (+ a stable per-database offset) | `synthetic_v2.generate --seed` |
| 1D paired benchmark | 20260201 | `paired.generate --seed` |
| 1E curation (quotas, sampling, splits) | 20261208 | `configs/dataset_splits.yaml` |

## 3. Commands in order

Runtimes are wall-clock on an Apple-silicon laptop. Only the steps re-run while finalising Phase 1 are timed.

### 1A – audit of the v1 corpus
```bash
.venv-py313/bin/python -m fincode_synth.audit.v1_lineage --root . --regenerate   # byte-exact replay of the v1 generator
.venv-py313/bin/python -m fincode_synth.audit.dataset_audit --root . --out reports/phase1a
.venv-py313/bin/python -m fincode_synth.audit.notebook notebooks/01_existing_dataset_audit.ipynb
```

### 1B – public-source ingestion
Each ingester has `download`, `transform`, `profile` (and `all`) subcommands. It writes raw files to the git-ignored
`data/raw/<source>/`, records to `data/interim/<source>/` and provenance to `data/manifests/<source>.json`.
```bash
for s in spider finch conala mbpp ds1000 uci_retail finqa; do
  .venv-py313/bin/python -m fincode_synth.ingest.$s all
done
SEC_USER_AGENT="Your Name your.email@example.org" .venv-py313/bin/python -m fincode_synth.ingest.sec_fsds all
.venv-py313/bin/python -m fincode_synth.ingest.sql_overlap      # cross-source overlap (input to 1E)
.venv-py313/bin/python -m fincode_synth.ingest.sql_report       # SQL figures and summary
.venv-py313/bin/python -m fincode_synth.ingest.py_report        # Python / real-world report
.venv-py313/bin/python -m fincode_synth.ingest.booksql manifest  # manifest-only sources
.venv-py313/bin/python -m fincode_synth.ingest.bird manifest
.venv-py313/bin/python -m fincode_synth.ingest.arcade manifest
```

Network notes:
* The SEC requires a declared contact in `SEC_USER_AGENT`.
* Behind a TLS-inspecting proxy, set `REQUESTS_CA_BUNDLE`, or let `ingest.base` assemble
  `data/interim/ca-bundle.pem` from `SSL_CERT_FILE`/`NODE_EXTRA_CA_CERTS`.
* The corporate gateway used during Phase 1 blocked the FINCH and Spider SQLite databases, BIRD `minidev.zip` and
  the official UCI zip. UCI was taken from a pinned Hugging Face mirror verified against the UCI metadata
  (`data/manifests/uci_online_retail_ii.json`). Where the databases are reachable, the ingesters' `download` and
  `verify-local` subcommands fetch and check them. Execution-based validation of external gold SQL then becomes
  possible (LIMITATIONS §1).
* BookSQL is gated: accept its terms on Hugging Face first. FINCH contains its rows.

### 1C – synthetic v2 (≈ 1 min)
```bash
.venv-py313/bin/python -m fincode_synth.synthetic_v2.generate      # 8 databases, 562 families, 4,280 records
```

### 1D – paired real-world benchmark (≈ 2 min; needs the 1B UCI and SEC interim data)
```bash
.venv-py313/bin/python -m fincode_synth.paired.generate            # UCI + SEC, 191 families, 1,652 records
```

Both generators validate every family against its independent oracle on every listed fixture, in the sandbox.
They reject a family that fails any gate, including `label_grounding`. They write `generation_manifest.json` with
SHA-256 values for every output.

### 1E – gates, de-duplication, partitioning, leakage check, freeze (≈ 6 min; ≈ 2 min of it re-executing internal references)
```bash
.venv-py313/bin/python -m fincode_synth.curation.run               # writes data/curated/v2.0 and reports/phase1e
```
The run aborts before freezing (exit 2) if the leakage acceptance check finds any overlap. It exits with 4 if the
code tree is dirty; `--allow-dirty` overrides this, and the override is recorded.

### 1F – EDA and documentation (≈ 40 s; notebook a few seconds)
```bash
.venv-py313/bin/python -m fincode_synth.eda.curated_eda            # reports/phase1f: statistics, tables, figures, EDA_Report.md
.venv-py313/bin/python -m fincode_synth.audit.notebook notebooks/02_curated_dataset_eda.ipynb  # executes in place with nbclient
```

### Tests
```bash
.venv-py313/bin/python -m pytest -q tests/
```
The suite includes the sandbox exploit regressions and a JSON Schema check of every frozen record.

## 4. Verifying a rebuild

```bash
# rebuild the licence-restricted external records (FINCH, Spider, CoNaLa, MBPP, DS-1000) from data/interim
.venv-py313/bin/python -m fincode_synth.curation.freeze --rebuild-external
# recompute every file, slice, record, config and internal-input hash
.venv-py313/bin/python -m fincode_synth.curation.freeze --verify --external --require-inputs
```

`--verify` checks:
* `content_sha256`;
* the four configuration hashes;
* every file's SHA-256 and record count;
* every per-slice `[task_id, record SHA-256]` pair;
* the view id lists.

`--external` also re-derives each external record and compares it with its id manifest. `--require-inputs` also
requires the pinned internal inputs (`tasks.jsonl` and every fixture file) to be present and unchanged. Without it,
a fresh clone that has not yet run 1C/1D reports them as missing but still passes.

Determinism has been checked three times:
* three 1E runs produced the same `content_sha256`; the first two were compared file by file and are byte-identical
  except for timing and environment fields;
* the independent review rebuilt synthetic v2, the paired benchmark and the full curation in a clean clone and got
  byte-identical outputs (`reports/phase1_review/Phase1_Verification_Report.md`, check 2);
* the sandbox hardening reproduced all 9,093 internal reference × fixture results byte for byte.

## 5. What is git-ignored and how it comes back

| Path | Contents | Regenerated by |
|---|---|---|
| `data/raw/<source>/` | downloaded public data | 1B `download` |
| `data/interim/` | normalised 1B records, profiles, CA bundle | 1B `transform` |
| `data/synthetic/v2/tasks.jsonl`, `fixtures/**/*.{csv,sqlite}` | synthetic records and fixtures | 1C (hashes in `generation_manifest.json` and `FROZEN_MANIFEST.json` `inputs_sha256`) |
| `data/paired/tasks.jsonl`, `fixtures/**/*.{csv,sqlite}` | paired records and fixtures | 1D (same) |
| `data/curated/v2.0/_external/` | rebuilt external curated records | `curation.freeze --rebuild-external` |
