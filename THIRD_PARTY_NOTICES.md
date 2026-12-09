# Third-party notices

The FinCodeSynth code is released under the MIT licence (`LICENSE`). The repository also contains
**short, attributed excerpts** of third-party datasets in documentation, profiling reports and unit-test
fixtures, and **derived data** built from public sources. They remain under their own licences, listed
below. Full provenance (URL, revision, file hashes, licence evidence) is in `data/manifests/<source>.json`.

## What is and is not redistributed

* **Not redistributed:** FINCH (CC BY-NC 4.0, `may_redistribute: false`) and BookSQL (CC BY-NC-SA 4.0, gated,
  no further sharing). Curated FINCH/BookSQL records are stored only as id + SHA-256 manifests
  (`data/curated/v2.0/external/*.ids.jsonl`) and rebuilt locally from a user's own download
  (`python -m fincode_synth.curation.freeze --rebuild-external`). Tracked reports list FINCH samples by
  id only (`reports/phase1b/sql_sources/finch_profile.json`). Spider, CoNaLa, MBPP and DS-1000 records are
  also rebuilt locally rather than committed.
* **Short excerpts with attribution** (format documentation, at most three items per source) appear in
  `reports/phase1b/sql_sources/spider_profile.json` and
  `reports/phase1b/python_realworld/{conala,mbpp,ds1000,finqa,uci}_profile.json`.
* **Derived data committed in this repository:** the paired benchmark (`data/paired/`,
  `data/curated/v2.0/eval/paired_real_world.jsonl.gz`) contains fixtures sampled from UCI Online Retail II
  and the SEC Financial Statement Data Sets.

## Sources and licences

| Source | Licence | Where it appears here | Citation |
|---|---|---|---|
| Spider 1.0 | CC BY-SA 4.0 | profile excerpts; ids in curated manifests | Yu, T. et al. (2018) 'Spider: A Large-Scale Human-Labeled Dataset for Complex and Cross-Domain Semantic Parsing and Text-to-SQL Task', *EMNLP 2018*. |
| FINCH | CC BY-NC 4.0 (not redistributed) | ids only | Singh, A. K., Sarmah, B. and Pasquali, S. (2025) 'FINCH: Financial Intelligence using Natural language for Contextualized SQL Handling'. |
| BookSQL (via FINCH) | CC BY-NC-SA 4.0, gated (not redistributed) | ids only; no text quoted anywhere | Kumar, R. et al. (2024) 'BookSQL: A Large Scale Text-to-SQL Dataset for Accounting Domain', *NAACL 2024*. |
| BIRD (via FINCH) | CC BY-SA 4.0 | ids only | Li, J. et al. (2023) 'Can LLM Already Serve as A Database Interface? A BIg Bench for Large-Scale Database Grounded Text-to-SQLs', *NeurIPS 2023*. |
| CoNaLa | MIT (content from Stack Overflow, CC BY-SA) | profile excerpts; ids in curated manifests | Yin, P. et al. (2018) 'Learning to Mine Aligned Code and Natural Language Pairs from Stack Overflow', *MSR 2018*. |
| MBPP | CC BY 4.0 | profile excerpts; ids in curated manifests | Austin, J. et al. (2021) 'Program Synthesis with Large Language Models', arXiv:2108.07732. |
| DS-1000 | CC BY-SA 4.0 | profile excerpts; ids in curated manifests | Lai, Y. et al. (2023) 'DS-1000: A Natural and Reliable Benchmark for Data Science Code Generation', *ICML 2023*. |
| FinQA | MIT | profile excerpts (profiled only) | Chen, Z. et al. (2021) 'FinQA: A Dataset of Numerical Reasoning over Financial Data', *EMNLP 2021*. |
| UCI Online Retail II | CC BY 4.0 | profile excerpts; paired-benchmark fixtures (derived) | Chen, D. (2012) 'Online Retail II' [Dataset]. UCI Machine Learning Repository. https://doi.org/10.24432/C5CG6D. |
| SEC Financial Statement Data Sets | U.S. government public information | paired-benchmark fixtures (derived) | U.S. SEC, Division of Economic and Risk Analysis, 'Financial Statement Data Sets'. https://www.sec.gov/dera/data/financial-statement-data-sets. |

The project's synthetic data (`data/synthetic/`) and its documentation are original work under the MIT licence.
This notice is not legal advice; check the upstream terms before any redistribution or commercial use.
