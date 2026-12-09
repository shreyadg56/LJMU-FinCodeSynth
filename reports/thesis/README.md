# Thesis evidence pack

`FinCodeSynth_Thesis_Evidence_Pack.docx` is an **evidence pack and revision scaffold** for the author's rework of the
LJMU MSc thesis after first- and second-marker feedback. It contains no thesis prose. Chapter notes are bullet-point
evidence summaries. Each is marked *"Evidence notes – the author must write this section in her own words"*. Every
number is read at build time from the repository file named beside it.

## Contents

| Section | What it holds |
|---|---|
| Cover, 1 | Scope, integrity rules, status legend (Done in repo / Author to write / Pending experiment), artefact index |
| 2 | Feedback response sheet (landscape). It covers 97 comment rows: the C1–C8 marker-sheet comments and the video comments (verbatim, both markers; quotes checked against the feedback text when `--feedback-text` is given) and 73 reviewer comments (paraphrased). Each row gives the required change, the thesis section, the repository artefact and a status. The section also has the C1–C8 closure matrix, a status summary and the 13-item research-asset audit |
| 3 | Chapter-by-chapter revision plan against the recommended table of contents (Abstract, Ch1–Ch6, references, appendices A–G), with P0/P1/P2 priority, available evidence and the supervisor-guideline expectations |
| 4 | Evidence notes covering: v2.0 dataset counts by source, partition, language, pool and slice (`FROZEN_MANIFEST.json`); upstream sources; the Phase 1A audit; v1 dev-set curation; the Phase 1B pilot; evaluator and metric definitions (read from the code); retrieval baseline Tests 1 and 2; CodeT5 provenance |
| 5 | Experiment results. These are rendered generically from `reports/phase2/codet5/results_tables.json` (tables, figures, findings). Until that file exists the section is a placeholder |
| 6 | Automated citation audit of the submitted thesis. It lists citations without a reference entry, year mismatches, ambiguous citations and references never cited. Every row needs manual confirmation |
| 7 | Formatting checklist (32 items, with a tick column) |
| 8 | Reproducibility and hand-off: environment, commands, git-ignored locations and provenance files |
| Appendix | Existence check of every repository path cited in the pack |

## Regenerate

```bash
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.reporting.evidence_pack \
    --out reports/thesis/FinCodeSynth_Thesis_Evidence_Pack.docx \
    --thesis-text <plain text of the submitted thesis PDF> \
    --feedback-text <plain text of the expanded feedback PDF>
```

* `--thesis-text` (or `$FINCODESYNTH_THESIS_TEXT`) enables the citation audit. Without it, section 6 says the audit
  was not run. The thesis text is not stored in the repository.
* `--feedback-text` is optional. It verifies that the marker-sheet and video quotations are verbatim (✓ in section 2).
* `--results` defaults to `reports/phase2/codet5/results_tables.json`. Rerun the command after the experiments write
  that file. Its format is `{"generated_from", "tables": [{"id", "title", "columns", "rows", "note"}],
  "figures": [{"id", "title", "path", "note"}], "findings": [...]}`. Figure paths are resolved against the
  repository root, then against the JSON file's directory.
* The command prints a JSON summary: table, figure and heading counts, missing paths and citation-audit counts. It
  exits with 1 if a cited path is missing. The results file is exempt while it is still pending.
* The output is deterministic: fixed document properties and ZIP timestamps make identical inputs produce
  byte-identical files. Open the DOCX in Word and update fields (F9) to fill the table of contents and page numbers.

Requires `python-docx` (pinned in `requirements-phase2.txt`).
