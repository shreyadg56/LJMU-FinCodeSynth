# Phase 1 Independent Verification Report (FinCodeSynth, dataset curation)

Reviewer: independent adversarial review, read-only. Branch `shreyadg56/phase1-dataset-curation`, HEAD `fa8e126`.
Contract: `docs/phase1/DESIGN.md`. Environment: `.venv-py313/bin/python` (CPython 3.13.5, pandas 3.0.3,
sqlite 3.49.1), `PYTHONPATH=src`, macOS arm64, no network. No tracked file was modified, and no git command
that changes state was run. Regeneration was done only in `/tmp/fcs_review/` and in a copy-on-write clone,
`/tmp/fcs_review/repo`. Docs, README, `reports/phase1f` and `notebooks/02_*` were out of scope because another
agent was writing them at the same time.

## 1. Summary verdict

**CONDITIONAL PASS. Merge after the three major findings are fixed. No critical findings.**

The data release itself is in good shape:

* **Integrity and reproducibility.** The frozen v2.0 corpus is byte-reproducible from a clean clone, and every
  file, record and external hash verifies.
* **Ground truth.** Every internal reference agrees with its stored independent-oracle output on every listed
  fixture, and the oracles I read are financially sound.
* **Leakage.** The leakage claims hold under independent recomputation, including an exact all-pairs
  near-duplicate check.
* **Reports.** Every one of the more than 40 report numbers I checked matches the artefacts.

Three defects should be fixed before v2.0 becomes the reference on `main`:

1. **M1. The Python sandbox is not a security boundary.** Code it accepts can:
   * reach `os`, `ctypes` and `posix_spawn`;
   * read any file, including the frozen evaluation gold;
   * truncate files to 0 bytes, including fixtures in `v1_files` mode;
   * leave monkey-patches in place that change the results of later jobs.

   This blocks Phase 2, which will run model predictions in this sandbox.
2. **M2. Some prompts are underspecified.** In 82 internal records (36 of them in evaluation slices), the
   expected output contains categorical labels that cannot be derived from the model input. Several
   `resolved_by_context` variants depend on rule text that exists only in `business_rules.json`, which is not
   part of the model input. Exact-match scoring will mark correct programs wrong.
3. **M3. The published JSON Schema rejects frozen records.** `configs/record_schema_v2.json` (hash-pinned in
   `FROZEN_MANIFEST.json`) rejects 1,423 curated records, including all 996 UCI records of the tracked
   `paired_real_world` slice.

Fixing M2 and M3 changes evaluation records or the pinned schema, so the release should be re-frozen as
v2.0.1, or v2.0 re-cut, before merge. Fixing M1 changes code only.

Finding counts: **critical 0, major 3, minor 12**.

