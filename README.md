# FinCodeSynth Code and Dataset Package

This package accompanies the Master's thesis **FinCodeSynth - Natural Language-Driven Code Generation for Financial Data Pipelines**. It contains the Phase 1 curated dataset (v2.0), the original synthetic finance dataset (v1), model training scripts, baseline models, and an evaluation harness for natural-language-to-code generation over Python/Pandas and SQL financial data pipeline tasks.

The dataset is public-safe. It contains no customer data, proprietary financial records or confidential institutional data.

## Phase 1 – dataset curation (v2.0)

Phase 1 replaces the original synthetic corpus (v1, kept below unchanged) with **FinCodeSynth curated v2.0**: a
frozen, leakage-checked NL→SQL and NL→Pandas benchmark. It combines public sources, a redesigned synthetic
generator and a paired real-world benchmark. Every internal record has independent-oracle expected outputs.

| | |
|---|---|
| Records | **26,573** (21,854 SQL · 4,719 Python/Pandas); 17,490 financial |
| Partitions | train 20,182 · validation 1,980 · test 4,411 |
| Evaluation slices | `unseen_schema` 1,660 · `unseen_template` 524 · `in_distribution` 284 · `paired_real_world` 1,652 · `external` 1,117; views `paraphrase` 1,204 · `financial_edge_case` 2,614 |
| Sources | Spider 7,152 · FINCH 11,736 · CoNaLa 508 · MBPP 954 · DS-1000 291 · synthetic v2 4,280 · paired UCI/SEC 1,652 |
| Quality | 13 gates per record; all 5,932 internal references re-executed and equal to the oracle; 613 leakage checks, 0 overlaps |
| Release | `data/curated/v2.0/FROZEN_MANIFEST.json`, `content_sha256 92e475e8…e53b` |

Deliverables, each with its code and evidence:

| | Deliverable | Code | Evidence |
|---|---|---|---|
| 1A | Audit of the v1 corpus | `fincode_synth.audit` | `reports/phase1a/`, `notebooks/01_existing_dataset_audit.ipynb` |
| 1B | Public-source ingestion and manifests | `fincode_synth.ingest` | `data/manifests/`, `reports/phase1b/` |
| 1C | Synthetic v2 generator (8 financial databases) | `fincode_synth.synthetic_v2` | `data/synthetic/v2/`, `reports/phase1c/` |
| 1D | Paired SQL/Pandas benchmark on UCI Online Retail II and SEC FSDS | `fincode_synth.paired` | `data/paired/`, `reports/phase1d/` |
| 1E | Gates, de-duplication, leakage-safe partitioning, freeze | `fincode_synth.curation` | `data/curated/v2.0/`, `reports/phase1e/` |
| 1F | EDA and documentation | `fincode_synth.eda` | `reports/phase1f/`, `notebooks/02_curated_dataset_eda.ipynb`, `docs/phase1/` |
| – | Independent verification | – | `reports/phase1_review/` |

Quick start (Python 3.13; commands from the repository root):

```bash
python3.13 -m venv .venv-py313 && .venv-py313/bin/pip install -r requirements-phase1.txt
export PYTHONPATH=src
.venv-py313/bin/python -m fincode_synth.curation.freeze --rebuild-external   # rebuild licence-restricted records from data/interim
.venv-py313/bin/python -m fincode_synth.curation.freeze --verify --external  # check every hash of the release
.venv-py313/bin/python -m pytest -q tests/
```

```python
from fincode_synth.curation.load import iter_curated, load_slice
from fincode_synth.common.records import model_input
train = list(iter_curated(partition="train", language="sql"))
test = load_slice("unseen_schema")
prompt = model_input(test[0])      # the only fields a model may see
```

Documentation (`docs/phase1/`):
* [`DESIGN.md`](docs/phase1/DESIGN.md) – engineering contract;
* [`METHODOLOGY.md`](docs/phase1/METHODOLOGY.md) – thesis Ch. 3 §3.4–3.6 and Ch. 4 §4.4;
* [`DATASET_CARD_v2.md`](docs/phase1/DATASET_CARD_v2.md);
* [`DATASET_MANIFEST.md`](docs/phase1/DATASET_MANIFEST.md) – Appendix D;
* [`SAMPLE_RECORDS.md`](docs/phase1/SAMPLE_RECORDS.md) – Appendix B;
* [`REPRODUCIBILITY.md`](docs/phase1/REPRODUCIBILITY.md);
* [`LIMITATIONS.md`](docs/phase1/LIMITATIONS.md);
* [`THESIS_EVIDENCE_MAP.md`](docs/phase1/THESIS_EVIDENCE_MAP.md) – marker feedback → evidence.

The EDA is [`reports/phase1f/EDA_Report.md`](reports/phase1f/EDA_Report.md). Third-party licences are in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). External benchmark content (FINCH, Spider, CoNaLa, MBPP,
DS-1000) is not committed: the release stores ids and hashes and rebuilds the records from a local download.

## Phase 2 – experiments on v2.0

Models are scored by execution with `fincode_synth.evaluation.v2_harness`. Each predicted program runs in the
sandbox on every test fixture of a record and is compared with the stored independent-oracle output (DESIGN.md
§5). Environment: `requirements-phase2.txt`.

