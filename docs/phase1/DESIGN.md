# FinCodeSynth Phase 1 – Engineering Design and Data Contract

Status: working contract for Phase 1 (dataset selection, curation, validation and partitioning).
Scope: Option A – SQL **and** Python/Pandas.
Branch: `shreyadg56/phase1-dataset-curation`.

This document is the single source of truth for how Phase 1 artefacts are built. Every
definition here (keys, normalisation, execution, comparison, splitting) is implemented in code
under `src/fincode_synth/` and is cited by the reports, so the thesis can quote one definition.

## 1. Phase 1 deliverables

| ID | Deliverable | Code | Outputs |
|---|---|---|---|
| 1A | Existing dataset audit (v1) | `fincode_synth.audit` | `reports/phase1a/*`, `notebooks/01_existing_dataset_audit.ipynb` |
| 1B | Public dataset ingestion + manifests | `fincode_synth.ingest` | `data/raw/<source>/` (git-ignored), `data/manifests/<source>.json`, `reports/phase1b/*` |
| 1C | Synthetic v2 generator | `fincode_synth.synthetic_v2` | `data/synthetic/v2/*`, schema catalogue, business-rule dictionary |
| 1D | Paired SQL/Pandas financial benchmark | `fincode_synth.paired` | `data/paired/*`, task contracts, independent expected outputs |
| 1E | Validation, dedup, leakage-safe partitioning, freeze | `fincode_synth.curation` | `data/curated/v2.0/*`, `FROZEN_MANIFEST.json` |
| 1F | EDA + research documentation | `fincode_synth.eda` | `reports/phase1f/*`, notebooks, dataset cards, methodology |

The v1 corpus (`data/processed`, `data/splits`, `data/raw/csv`, `data/raw/finance_fixture.db`) is kept
unchanged as **FinCodeSynth Synthetic Dataset v1**: a reproducible development and in-template
baseline fixture. It is not the headline benchmark.

## 2. Environment

* Interpreter: Python 3.13 with pandas 3.0, numpy 2.x, pyarrow, openpyxl, PyYAML, nbformat,
  nbclient, ipykernel, pytest 8.3, sqlparse (see `requirements-phase1.txt`).
* matplotlib / scikit-learn / scipy are **not** required by Phase 1. Charts are written as SVG by
  `fincode_synth.eda.svgchart` (stdlib only), which keeps figures diff-able and dependency-free.