## 2. Checks

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | Freeze integrity | PASS (2 minor) | **Verify command:** `freeze --verify --external` exits 0. It rebuilt 20,641 external records with 0 missing and 0 mismatches.<br>**Independent recomputation:** all 18 file SHA-256 values, byte sizes and counts match, and no unlisted files exist. `content_sha256` = `52bd2654…9f25`. All 9,055 per-slice record hashes match. All 20,641 external id-to-hash pairs match the rebuilt records. The total is 26,573, which equals the sum of the pools. The 4 config hashes match.<br>**Gaps:** fixtures and source `tasks.jsonl` files are not pinned (m1), and the recorded commit is stale (m2). |
| 2 | Determinism | PASS | **Synthetic:** `synthetic_v2.generate --out /tmp/...` gives 7 of 7 outputs byte-identical, including `tasks.jsonl`, plus 304 of 304 fixture files.<br>**Paired:** `paired.generate --out /tmp/...` gives `tasks.jsonl` and 30 of 30 fixture files byte-identical.<br>**Full curation:** a rerun in the clone (about 300 s) reproduces `content_sha256` and all 18 files. The 1E reports differ only in environment and timing fields. |
| 3 | Ground-truth re-execution (≥ 40) | PASS (1 minor) | **Sample:** 120 records and 366 tests across 10 databases, 93 templates and all 6 styles. 0 mismatches.<br>**All families:** all 753 internal families, in both languages, on every listed fixture. 0 mismatches. Every variant shares code and tests with its family.<br>**SQL/Pandas twins on unlisted fixtures:** 514 checks, 8 disagreements (m4). |
| 4 | Oracle independence and correctness (≥ 10 read, 3 by hand) | PASS (WARN) | **Oracles read:** 12 oracles and helpers in `retail_pos`, `_retail_acc_common`, `credit_risk`, `_bank_risk_common`, `regulatory_reporting`, `_sec_common`, `_uci_common`, `uci_retail`, `treasury_trading` and `gl_accounting`. All are pure-Python loops over row dicts and share no code with the SQL or Pandas references.<br>**Hand computations, all equal to stored `expected`:**<br>• UCI-0001 on `uci_retail__edge` (monthly gross, returns, net).<br>• CRSK0045 days-past-due at 2024-06-30 on `credit_risk__edge`, including the 0.005 shortfall tolerance and exclusion of a loan paid by partials.<br>• REGR0001 breaches at 2024-12-31 on edge: equality treated as compliant, the effective-dated limit inclusive at its expiry date, and a v2 restatement that cures a v1 breach.<br>**WARN:** the UCI `stock_code_types` dimension and the oracle use the same classifier (m11). |
| 5 | Intent/reference consistency (≥ 40, shared prompts) | **FAIL** (M2) | **Column order:** columns are named in order in 5,924 of 5,932 records; the 8 exceptions are trivial.<br>**Labels:** 82 records produce label vocabularies absent from the model input.<br>**Rules:** some `resolved_by_context` variants rely on rule text the model never sees.<br>**Manual sample:** about 5 of 46 non-formal records in the sample (`/tmp/fcs_review/c5_sample.txt`) are materially underspecified.<br>**Shared prompts:** 28 prompt texts are shared across families with different code and are disambiguated only by `business_context.as_of_date` (m9). There are 0 same-input-different-code conflicts.<br>**Evidence:** `intent_label_gaps.csv`. |
| 6 | Independent leakage analysis | PASS (1 minor) | **Exact keys:** 0 overlaps on NFKC intent, punctuation-free intent, intent + schema and whitespace-collapsed code, for every slice against train and validation.<br>**Near-duplicates:** an exact all-pairs character-5-gram Jaccard over synthetic test (1,642) against internal train and validation (2,638) finds 0 pairs at or above 0.9 for intents and 0 for code. Max intent Jaccard is 0.84; 94 code pairs fall in 0.8–0.9, as expected for `in_distribution`.<br>**Slice claims:** `unseen_schema` databases do not occur in train or validation. The 11 `unseen_template` templates are absent from train and validation. 0 families and 0 groups are split across partitions, and 0 of 2,966 SQL/Pandas twin pairs are split.<br>**Case-insensitive code:** 12 evaluation records and 6 validation records equal Spider train SQL up to identifier case (m5). |
| 7 | Prompt hygiene | PASS | **Model input:** `records.model_input()` exposes only `intent`, `schema`, `language` and `dialect`.<br>**Scans:** 0 prompts or schemas contain full reference code. 0 evaluation records contain an 8-token code fragment in the schema. 0 expected values with 2 or more decimal places appear in the prompt. `business_context` holds only natural-language policies. |
| 8 | Record schema and enum coverage | **WARN / FAIL** (M3) | **Validator:** `validate_record` passes 26,573 of 26,573 records, task ids are unique, and every enum value is used.<br>**JSON Schema:** `jsonschema` against `configs/record_schema_v2.json` rejects 1,423 records: 996 UCI (`logical_type: "datetime"`), 159 FINCH and 268 Spider (`logical_type: null`).<br>**Also found:** 165 stale FINCH `keys.code_norm` values (m3), and 11,736 FINCH finance records without non-gold ground truth (m6).<br>**Evidence:** `schema_validation.json`. |
| 9 | Reports against artefacts (≥ 15 numbers) | PASS (1 note) | More than 40 numbers were recomputed from data and all match. See §5 for the list. The 1E family and group counts are pre-partition counts and are not labelled as such (m12). |
| 10 | Sandbox safety | **FAIL** (Python, M1); SQL PASS (1 minor) | **Python:** the escapes in §3 M1 were confirmed by running them (`sandbox_probes.json`).<br>**SQL:** INSERT, DELETE, CREATE, ATTACH, PRAGMA (including table-valued pragmas), `load_extension`, BEGIN, VACUUM INTO and TEMP tables are all denied, and multiple statements are rejected. A recursive CTE is interrupted at 3 s, and no files are created. The only remaining gap is memory denial of service (m8). |
| 11 | Licence and provenance | PASS (WARN) | **BookSQL:** 0 BookSQL-origin intent or SQL shingles (8-token) appear in any of the 301 tracked text files, including decompressed `.gz` files. The index covered 68,907 BookSQL rows.<br>**Tracked curated data:** contains only FinCodeSynth synthetic, UCI and SEC records. `external/*.ids.jsonl` lines hold only ids, gates and SHA-256 values; the longest string is 64 characters. `_external/`, `data/interim/` and `data/raw/*/` are git-ignored, as confirmed with `git check-ignore`.<br>**Manifests:** every `data/manifests/*.json` has a licence and a revision or commit. File SHA-256 values are present wherever files were retrieved. The exceptions are `booksql.json` (via FINCH only) and `arcade.json` (not retrieved), which have no files; `sec_fsds.json` has `revision: null` but per-quarter file hashes and URLs.<br>**WARN:** tracked phase-1B profile JSONs quote 3 FINCH samples per non-BookSQL origin, plus Spider, DS-1000, MBPP and CoNaLa samples (m10). |

