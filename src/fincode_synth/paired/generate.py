"""Build the paired real-world SQL/Pandas financial benchmark (deliverable 1D).

Each module in :mod:`fincode_synth.paired.sources` follows the same interface as the synthetic v2
domain modules (see :mod:`fincode_synth.synthetic_v2.generate`): ``DB_ID``, ``DOMAIN``, ``RULES``,
``SOURCE`` (provenance dict: dataset, license, url, source_version, data_origin="derived"),
``build_fixtures(seed)`` – fixtures are **samples of the real public data** (read from the
git-ignored ``data/interim/<source>/`` produced by 1B) plus a hand-crafted edge fixture – and
``build_specs(fixtures, rng)``. Every family has both an SQL and a Pandas reference, an independent
oracle, and is validated on every listed fixture; records go to corpus ``paired_financial`` and are
**evaluation-only** (never used for training).

    python -m fincode_synth.paired.generate [--only uci_retail sec_financials] [--out data/paired]
"""
from __future__ import annotations

import argparse
import importlib
import pkgutil
from pathlib import Path
from typing import Any

from ..common.env import repo_root
from ..tasks.pipeline import run_pipeline

GENERATOR = "fincode_synth.paired"
GENERATOR_VERSION = "1.0.0"


def source_modules(only: list[str] | None = None) -> list[Any]:
    from . import sources

    mods = []
    for info in sorted(pkgutil.iter_modules(sources.__path__), key=lambda m: m.name):
        if info.name.startswith("_") or (only and info.name not in only):
            continue
        mods.append(importlib.import_module(f"{sources.__name__}.{info.name}"))
    return mods


def generate(out_root: Path, seed: int, only: list[str] | None = None, allow_failures: bool = False) -> int:
    mods = source_modules(only)
    # provenance comes from each module's SOURCE; run per module so defaults never mix
    rc = 0
    if len(mods) == 1:
        m = mods[0]
        return run_pipeline(mods, out_root, seed, generator=GENERATOR, generator_version=GENERATOR_VERSION,
                            source_defaults=dict(m.SOURCE), corpus_base="paired_financial",
                            allow_failures=allow_failures, title="FinCodeSynth paired benchmark")
    # several modules: each spec already carries its module SOURCE (set in build_specs via spec.source)
    rc = run_pipeline(mods, out_root, seed, generator=GENERATOR, generator_version=GENERATOR_VERSION,
                      source_defaults={"data_origin": "derived"}, corpus_base="paired_financial",
                      allow_failures=allow_failures, title="FinCodeSynth paired benchmark")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=repo_root() / "data" / "paired")
    ap.add_argument("--seed", type=int, default=20260201)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--allow-failures", action="store_true")
    a = ap.parse_args(argv)
    return generate(a.out, a.seed, a.only, a.allow_failures)


if __name__ == "__main__":
    raise SystemExit(main())