* SQLite is the execution dialect (Python's bundled SQLite, version recorded in every artefact).
* Every generated artefact records `fincode_synth.common.env.environment()`: Python, pandas,
  numpy, SQLite versions, platform, git commit, dirty flag, UTC timestamp, seed.

## 3. Conventions for code

* Modules are runnable as `python -m fincode_synth.<pkg>.<module> --help` (argparse).
* Deterministic: every random choice takes an explicit seed; outputs are sorted before writing;
  JSON is written with `sort_keys=True, ensure_ascii=False` and a trailing newline.
* No network access inside library code except `fincode_synth.ingest`.
* Tests are `unittest.TestCase` classes (runnable by pytest and by `python -m unittest`).
* Never lowercase identifiers, string literals, currency codes or account codes during
  normalisation. Case folding is applied only to SQL keywords.

## 4. Record keys and normalisation (used by 1A, 1E)

Implemented in `fincode_synth.common.normalize` and `fincode_synth.common.keys`.

| Key | Definition |
|---|---|
| `record_id` | the record identifier (`id` in v1, `task_id` in v2) |
| `content_without_id` | canonical JSON of the record minus its identifier |
| `code_exact` | the reference code string, byte for byte |
| `code_norm` | SQL: `sqlparse.format(code, keyword_case="upper", strip_comments=True, reindent=False)`, function names (identifier followed by `(`) upper-cased, whitespace collapsed and trailing `;` removed. Python: `ast.dump(ast.parse(code))` (formatting and comments removed) |
| `code_shape` | `code_exact` with ISO dates `\d{4}-\d{2}-\d{2}` → `<DATE>`, then numbers `(?<![A-Za-z_])\d+(?:\.\d+)?` → `<NUM>`, then whitespace collapsed. (Matches the Phase 1A definition: masks numeric and ISO-date literals, preserves everything else.) |
| `code_skeleton` | `code_shape` with string literals also masked (`'…'`/`"…"` → `<STR>`) |
| `code_struct` | operation skeleton: SQL – keywords/operators kept, identifiers → `<ID>`, literals masked; Python – AST node-type sequence with identifiers and constants masked |
| `intent_exact` | the natural-language request string |
| `intent_norm` | NFKC, lowercased **for NL only**, punctuation stripped, whitespace collapsed |
| `intent_template` | `intent_norm` with dates, numbers, quarter/month names and quoted values masked |
| `prompt_schema` | `intent_exact` + canonical JSON of the schema context (what a model actually sees) |
| `schema_id` | declared schema identifier |
| `generator_family` | v1: exact generator template recovered by replaying the seed-42 generator with a recording RNG (`fincode_synth.audit.v1_lineage`); v2: `template_family_id` |

Near-duplicates: character 5-gram MinHash (128 permutations: `hashlib.blake2b` base hash, then
`(a·h + b) mod (2³¹−1)` universal permutations vectorised with numpy) with LSH banding, every
candidate pair confirmed by exact shingle Jaccard ≥ 0.9 on intents and ≥ 0.9 on `code_norm`.

## 5. Sandboxed execution (used by 1A, 1C, 1D, 1E)

Implemented in `fincode_synth.execution`.

### 5.1 SQL – `sql_runner.run_sql(code, db_path, *, timeout_s=5.0, max_rows=200_000)`
* Connection: `sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)`.
* Memory cap (set before the authorizer): `SQLITE_LIMIT_LENGTH` = 50,000,000 bytes, the largest
  string, blob or row a statement may build (`SELECT length(randomblob(200000000))` fails with
  `string or blob too big`), and `SQLITE_LIMIT_SQL_LENGTH` = 1,000,000 bytes of statement text.
  This is a per-value cap, not a total memory cap.
* `set_authorizer`: allow only `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`,
  `SQLITE_RECURSIVE`; deny everything else (writes, ATTACH, PRAGMA, DDL, transactions).
* `set_progress_handler` every 1,000 VM instructions aborts after `timeout_s` wall-clock.
* Single statement only (a trailing `;` is allowed); results fetched up to `max_rows + 1` to set a
  `truncated` flag.

### 5.2 Python/Pandas – `py_runner.PythonSandbox`
Defence in depth inside one OS user account. Each layer is meant to stop what the previous one
misses; none of them is an OS-level security boundary on its own (see *Residual risk*).

* **Process model.** `PythonSandbox` starts one worker, `python -I -B _py_worker.py` (isolated
  mode, no bytecode writes), in its own process group, and talks to it in JSON lines over
  stdin/stdout. The worker is a *template*. It imports pandas, numpy, the allowed modules and the
  result converter. It runs a trusted warm-up that triggers pandas' lazy imports. It caches fixture
  tables. It never executes user code. For each job the template:
  1. applies the static policy (below);
  2. loads the job's tables into its cache (trusted code);
  3. creates a private job directory: empty in mode `frames`, or a fresh copy of the fixture
     directory in mode `v1_files`;
  4. calls `os.fork()`.

  The child runs the job, writes one JSON result to a private pipe and calls `os._exit`. Monkey
  patches, imports and any other state die with the child, so a job cannot affect later jobs. The
  template treats the child's answer as untrusted data: it keeps only known fields and attaches
  the job id itself. It kills the child with `SIGKILL` at `timeout_s` + 1 s (`Timeout`). It maps a
  child that dies to an error type: `SIGXCPU` or the CPU limit gives `Timeout`, any other
  `SIGKILL` gives `MemoryError`, and any other signal or exit without a result gives
  `WorkerCrash`. It then deletes the job directory. The parent also keeps a watchdog at
  `timeout_s` + 5 s. When it fires, the parent kills the worker's process group and restarts it.
  On restart and close the whole process group is killed.
* **Environment.** The worker gets only `PATH`, `LANG`/`LC_ALL` (default `C.UTF-8`), `TMPDIR`,
  `TZ=UTC0` and `OPENBLAS/OMP/MKL/VECLIB` thread counts of 1 (`py_runner.worker_env`). Nothing
  else is inherited: no credentials, no `HOME`, no `PYTHON*`. `TZ=UTC0` is a POSIX rule, not a
  zone file. After `fork()` the macOS C library cannot reuse its time-zone cache and would
  otherwise reread a zone file on every `strftime` call. With this setting, local time inside the
  sandbox is UTC on every machine. Fork safety: no Python threads exist in the template
  (`threading.active_count() == 1`). On macOS, importing pyarrow leaves two idle libdispatch
  work-queue threads, which the OS manages and which hold no interpreter state.
* **Static policy (AST, `check_policy`)**, applied before anything runs:
  * Imports are limited to `pandas, numpy, math, datetime, decimal, re, statistics, collections,
    itertools, functools`. No relative or star imports, and no private or banned component in a
    dotted import (`from pandas.io.common import os` is rejected).
  * No name starting with `__`. No attribute or `match` keyword pattern starting with `_`. No string
    constant that contains a dunder name (`'{0.__class__}'`, `{'__array_interface__': ...}`).
  * No `exec, eval, compile, open, input, globals, locals, vars, getattr, setattr, delattr,
    breakpoint, __import__, memoryview, help, exit, quit`. No `global`/`nonlocal`.
  * No attribute in `BANNED_ATTRS`:
    * every pandas reader except `read_csv` and every writer (`to_csv` … `to_string`,
      `ExcelWriter`);
    * numpy file IO, pickling and raw memory (`tofile, fromfile, savetxt, loadtxt, genfromtxt,
      save, savez, load, memmap, dump, as_strided, ctypeslib, ctypes`);
    * module chains (`io, core, compat, util, lib, testing, os, sys, subprocess, builtins,
      importlib, inspect, traceback, gc, pickle, marshal, pyarrow, pa` …);
    * process and filesystem calls (`system, popen, posix_spawn, kill, remove, environ, listdir,
      scandir, walk, chdir` …);
    * frame and closure introspection (`f_back, f_globals, tb_frame, gi_frame, cell_contents`);
    * string evaluation (`eval, query, exec`).

  `rename` and `replace` stay allowed because pandas uses them. Before these bans were added, the
  verdict was checked for every internal reference (2,966), every v1 Python program (3,000) and
  every DS-1000 reference (291). No verdict changed.
* **Child set-up**, in this order:
  1. stdin, stdout and stderr point at `/dev/null`;
  2. resource limits: `RLIMIT_FSIZE` = 0 (with `SIGXFSZ` ignored), `RLIMIT_CORE` = 0,
     `RLIMIT_CPU` = ⌈`timeout_s`⌉ + 1 s (hard limit + 1 s), and `RLIMIT_NPROC` = 0 (no new
     processes; on Linux also no new threads). On Linux only, `RLIMIT_AS` = current size + 4 GiB.
     macOS does not enforce address-space limits;
  3. reduced builtins and a guarded `__import__` that repeats the import rules;
  4. each table is bound as a copy-on-write shallow copy of the cached DataFrame;
  5. chdir into the job directory;
  6. `pd.read_csv` is confined to the job's fixture copy. In mode `frames` it may not read at all;
  7. the audit hook is installed;
  8. `exec` runs under a `SIGALRM` interval timer of `timeout_s`.

  The answer is the variable `result` (DataFrame, Series or scalar).
* **Audit hook (`sys.addaudithook`)**, installed after fixtures are bound and right before `exec`:
  * `open`: denied for write, append, create or update modes, for any write flag, and for file
    descriptors and non-`str`/`bytes` paths. A read is allowed only if the path, after symbolic
    links are resolved, lies under an allowed root. The roots are `sys.prefix`,
    `sys.base_prefix`, `sys.exec_prefix` and their real paths (stdlib and site-packages), the
    repository's `src/`, the zoneinfo `TZPATH` directories, and in `v1_files` mode the job's
    fixture copy. The evaluation gold under `data/` is therefore unreadable.
  * `os.listdir`/`os.scandir`: allowed under the same roots.
  * Denied outright: all other `os.*` events (rename, remove, mkdir, chmod, truncate, chdir,
    exec, spawn, `posix_spawn`, fork, system, kill, putenv, xattr, …), `subprocess.*`,
    `shutil.*`, `socket.*`, `ctypes.*`, `urllib.*`, `http.client.*`, `sqlite3.*`, `mmap.*`,
    `fcntl.*`, `resource.*`, `signal.*`, `tempfile.*`, `pickle.*` (`find_class`), `gc.*`
    (`get_objects`, `get_referrers`), `code.__new__`, `function.__new__`, `sys.settrace`,
    `sys.setprofile`, `sys._current_frames`, `sys.monitoring.*`, `webbrowser.open` and
    `builtins.input`.
  * `sys._getframe`: allowed only when the returned frame belongs to library code. This lets
    pandas warnings find their stack level; user and worker frames are refused.
  * `object.__setattr__`/`__delattr__`: denied on modules and on pandas, numpy and builtins types.
    CPython audits only special attributes, so fork-per-job is what removes monkey patches.
  * `import`: denied for a top-level module that is neither allow-listed nor already loaded.
    Submodules that pandas loads lazily remain importable.
  * The hook keeps all of its state in a closure built before user code runs. That state is C
    functions, methods of immutable builtin types and frozen root sets. Rebinding a module
    attribute (`os.readlink = …`) therefore cannot change its decisions.
* **Measured cost.** All 9,093 reference × fixture runs of the internal Python references
  (2,966 records) give identical results before and after the change. On macOS arm64 the run
  takes 442 s against 302 s before. About 2 ms of the overhead is `fork`; most of the rest is
  soft page faults, because XNU fills a forked child's page tables lazily. Loading fixtures in the
  child instead of the template cache would add about 7 ms per table.

**Residual risk.** This boundary runs inside the user's process; it is not an OS boundary. Code
that passes the static policy can still reach arbitrary objects through pandas' own string
dispatch, for example `type(gb).agg(obj, name, *args)` calls `getattr(obj, name)(*args)`. The
audit hook then stops every Python-level side effect. Native code raises no audit events, and
two native paths remain open:
* pyarrow's file API (`pyarrow.OSFile`) can still truncate or read files;
* numpy's array interface accepts raw pointers, which allows arbitrary memory reads and writes.

With memory access, a determined program could disable the hook. Accidental damage is blocked.
Adversarial programs need an OS-level sandbox. Before Phase 2 scores untrusted predictions at
scale, run each worker under such a sandbox:
* **Linux:** `bwrap` or `nsjail` with a read-only bind of the interpreter and fixtures, no
  network and a tmpfs working directory, or a locked-down container (seccomp, `--network none`,
  read-only root, memory cgroup).
* **macOS:** a Seatbelt profile. A prototype that called `sandbox_init` in the child with
  `(deny file-write*) (deny network*) (deny process-exec* process-fork)` plus a
  `(deny file-read* (subpath "<repo>/data"))` rule blocked the pyarrow write and the gold read.
  It added about 7.5 ms per job. It was not adopted because the API is deprecated and
  macOS-only.

### 5.3 Canonical result form – `results.Result`
```json
{"kind": "frame" | "scalar", "columns": ["..."], "rows": [[...]], "truncated": false}
```
* DataFrame: a non-default index is reset into columns (so `groupby` keys become columns).
* Series: converted to a two-column frame (index, values) unless it has a default index.
* Values: NaN/None/NaT → `null`; numpy scalars → Python; `Decimal` → float; timestamps at
  midnight → `YYYY-MM-DD`, else `YYYY-MM-DD HH:MM:SS` (SQLite's text form); booleans kept as booleans.

### 5.4 Comparison – `compare.compare_results(pred, gold, rules)`
Defaults (documented per task when overridden):
* Column **names ignored**, column **order significant** unless `allow_column_permutation`; the
  number of columns must match.
* Row order ignored (multiset comparison) unless `order_matters` (tasks with explicit ORDER BY
  semantics such as top-N rankings).
* Duplicates are significant (multiset, not set).
* Numbers: `|a-b| <= abs_tol + rel_tol*|b|` with `abs_tol=1e-6`, `rel_tol=1e-9`; money in minor
  units compares exactly; per-task `round_dp` may be set.
* `null` equals `null`; booleans equal SQLite 0/1.
* A scalar equals a 1×1 frame holding the same value.
* Execution errors, timeouts and truncated results never match.

## 6. Unified record schema v2

JSON Schema: `configs/record_schema_v2.json`; validator: `fincode_synth.common.records`.

```json
{
  "task_id": "FCS2-<SRC>-<DOMAIN>-<n>-<variant:02d>-<SQL|PY>",
  "task_family_id": "FCS2-<SRC>-<DOMAIN>-<n>",
  "template_family_id": "<source-or-generator template>",
  "dataset_version": "2.0.0",
  "corpus": "general_sql | general_python | finance_sql | finance_python | paired_financial | external_eval",
  "language": "sql | python",
  "dialect": "sqlite | pandas",
  "domain": "retail | banking | accounting | trading | risk | regulatory | corporate_reporting | general",
  "task_type": "<fine-grained label>",
  "task_category": "loading | filtering | cleaning | joining | aggregation | validation | reconciliation | reshaping | calculation",
  "difficulty": "basic | intermediate | advanced",
  "source": {"dataset": "", "source_record_id": "", "data_origin": "synthetic | real | derived | benchmark",
             "license": "", "source_version": "", "url": ""},
  "intent": {"text": "", "style": "formal | conversational | abbreviated | business_terminology | ambiguous | compound",
             "canonical": "", "ambiguity_status": "unambiguous | resolved_by_context | requires_clarification"},
  "schema": {"schema_id": "", "db_id": "", "tables": [{"name": "", "description": "",
             "columns": [{"name": "", "type": "", "description": "", "unit": "", "nullable": true,
                          "primary_key": false, "foreign_key": null, "allowed_values": null,
                          "logical_type": "text | integer | decimal | date | datetime | boolean | null",
                          "additivity": "additive | semi_additive | non_additive | identifier | attribute"}]}],
             "joins": [{"left": "t.c", "right": "u.d", "cardinality": "many_to_one"}],
             "business_context": {"reporting_currency": null, "as_of_date": null, "fiscal_year_start_month": null, "rule_ids": [],
                                  "definitions": {"<term>": "<definition text>"}}},
  "reference": {"code": "", "result_variable": "result"},
  "contract": {"output_grain": [], "measures": [], "units": null, "currency_basis": null, "revenue_basis": null, "order_matters": false},
  "tests": [{"fixture_id": "", "expected": {"kind": "frame", "columns": [], "rows": []},
             "ground_truth": "independent_oracle | hand_derived | gold_execution"}],
  "lineage": {"generator": "", "generator_version": "", "seed": null, "template_id": "", "transformations": []},
  "keys": {"code_shape": "", "intent_template": "", "prompt_schema_sha256": ""},
  "validation": {"syntax_ok": null, "exec_ok": null, "matches_expected": null, "gates": {}},
  "split": null,
  "eval_slices": []
}
```
Task framework: `fincode_synth.tasks` (`fixtures.py` typed fixtures → CSV + SQLite with PK/FK/CHECK;
`spec.py` `TaskSpec` = one task family; `build.py` validates every reference against an
independent oracle on every fixture and emits one record per language × intent variant).

Model inputs may contain only `intent.text`, `schema` and `schema.business_context`.
`reference`, `tests`, `contract` and `validation` must never enter a prompt.

`logical_type` is `null` only where an external source schema does not reveal a type (some FINCH and Spider
columns). `business_context.definitions` maps a term to its definition text and is part of the model input: it
carries the business rules a variant relies on (for UCI and SEC the full text of every cited rule id) and the
**label vocabulary** of the expected output. `validate_record` enforces both, and every frozen record is tested
against the JSON Schema (`tests/test_phase1_curation.py`).

`ground_truth` makes the strength of each expected output explicit: `independent_oracle` (computed by
a separate pure-Python implementation of the business rule), `hand_derived` (small fixture worked
by hand and asserted in tests), `gold_execution` (executing a benchmark's own gold query – weakest;
used for external benchmarks only).

## 7. Quality gates (1E, `configs/quality_rules.yaml`)

| Gate | Pass condition |
|---|---|
| provenance | `source.dataset`, `source.license`, `source.url`/generator recorded |
| schema_validity | every table/column referenced by the reference exists in the declared schema and fixture |
| syntax | SQL compiles in SQLite (`EXPLAIN`), Python parses (`ast`) |
| execution | reference runs in the sandbox without error, non-truncated |
| financial_correctness | reference output equals the independent expected output on every fixture |
| ground_truth | at least one test with `ground_truth` ≠ `gold_execution`; required (`pass`) for internal records (synthetic, paired). External benchmarks without executable databases (FINCH finance SQL) are a weak-label tier: `not_verified` is accepted and recorded |
| non_degenerate | expected output is not empty / all-null / all-zero unless the task contract says so |
| label_grounding | every string label the reference writes into its expected output (a string literal of the reference that also occurs in an expected row; ISO dates excepted) is stated as a whole token in the model input – intent or `business_context.definitions` (`tasks.grounding`); enforced by the generators and by 1E; `not_applicable` for external benchmarks |
| deterministic | the reference does not depend on the clock or randomness; required in validation and test, allowed (flagged) in training |
| duplicate_control | not an exact duplicate (`prompt_schema`, `code_norm`) of a kept record |
| leakage_control | no prohibited overlap across partitions (section 8) |
| metadata_completeness | all mandatory fields populated |
| reproducibility | dataset version, seed and transformation list recorded |

## 8. Leakage-safe partitioning (1E, `configs/dataset_splits.yaml`)

* Grouping unit: `task_family_id` (all paraphrases and both language variants of a task stay
  together). Families are additionally merged when they share `code_norm` or `prompt_schema`
  (union-find), so no exact target or exact prompt can cross a partition boundary.
* Held-out evaluation slices are carved **before** the train/validation split:
  * `unseen_schema` – whole schemas (databases) never seen in training;
  * `unseen_template` – whole template families never seen in training;
  * `paraphrase` – alternative request styles of held-out families;
  * `financial_edge_case` – nulls, cancellations, duplicates, FX, sign conventions;
  * `paired_real_world` – UCI Online Retail II and SEC tasks (never used for training);
  * `external` – DS-1000 Pandas and reserved finance-SQL databases (evaluation only);
  * `in_distribution` – new families from seen templates and schemas.
* Acceptance (verified by `fincode_synth.curation.leakage`): validation and every test slice share
  **zero** exact `prompt_schema`, `code_exact` and `code_norm` keys with training; each slice is
  disjoint from training at the level it claims (schema, template, family).
* Frozen test manifests list `task_id` + SHA-256 of each record; any change fails the freeze check.

## 9. Directory layout

```
configs/                      dataset_sources.yaml, dataset_splits.yaml, quality_rules.yaml, record_schema_v2.json
data/raw/csv, finance_fixture.db   v1 fixture (tracked)
data/raw/<source>/            downloaded public data (git-ignored)
data/manifests/<source>.json  provenance: URLs, version, licence, sha256, sizes, counts (tracked)
data/synthetic/v2/            synthetic v2 fixtures + tasks
data/paired/                  paired real-world benchmark (tasks, fixtures, expected outputs)
data/interim/                 scratch (git-ignored)
data/curated/v2.0/            frozen corpora, splits, evaluation slices, FROZEN_MANIFEST.json
reports/phase1a … phase1f/    machine-readable evidence (JSON/CSV) + SVG figures + Markdown reports
notebooks/                    executed notebooks (outputs stored)
docs/phase1/                  this design, methodology, business rules, schema catalogue, dataset cards
```