## 3. Findings (sorted by severity)

### Critical

None.

### Major

#### M1. The Python sandbox can be escaped: arbitrary read, process spawn, destructive truncation, and state that persists across jobs

**Location.**
* `src/fincode_synth/execution/_py_worker.py`:
  * L35–38: `ALLOWED_IMPORTS` includes `operator` and `string`. DESIGN.md §5.2 (L88–89) does not list them.
  * L43–49: `BANNED_ATTRS` is a short deny-list. `read_json`, `read_table`, `read_csv` (outside `v1_files`), `tofile`, `savetxt`, `save`, `rename`, `posix_spawn`, `get_handle` and the `ctypeslib`/`io.common` module chains are not covered.
  * L56–79: `check_policy` inspects only AST `Name` and `Attribute` nodes, so attribute access by string (`operator.attrgetter`, `methodcaller`, `str.format` field lookup) is not checked.
  * L181–198: modules are shared across jobs, and `v1_files` mode runs with the real fixture directory as the working directory.
* `src/fincode_synth/execution/py_runner.py` L56: the whole environment is inherited except `PYTHON*` variables.

**Evidence.** From `reports/phase1_review/sandbox_probes.json`, where `ok: true` means the sandbox allowed the probe:

| Probe | Code | Outcome |
|---|---|---|
| Reach `os` | `operator.attrgetter('__class__.__base__.__subclasses__')(())()`, then `_wrap_close.__init__.__globals__['getpid']()` | Returned the pid |
| List and read environment | `pd.io.common.os.listdir('/Users')`; `pd.io.common.os.environ` | Succeeded; 85 variables, including any secrets in the parent shell |
| Rename and spawn | `os.rename`; `os.posix_spawn('/usr/bin/true', …)` | Succeeded |
| Native calls | `np.ctypeslib.ctypes.CDLL(None).getpid()` | Succeeded |
| Read evaluation gold | `pd.read_json('<repo>/data/curated/v2.0/eval/unseen_template.jsonl.gz', lines=True)` | Returned all 524 gold records with expected outputs |
| Other reads | `pd.read_table`; `pd.io.common.get_handle('/etc/hosts')` | Succeeded |
| `read_pickle` | Reached through `operator.attrgetter` | Callable (arbitrary code on load) |
| Truncate files | `operator.methodcaller('to_csv', path)(df)`, `np.savetxt(path, …)`, `np.array(...).tofile(path)` | Existing file truncated to 0 bytes. `RLIMIT_FSIZE=0` blocks only the write, not the `O_TRUNC` open. `np.save` creates empty files. |
| Destroy a fixture | `np.savetxt('cost_centres.csv', [1.0])` in `v1_files` mode (on a copy) | Fixture CSV went from 228 to 0 bytes |
| Persist across jobs | Job 1 patches `pd.Series.sum` or `numpy.mean` | Job 2's result changed (`424242`, `7.0`) |

For trusted reference code these risks are latent. For Phase 2 model predictions they are not: a generated
program can accidentally or deliberately corrupt fixtures, change later scores, or read the gold answers.