| # | Experiment | Result | Report |
|---|---|---|---|
| 1 | TF-IDF retrieval baseline (the v1 baseline idea): copy the most similar training program, using general, finance or all training pools and intent or intent + schema text | **0.0% execution accuracy** and 0.0% exact match on all 3,294 executable test records, in all 6 configurations (3 corpora × 2 text views). The same baseline scores 74.9% exact match on the v1 split, where 923 of 1,200 test records have their reference in training. | [`reports/phase2/retrieval_baseline/`](reports/phase2/retrieval_baseline/Retrieval_Baseline_Report.md) |
| 2 | CodeT5-small: general-data (G) vs finance-adapted (F, matched budget) × basic vs enhanced schema grounding; learning rate chosen on validation; greedy first candidate | Shared internal test set (3,294 tasks): 0–9 passes per configuration (**≤ 0.3% FC**); F-basic vs G-basic 9 vs 1 (McNemar p = 0.02); no grounding effect. FINCH SQL slice by gold execution (479 tasks with non-degenerate golds; constant-query floor ≤ 2): G-basic 91, F-basic 66, F-enh 63, R0 0 passes – finance adaptation is a significant regression there. 2,274 of the 3,294 shared-set references exceed the 256-token target cap (a known limitation; every pass is on a task that fits). Syntax validity is only 33–53% across all 4,411 test records. | [`reports/phase2/codet5/`](reports/phase2/codet5/Experiments_Results_Report.md), [PDF](reports/phase2/CodeT5_Experiments_Results.pdf) |

```bash
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.models.retrieval_v2 --out reports/phase2/retrieval_baseline
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.models.codet5_exp tune --lrs 5e-5 2e-4 5e-4 --steps 300
scripts/phase2_codet5.sh 5e-4 1000      # train, predict, score, analyse (checkpoints in git-ignored artifacts/)
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.models.codet5_analysis   # regenerate tables/figures/PDF only
```

Protocol: [`docs/phase1b/BENCHMARK_PROTOCOL.md`](docs/phase1b/BENCHMARK_PROTOCOL.md). FINCH execution scoring:
[`reports/phase2/finch_gold/`](reports/phase2/finch_gold/finch_gold_summary.json). Thesis evidence pack (feedback
response sheet, revision plan, evidence notes, results, citation audit):
[`reports/thesis/`](reports/thesis/README.md).

## v1 package (original thesis submission)

The rest of this README describes the original **v1** package: 8,000 template-generated records with a random
70/15/15 split. v1 is kept unchanged as a development fixture and in-template baseline. The Phase 1A audit
(`reports/phase1a/Dataset_Audit_Report.md`) shows why it is not used as the headline benchmark: 923 of 1,200 test
records have an exact reference in training. Its dataset card is `docs/DATASET_CARD.md`.

### Contents (v1)

```text
FinCodeSynth_Code_Dataset_20260510/
|-- data/
|   |-- raw/csv/                         # Synthetic financial tables for execution tests
|   |-- raw/finance_fixture.db            # SQLite database built from synthetic CSVs
|   |-- processed/fincode_sql.jsonl       # 5,000 NL-to-SQL examples
|   |-- processed/fincode_python.jsonl    # 3,000 NL-to-Pandas examples
|   |-- processed/fincode_all.jsonl       # 8,000 combined examples
|   `-- splits/                           # 70/15/15 train, validation and test splits
|-- src/fincode_synth/
|   |-- data/generate_synthetic_dataset.py
|   |-- evaluation/metrics.py
|   |-- evaluation/evaluate.py
|   `-- models/
|       |-- baseline_retrieval.py
|       |-- train_codet5.py
|       `-- infer_codet5.py
|-- docs/
|-- notebooks/
`-- tests/
```

### Quick start (v1)

Create an environment and install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

Regenerate the dataset if needed:

```bash
python -m fincode_synth.data.generate_synthetic_dataset --output-dir . --sql-count 5000 --python-count 3000 --seed 42
```

Run the TF-IDF retrieval baseline:

```bash
python -m fincode_synth.models.baseline_retrieval \
  --train data/splits/train.jsonl \
  --test data/splits/test.jsonl \
  --output outputs/retrieval_predictions.jsonl
```

Evaluate predictions:

```bash
python -m fincode_synth.evaluation.evaluate \
  --gold data/splits/test.jsonl \
  --predictions outputs/retrieval_predictions.jsonl \
  --sqlite-db data/raw/finance_fixture.db \
  --output outputs/evaluation_report.json
```

Fine-tune CodeT5, optional and GPU recommended:

```bash
python -m fincode_synth.models.train_codet5 \
  --train data/splits/train.jsonl \
  --validation data/splits/validation.jsonl \
  --model-name Salesforce/codet5-small \
  --output-dir outputs/codet5-fincode \
  --epochs 3 \
  --batch-size 8
```

Generate predictions from a fine-tuned model:

```bash
python -m fincode_synth.models.infer_codet5 \
  --model-dir outputs/codet5-fincode \
  --input data/splits/test.jsonl \
  --output outputs/codet5_predictions.jsonl
```

### Dataset fields (v1)

Each JSONL record includes:

- `id`: stable example identifier.
- `language`: `sql` or `python`.
- `intent`: natural-language analyst request.
- `rewritten_intent`: normalised or clarified intent.
- `code`: target SQL query or Python/Pandas snippet.
- `domain`: finance.
- `task_type`: aggregation, cleaning, validation, joining, risk, reporting, and similar pipeline classes.
- `difficulty`: basic, intermediate, or advanced.
- `schema_context`: table and column context needed by schema-aware models.
- `tags`: searchable metadata tags.

### Academic note (v1)

The thesis proposal refers to public data collection from sources such as CoNaLa, MBPP, Spider, Stack Overflow, GitHub and Kaggle. This package provides a synthetic thesis-ready dataset and reproducible code scaffold. Before making claims based on real-world institutional performance, replace or augment these synthetic examples with supervisor-approved public datasets or institution-approved datasets, then rerun the training and evaluation pipeline.
