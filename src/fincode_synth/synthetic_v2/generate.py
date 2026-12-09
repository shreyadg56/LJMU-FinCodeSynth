"""FinCodeSynth synthetic v2 generator (deliverable 1C).

Each module in :mod:`fincode_synth.synthetic_v2.domains` defines **one database** and exposes::

    DB_ID: str                       # e.g. "retail_pos"
    DOMAIN: str                      # v2 domain enum, e.g. "retail"
    RULES: dict[str, dict]           # business-rule dictionary entries used by its templates
    def build_fixtures(seed: int) -> list[Fixture]
        # ≥ 3 fixtures: f"{DB_ID}__clean_a", f"{DB_ID}__clean_b" (different seed/size) and
        # f"{DB_ID}__edge" (hand-crafted edge cases); optional f"{DB_ID}__quality" with
        # controlled defects (materialised with enforce_fk=False when it holds orphan keys).
    def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list[TaskSpec]

``python -m fincode_synth.synthetic_v2.generate`` materialises every fixture, validates every
family against its independent oracle on every listed fixture (``tasks.build``) and writes::

    data/synthetic/v2/fixtures/<fixture_id>/{*.csv, fixture.sqlite, fixture.json}
    data/synthetic/v2/tasks.jsonl              # records of families that passed every gate
    data/synthetic/v2/rejected_families.jsonl  # families that failed a gate (with reasons)
    data/synthetic/v2/family_report.csv        # one row per family × language
    data/synthetic/v2/schema_catalogue.{json,md}
    data/synthetic/v2/business_rules.{json,md}
    data/synthetic/v2/generation_manifest.json # counts, seed, environment, SHA-256 of outputs
"""
from __future__ import annotations

import argparse
import importlib
import pkgutil
from pathlib import Path
from typing import Any

from ..common.env import repo_root
from ..tasks.pipeline import _stable_offset, run_pipeline  # noqa: F401 (re-exported for tests)

GENERATOR = "fincode_synth.synthetic_v2"
GENERATOR_VERSION = "2.0.0"
SOURCE_DEFAULTS = {"dataset": "FinCodeSynth synthetic v2", "data_origin": "synthetic", "license": "MIT",
                   "source_version": GENERATOR_VERSION, "url": "https://github.com/shreyadg-git/LJMU-FinCodeSynth"}


def domain_modules(only: list[str] | None = None) -> list[Any]:
    from . import domains

    mods = []
    for info in sorted(pkgutil.iter_modules(domains.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        if only and info.name not in only:
            continue
        mods.append(importlib.import_module(f"{domains.__name__}.{info.name}"))
    return mods


def generate(out_root: Path, seed: int, only: list[str] | None = None, allow_failures: bool = False) -> int:
    return run_pipeline(domain_modules(only), out_root, seed, generator=GENERATOR,
                        generator_version=GENERATOR_VERSION, source_defaults=SOURCE_DEFAULTS,
                        allow_failures=allow_failures, title="FinCodeSynth synthetic v2")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=repo_root() / "data" / "synthetic" / "v2")
    ap.add_argument("--seed", type=int, default=20260101)
    ap.add_argument("--only", nargs="*", help="domain module names to build (default: all)")
    ap.add_argument("--allow-failures", action="store_true")
    a = ap.parse_args(argv)
    return generate(a.out, a.seed, a.only, a.allow_failures)


if __name__ == "__main__":
    raise SystemExit(main())