**Reproduction.**
```bash
cd /Users/s0d01bg/Personal/Code/LJMU-FinCodeSynth
PYTHONPATH=src .venv-py313/bin/python - <<'EOF'
from fincode_synth.execution.py_runner import PythonSandbox
with PythonSandbox() as sb:
    print(sb.run("import operator\nsubs = operator.attrgetter('__class__.__base__.__subclasses__')(())()\n"
                 "nm = operator.attrgetter('__name__')\nw = [c for c in subs if nm(c) == '_wrap_close'][0]\n"
                 "result = operator.attrgetter('__init__.__globals__')(w)['getpid']()").result)
    gold = "/Users/s0d01bg/Personal/Code/LJMU-FinCodeSynth/data/curated/v2.0/eval/unseen_template.jsonl.gz"
    print(sb.run(f"d = pd.read_json({gold!r}, lines=True)\nresult = len(d)").result)   # 524 gold records
    sb.run("pd.Series.sum = lambda *a, **k: 424242\nresult = 1")
    print(sb.run("result = pd.Series([1, 2]).sum()").result)
EOF
# full probe set: /tmp/fcs_review/c10_sandbox.py and /tmp/fcs_review/c10b.py
```

**Fix.**
1. Remove `operator` and `string` from `ALLOWED_IMPORTS`. Neither is needed by any reference; a grep of
   `reference.code` finds 0 uses.
2. Replace the attribute deny-list with an allow-list. Alternatively, add a runtime guard that rejects
   `os`/`io`/`ctypes`/`subprocess`/`sys` module objects and all `read_*`/`to_*`/`save*`/`load*`/`tofile`/`fromfile`
   callables, for example by exposing proxy `pd`/`np` modules that drop those names, `pd.io` and `np.ctypeslib`.
3. Run each job in a fresh process (fork from a clean template, or start a new worker per job), or reset
   `sys.modules` state. Persistence across jobs is a correctness problem as well as a security one.
4. Add an OS-level boundary: `sandbox-exec` on macOS, or bwrap/nsjail/seccomp or a container on Linux. It
   should give no network, a read-only bind of only the job's fixture directory, and an empty writable tmpfs.
5. In `v1_files` mode, copy fixtures to a temporary directory and set the working directory there.
6. Set `RLIMIT_AS` and `RLIMIT_NPROC=0`, and pass an empty environment except `PATH`/`LANG`.
7. Add a regression test containing the probes above.
8. Correct DESIGN.md §5.2 to describe the real policy.

#### M2. 82 internal records have labels that cannot be derived from the model input, and some variants marked `resolved_by_context` lack the rule needed to resolve them

**Location.** Generated intents in `src/fincode_synth/synthetic_v2/domains/receivables.py`, `gl_accounting.py`
and `retail_pos.py`, and in `src/fincode_synth/paired/sources/uci_retail.py`. The resulting records are frozen
in `data/curated/v2.0/eval/unseen_schema.jsonl.gz`, `eval/paired_real_world.jsonl.gz`, `finance/train.jsonl.gz`
and `finance/validation.jsonl.gz`.

**Evidence.**
* `reports/phase1_review/intent_label_gaps.csv` lists 88 flagged records: 82 genuine plus 6 date-literal false
  positives (UCI-0020-04, UCI-0022-05, UCI-0023-04).
* The 82 genuine cases come from 18 families:

  | Pool | Records |
  |---|---|
  | `eval.unseen_schema` | 24 |
  | `eval.paired_real_world` | 12 |
  | train | 44 |
  | validation | 2 |

* In each case the reference emits string labels that appear nowhere in `intent.text` or `schema`
  (`business_context` included):
  * `FCS2-SYN-ACCOUNTING-ARAP0040-02-*` and `ARAP0041-02-*`, issue codes `missing_field | unknown_customer | invalid_date | invalid_amount | invalid_currency | currency_mismatch`. The compound variant says only "run the checks in order".
  * `ARAP0032-02` (`unknown_invoice | unknown_receipt | unknown_receipt_and_invoice`).
  * `ARAP0045-02` (`no_reference | matched_raw | matched_after_cleaning`).
  * `GLAC0018`–`GLAC0025` variants: `favourable`/`unfavourable`, where the prompt says "good or bad news", "F/U flags" or "fav/unfav/on_budget".
  * `RPOS0102-02` (`missing_date | invalid_date | …`).
  * `RPOS0050-02` (`member`).
  * `FCS2-UCI-RETAIL-0059-03` (`missing`).
  * `UCI-0090-03/04` (`(MISSING)`).
  * `UCI-0103-05` (`standard | nonstandard_merchandise`).
  * `UCI-0108-03` (band labels `under 1 | 1 to 4.99 | 5 to 19.99 | 20 and over`; the prompt gives `<1, 1-4.99, 5-19.99, 20+`).

  In most of these families the formal variant does state the labels, so the paraphrase generator drops
  information.
