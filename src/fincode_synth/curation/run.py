"""End-to-end curation of FinCodeSynth v2.0 (deliverable 1E): load → gates → dedup → split →
leakage → freeze → reports. Deterministic (all seeds and quotas in ``configs/dataset_splits.yaml``).

    PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.curation.run
    PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.curation.run --paired data/interim/paired_uci/tasks.jsonl \
        data/interim/paired_sec/tasks.jsonl

``--paired`` overrides the configured paired inputs (default ``data/paired/tasks.jsonl``, optional);
``--no-paired`` ignores them. The run aborts **before** freezing (exit code 2) when the leakage
acceptance check finds any prohibited overlap; ``reports/phase1e/leakage_report.csv`` is still written.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Sequence

from . import dedup, freeze as freeze_mod, gates, leakage, split
from ..common.env import git_info
from .config import load_config, write_sources
from .inputs import load_inputs
from .reports import Funnel, write_reports

__all__ = ["main", "run"]


def run(*, paired: Sequence[Path] | None = None, reverify: bool = True, do_freeze: bool = True,
        allow_dirty: bool = False, log=print) -> int:
    t0 = time.time()
    if do_freeze and not allow_dirty and git_info().get("code_dirty"):
        log("[run] code or configuration has uncommitted changes - refusing to freeze "
            "(commit first so the manifest identifies the code, or pass --allow-dirty)")
        return 4
    write_sources()  # regenerate the merged registry from configs/sources/*.yaml (byte-stable)
    cfg = load_config()
    items, stats = load_inputs(cfg, paired=paired, reverify=reverify, log=log)
    funnel = Funnel()
    funnel.snap("loaded", items)
    stages: dict = {}
    stages["eval_intended"] = split.mark_eval_intended(items, cfg)
    stages["gate_exclusions"] = split.exclude_failing(items, cfg)
    funnel.snap("gates", items)
    stages["cross_source"] = dedup.cross_source(items, cfg)
    funnel.snap("cross_source", items)
    stages["conflicts"] = dedup.conflicts(items, cfg)
    funnel.snap("conflicts", items)
    stages["exact"] = dedup.exact(items, cfg)
    funnel.snap("exact_dedup", items)
    stages["quotas"] = dedup.quotas(items, cfg)
    funnel.snap("quota", items)
    stages["groups"] = dedup.group(items, cfg, log=log)
    stages["split"] = split.assign(items, cfg, log=log)
    funnel.snap("curated", items)
    gates.finalise(items)
    log("[leakage] verifying ...")
    rows = leakage.verify(items, cfg)
    nonzero = [r for r in rows if r["overlaps"]]
    log(f"[leakage] {len(rows)} checks, {len(nonzero)} non-zero")
    manifest = rebuild = problems = None
    rc = 0
    if nonzero:
        rc = 2
        do_freeze = False
        log("[leakage] prohibited overlaps remain - NOT freezing")
    if do_freeze:
        fr = freeze_mod.freeze(items, cfg, log=log)
        manifest, rebuild = fr["manifest"], fr.get("rebuild")
        problems = freeze_mod.verify(cfg, external=False, require_inputs=True, log=log)
        if problems:
            rc = 3
    write_reports(items, cfg, stats=stats, funnel=funnel, stages=stages, leak_rows=rows, manifest=manifest,
                  verify_problems=problems, rebuild=rebuild, runtime_s=round(time.time() - t0, 1))
    if nonzero:
        try:
            leakage.assert_clean(rows)
        except leakage.LeakageError as exc:
            print(str(exc), file=sys.stderr)
    log(f"[run] done in {time.time() - t0:.1f}s (exit {rc})")
    return rc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FinCodeSynth 1E curation pipeline")
    ap.add_argument("--paired", nargs="*", type=Path, default=None,
                    help="paired benchmark tasks.jsonl file(s) (default: configs/dataset_splits.yaml inputs.paired)")
    ap.add_argument("--no-paired", action="store_true", help="ignore paired inputs")
    ap.add_argument("--no-reverify", action="store_true", help="trust recorded internal gate outcomes (no re-execution)")
    ap.add_argument("--no-freeze", action="store_true", help="stop after leakage verification and reports")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="freeze even when src/ or configs/ have uncommitted changes (recorded as code_dirty)")
    a = ap.parse_args(argv)
    paired = [] if a.no_paired else a.paired
    return run(paired=paired, reverify=not a.no_reverify, do_freeze=not a.no_freeze, allow_dirty=a.allow_dirty)


if __name__ == "__main__":
    raise SystemExit(main())