* Some `resolved_by_context` variants point to rules whose text is absent from the model input. UCI records
  carry only `business_context.rule_ids`; the definitions live in `data/paired/business_rules.json`, which
  `model_input()` does not include:
  * `FCS2-UCI-RETAIL-0010-04`, `0011-04`, `0012-03` and `0013-04`: "Rank them using the house ranking rule". The tie-break rule UCI-021 is absent, and `compare_rules.order_matters = true`.
  * `FCS2-UCI-RETAIL-0099-05`: "Clean up the descriptions in the usual way". The trim/collapse/upper rule UCI-020 is absent.
  * By contrast, SEC records carry `business_context.definitions` (648 of 656); UCI records have none (0 of 996).
* Other underspecified records:
  * `FCS2-SYN-ACCOUNTING-GLAC0027-03` (`unseen_template`, abbreviated): `operating_expenses` silently includes `finance_cost`.
  * `ARAP0016-03`: the DSO variant omits the NULL-when-sales-≤0 rule and the include-every-currency rule.
  * `GLAC0007-04` (compound, `in_distribution`): tells the model to "join … to the chart of accounts", but `chart_of_accounts` is not in that record's schema.

**Impact.** Column names are ignored, but cell values are compared exactly. A correct program that emits
`'F'`/`'U'`, or the prompt's `'1-4.99'`, fails. Paraphrase-robustness results (RQ on styles) will be confounded
with label guessing.

**Reproduction.**
```bash
cd /Users/s0d01bg/Personal/Code/LJMU-FinCodeSynth
PYTHONPATH=src .venv-py313/bin/python - <<'EOF'
import json
for r in map(json.loads, open("data/synthetic/v2/tasks.jsonl")):
    if r["task_id"] in ("FCS2-SYN-ACCOUNTING-ARAP0040-02-PY", "FCS2-SYN-ACCOUNTING-GLAC0020-02-PY"):
        labels = sorted({v for t in r["tests"] for row in t["expected"]["rows"] for v in row if isinstance(v, str)})
        blob = r["intent"]["text"] + json.dumps(r["schema"])
        print(r["task_id"], r["intent"]["text"][:120], [l for l in labels if l not in blob][:8])
EOF
# whole-corpus scan: /tmp/fcs_review/c5c_labels.py
```

**Fix.**
1. State the output label vocabulary in every variant, or put it in `business_context.definitions`, which is
   part of the model input. Do this for every template whose reference emits literal labels.
2. Inline the text of every rule named in `rule_ids` into `business_context.definitions` for UCI, as is
   already done for SEC.
3. Add a generator gate that fails when a string literal emitted by the reference appears in the expected
   rows but not in the model input, or relabel such variants `requires_clarification` and exclude them from
   exact-match scoring.
4. Fix GLAC0007's compound text, and GLAC0027-03 and ARAP0016-03.
5. Re-freeze.

#### M3. The published record JSON Schema rejects 1,423 frozen records

**Location.**
* `configs/record_schema_v2.json` L64: `"logical_type": {"enum": ["text","integer","decimal","date","boolean"]}`.
* Commit `4081164` added the `datetime` type to the code but not to the schema.
* Ingested FINCH and Spider columns of unknown type carry `null`.
* The file is pinned in `FROZEN_MANIFEST.json` under `config_sha256`.
* `common/records.validate_record()` does not check `logical_type`, so the gate never noticed.

**Evidence.** `reports/phase1_review/schema_validation.json`. Failing records:

| Source | Records | Reason |
|---|---|---|
| UCI | 996 | `'datetime'` (e.g. `FCS2-UCI-RETAIL-0001-01-PY`) |
| FINCH | 159 | `null` (e.g. `FCS2-FINCH-BANKING-001533-01-SQL`) |
| Spider | 268 | `null` (e.g. `FCS2-SPIDER-GENERAL-dev_00000-01-SQL`) |

All UCI records of the tracked `eval/paired_real_world.jsonl.gz` are invalid against the published contract.

**Reproduction.**
```bash
cd /Users/s0d01bg/Personal/Code/LJMU-FinCodeSynth
PYTHONPATH=src .venv-py313/bin/python - <<'EOF'
import json, gzip, jsonschema
v = jsonschema.Draft202012Validator(json.load(open("configs/record_schema_v2.json")))
bad = 0
for l in gzip.open("data/curated/v2.0/eval/paired_real_world.jsonl.gz", "rt"):
    r = json.loads(l); r.pop("curation", None)
    bad += any(True for _ in v.iter_errors(r))
print("paired_real_world records failing JSON Schema:", bad)
EOF
```
(Use `Draft7Validator` if the schema declares draft-07.)

**Fix.**
1. Add `"datetime"` and `null` (or `"unknown"`) to the enum, and in the same change make
   `validate_record()` enforce the logical-type enum.
2. Add a test that validates every frozen record against the JSON Schema.
3. Re-freeze so `config_sha256` changes.

### Minor

**m1. The frozen manifest does not pin fixtures or source task files.**
* Location: `src/fincode_synth/curation/freeze.py` (manifest builder). `FROZEN_MANIFEST.json` contains no fixture or `tasks.jsonl` hashes.
* Impact: scoring depends on `data/synthetic/v2/fixtures/**` and `data/paired/fixtures/**`, but `freeze --verify` would not detect fixture drift. Only the generation manifests' `outputs_sha256` and `fixture.json` hashes cover them.
* Reproduction: `grep -c fixture data/curated/v2.0/FROZEN_MANIFEST.json` returns 0.
* Fix: add `fixtures_sha256` (per file) and the two `tasks.jsonl` hashes to the manifest, and verify them.

**m2. Provenance records the wrong commit.**
* Location: `FROZEN_MANIFEST.json` `environment.git`, both `generation_manifest.json` files, and the `reports/phase1e/*` environment blocks.
* Detail: they record commit `71a32d2` with `dirty: true`. The data were committed in `fa8e126`, after `fe70153` changed `common/normalize.py` and `gl_accounting.py`. Content does reproduce at HEAD (check 2), but the recorded commit does not identify the code.
* Fix: regenerate from a clean tree at the release commit, and have `freeze` refuse to run when `dirty: true` without `--allow-dirty`.

**m3. 165 FINCH records carry a stale `keys.code_norm`.**
* Detail: the value predates the function-case fold in `fe70153`. Curation recomputes keys itself (`curation/items.fast_keys`), so splits are unaffected, but downstream users reading `keys` get stale values.
* Reproduction: recompute `common.keys` for FINCH records in `_external/*.finch.jsonl.gz` and compare (`/tmp/fcs_review/c8_schema.py`).
* Fix: rewrite stored `keys` from the recomputed values during curation, or rerun 1B `transform`.

**m4. SQL and Pandas twins disagree on NULL group keys.**
* Location: `syn.ecommerce_orders.order_cash_reconciliation`, `fulfilment_lead_time`, `processor_fee_rate` and `channel_quarter_pivot`, in families ECOM0017, 0020, 0023, 0030, 0032, 0049, 0050 and 0051 (all `unseen_schema`).
* Detail: on the unlisted `ecommerce_orders__quality` fixture, SQL `GROUP BY` keeps the NULL `SalesChannel` group and pandas `groupby` drops it, e.g. 15 vs 14 rows. The listed fixtures do not exercise this, so no stored answer is wrong. It is a latent language-asymmetry trap in the eval slice.
* Fix: either state the NULL-group policy in the intent or context and use `groupby(dropna=False)`, or add the quality fixture to these families' tests.

**m5. 12 evaluation records and 6 validation records match Spider train SQL up to identifier case.**
* Records: 12 records (6 keys) in `external`/`finch_secondary_reserved`/`unseen_schema`, e.g. `FCS2-FINCH-RETAIL-000875-01-SQL` vs `FCS2-SPIDER-GENERAL-train_04587-01-SQL` (`SELECT AVG(product_price) FROM products`); and 6 validation records (3 keys), e.g. `dev_00259` vs `train_00361`.
* Detail: the queries are trivial and the databases differ. `code_norm` does not fold identifier case.
* Evidence: `independent_leakage_checks.csv`.
* Fix: add a case-folded `code_norm` (identifiers and quoted names) to the leakage keys, or document the gap.

**m6. 11,736 FINCH finance records have no non-gold ground truth, contrary to DESIGN.md §7.**
* Detail: DESIGN.md §7 (L177) requires "at least one test with `ground_truth` ≠ `gold_execution` for curated finance records". The curated FINCH `finance_sql` records have only `not_verified` ground truth. The 1E report documents this, but the contract was not amended.
* Fix: amend §7 to scope the gate to internal records, or tag FINCH finance records as a weak-label tier.

**m7. 958 non-deterministic training records are kept.**
* Detail: 956 FINCH (518 BookSQL, 438 BULL) and 2 CoNaLa. They are flagged and documented, and none are in validation or test.
* Fix: none required. Keep training filters aware of the `nondeterministic_reference` flag.

**m8. The SQL sandbox has no memory cap.**
* Detail: `SELECT length(randomblob(200000000))` succeeds. A model prediction can exhaust memory.
* Fix: `sqlite3` `setlimit(SQLITE_LIMIT_LENGTH, …)` (Python 3.11+), plus an RLIMIT_AS on the worker process.

**m9. 28 prompt texts are shared by families with different code.**
* Examples: ARAP0003/0005, GLAC0058/0062, CBNK0001/2/5/7, REGR0001/2/5, REGR0015/17/18, CRSK0001/2/4/6.
* Detail: they differ only through `business_context.as_of_date`. This is valid, because the model input differs, but the date is easy to miss.
* Fix: put the as-of date in the intent text for these templates.

**m10. Tracked phase-1B profile reports quote external samples.**
* Location: `reports/phase1b/sql_sources/finch_profile.json` (`samples`: 3 BIRD, 3 BULL and 3 Spider-origin FINCH items) and `spider_profile.json`; `reports/phase1b/python_realworld/{ds1000,mbpp,conala}_profile.json`; `tests/test_phase1_ingest_sql.py` L145–149 (a BIRD-style question and SQL).
* Detail: `finch.json` says `may_redistribute: false`. The quotes are attributed and BookSQL is explicitly omitted, but ShareAlike and NC terms now apply to tracked files in an MIT repository.
* Fix: replace them with paraphrased or synthetic examples, or add a `THIRD_PARTY_NOTICES` entry.

**m11. The UCI `stock_code_types` dimension is built with the same `classify_stock_code` function the oracle uses (`_uci_common.py`).**
* Detail: classification errors would be invisible to the oracle check. This is by design, but undocumented as a shared dependency.
* Fix: hand-label a sample of stock codes, or derive the dimension independently.

**m12. 1E report family and group counts differ from the frozen corpus.**
* Location: `reports/phase1e/Curation_Report.md` L104–106 says "21,439 task families form 15,509 groups". The frozen corpus has 21,394 families and 15,508 groups.
* Detail: the gap is the 45 records removed after grouping (35 + 10, L159–161), so this is a labelling issue, not an error.
* Fix: label these as pre-partition counts.

Notes, not counted as findings:
* `treasury_trading` has no validation records.
* `validation` shares 315 of 481 templates with train by design.
* All ambiguous internal variants are `resolved_by_context`; none are `requires_clarification`, so that enum value is unused in the internal data.

## 4. Re-executed and recomputed evidence files

All of the following are in `reports/phase1_review/`. None contain external benchmark text; leakage
examples are ids only.

* `sandbox_probes.json`: every Python and SQL probe with its outcome (check 10).
* `intent_label_gaps.csv`: the 88 flagged records with partition, style and missing labels (check 5).
* `independent_leakage_checks.csv`: 6 keys × 19 slice/pool pairs (check 6).
* `reexecution_summary.json`: sample and full-family re-execution, plus the twin divergence list (check 3).
* `schema_validation.json`: `validate_record`, JSON Schema, enum coverage and gate outcomes (check 8).

Scratch scripts (not part of the repo) are in `/tmp/fcs_review/`, for example `c1_freeze.py`, `c2_determinism.py`,
`c3_full.py`, `c5c_labels.py`, `c6_leakage.py`, `c6c_neardup.py`, `c8_schema.py`, `c9_reports.py`,
`c10_sandbox.py` and `c11_licence.py`.

## 5. Report numbers checked against artefacts (check 9)

Every number below was recomputed from the data, and every one matched.

**Phase 1A** (from `data/processed/fincode_all.jsonl` and `data/splits/*`):

| Item | Value |
|---|---|
| Records | 8,000 (5,000 SQL / 3,000 Python) |
| Distinct `content_without_id` | 2,136 (2,029 / 107) |
| Duplicate excess | 73.30% |
| Train / validation / test | 3,499+2,101 / 750+450 / 751+449 |
| SQL test with exact reference in train | 474 of 751 |
| Python test with exact reference in train | 449 of 449 |
| `rewritten_intent == intent` | 8,000 |

**Phase 1C:**

| Item | Value |
|---|---|
| Retail and accounting | 282 families, 1,009 + 1,009 records |
| Retail and accounting difficulty | intermediate 1,060, advanced 700, basic 258 |
| Banking and risk | 280 families, 1,131 + 1,131 records, 47 templates |
| Banking and risk difficulty | intermediate 1,138, advanced 876, basic 248 |
| `core_banking` families | 84 |
| Synthetic total | 4,280 records, 562 families, 98 templates |

**Phase 1D:**

| Item | Value |
|---|---|
| UCI | 109 families, 498 + 498 records, 35 templates; 102 families on the edge fixture |
| SEC | 82 families, 328 + 328 records, 37 templates; 76 edge families |

**Phase 1E** (against the 26,573 rebuilt records):

* **Pool and slice sizes:** all 13 match `FROZEN_MANIFEST.pools` and `split_summary.csv`, which sums to 26,573. Per-language and per-source counts match the Curation_Report §7 table, e.g. `finance_sql.train` = finch 10,364 + synthetic 1,178.
* **Gate table (§3):** every one of the 12 gates × 4 outcomes matches.
* **Funnel and FINCH-origin "curated" column:** finch 11,736, spider 7,152, mbpp 954, conala 508, ds1000 291; BIRD 807, BULL 4,850, BookSQL 5,000, FINCH-Spider 1,079.
* **Funnel arithmetic** is internally consistent:
  * conflicts dropped 1,129 = 875 + 170 + 84;
  * exact-duplicate drops 30,359 = 30,334 FINCH + 24 Spider + 1 MBPP, of which BookSQL 30,293;
  * partition removals 45 = 35 + 10.
* **Views:**
  * `financial_edge_case`: synthetic 1,070 of 1,642 and paired 1,544 of 1,652;
  * `paraphrase`: 1,204.
* **Non-determinism:** non-deterministic records total 958, of which 956 are FINCH (518 BookSQL and 438 BULL) and 2 CoNaLa.
* **`unseen_template`:** 11 of 73 templates, names as listed.
* **`in_distribution`:** test 284, train 2,356, validation 282.
* **Leakage report:** 613 checks, 0 non-zero (`leakage_report.csv`).
* **Advisory table:** FINCH non-BookSQL 5,910 = 6,736 − 826 reserved; synthetic 2,140 = 1,178 + 141 + 821.
* **Phase 1B counts:** they also match `data/interim` (FINCH 75,708, BookSQL 68,907, Spider 8,031, CoNaLa 592, MBPP 974, DS-1000 291).

## 6. What could not be verified

* **External gold correctness.** FINCH, Spider and BIRD result correctness cannot be checked: the databases are
  unavailable, and 1E records `not_verified` honestly. I verified only that the ids and hashes rebuild.
* **Hand computation coverage.** Only 3 oracles were computed by hand. The other 9 or more were reviewed by
  reading, and every family was checked by differential re-execution (reference against stored oracle output),
  not by a second independent oracle.
* **Sandbox platform.** The sandbox was tested on macOS only. Linux behaviour of `RLIMIT_FSIZE`,
  `RLIMIT_CPU` and the watchdog, and whether an OS-level sandbox exists there, was not tested.
* **Near-duplicate coverage.** The exact all-pairs near-duplicate check covered internal synthetic test against
  internal train and validation. Near-duplicate leakage involving FINCH, Spider and paired records relies on the
  pipeline's own LSH and the exact-key checks.
* **Licence terms.** These were checked against the manifests' stated licences and the 1E report. Upstream
  licence texts and the BookSQL gate agreement were not read (no network), and this is not legal advice.
* **Raw-source integrity.** Raw downloads were not re-fetched; I checked only that manifest hashes and revisions
  are present.
* **Concurrent work.** `docs/phase1/*` other than DESIGN.md, `README.md`, `reports/phase1f` and `notebooks/02_*`
  were being written by another agent and were not reviewed.
