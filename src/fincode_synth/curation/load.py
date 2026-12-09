"""Iterate curated FinCodeSynth v2.0 records (deliverable 1E).

    from fincode_synth.curation.load import iter_curated, load_slice
    train = list(iter_curated(partition="train", language="sql"))          # all SQL training pools
    test = load_slice("unseen_schema")                                       # synthetic + FINCH reserved
    for rec in iter_curated(pool="general_sql.validation"): ...

Internal records come from the committed gzip files. External records (FINCH, Spider, CoNaLa,
MBPP, DS-1000) come from ``_external/`` – rebuilt from ``data/interim`` by
``python -m fincode_synth.curation.freeze --rebuild-external`` (or automatically with
``rebuild_missing=True``); every rebuilt record is hash-checked against its id manifest.
Only ``model_input(rec)`` (``common.records``) may be shown to a model.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from .config import Config, load_config
from .freeze import EXTERNAL_DIR, MANIFEST, iter_gz_jsonl, rebuild_external

__all__ = ["iter_curated", "load_manifest", "load_slice"]


def _curated(cfg: Config, root: Path | None) -> Path:
    return root or cfg.path(cfg.splits["output"]["curated_dir"])


def load_manifest(root: Path | None = None, cfg: Config | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    return json.loads((_curated(cfg, root) / MANIFEST).read_text(encoding="utf-8"))


def _files(man: dict[str, Any], curated: Path, include_external: bool, rebuild_missing: bool,
           cfg: Config) -> list[Path]:
    paths = [curated / rel for rel in sorted(man["files"]) if rel.endswith(".jsonl.gz")]
    if include_external:
        ext = [rel for rel in sorted(man["files"]) if rel.endswith(".ids.jsonl")]
        targets = [curated / EXTERNAL_DIR / Path(rel).name.replace(".ids.jsonl", ".jsonl.gz") for rel in ext]
        if any(not t.exists() for t in targets):
            if not rebuild_missing:
                missing = [t.name for t in targets if not t.exists()]
                raise FileNotFoundError(f"external records not rebuilt ({missing[:3]}...); run "
                                        "`python -m fincode_synth.curation.freeze --rebuild-external` "
                                        "or pass rebuild_missing=True")
            res = rebuild_external(cfg, curated, write=True)
            if res["sha_mismatch"] or res["missing"]:
                raise RuntimeError("external rebuild does not reproduce the frozen hashes")
        paths += targets
    return paths


def iter_curated(*, pool: str | None = None, partition: str | None = None, slice: str | None = None,
                 language: str | None = None, source: str | None = None, include_external: bool = True,
                 rebuild_missing: bool = False, root: Path | None = None,
                 cfg: Config | None = None) -> Iterator[dict[str, Any]]:
    """Yield curated records filtered by pool (e.g. ``finance_sql.train``), partition
    (train/validation/test), evaluation slice or view, language and source registry id."""
    cfg = cfg or load_config()
    curated = _curated(cfg, root)
    man = load_manifest(curated, cfg)
    for p in _files(man, curated, include_external, rebuild_missing, cfg):
        for rec in iter_gz_jsonl(p):
            cur = rec.get("curation") or {}
            if pool and cur.get("pool") != pool:
                continue
            if partition and rec.get("split") != partition:
                continue
            if slice and slice not in (rec.get("eval_slices") or []):
                continue
            if language and rec.get("language") != language:
                continue
            if source and _source_id(rec) != source:
                continue
            yield rec


_SOURCE_IDS = {"FinCodeSynth synthetic v2": "synthetic_v2", "FINCH": "finch", "Spider": "spider",
               "CoNaLa": "conala", "MBPP": "mbpp", "DS-1000": "ds1000"}


def _source_id(rec: dict[str, Any]) -> str:
    ds = (rec.get("source") or {}).get("dataset", "")
    if rec.get("corpus") == "paired_financial":
        return "paired"
    return _SOURCE_IDS.get(ds, ds)


def load_slice(name: str, **kw: Any) -> list[dict[str, Any]]:
    """All records of an evaluation slice or view, sorted by ``task_id``; the set of ids is checked
    against ``FROZEN_MANIFEST.json``."""
    cfg = kw.pop("cfg", None) or load_config()
    root = kw.pop("root", None)
    man = load_manifest(root, cfg)
    want = {t for t, _ in man["slices"][name]["records"]}
    recs = sorted((r for r in iter_curated(partition="test", root=root, cfg=cfg, **kw) if r["task_id"] in want),
                  key=lambda r: r["task_id"])
    if kw.get("include_external", True) and {r["task_id"] for r in recs} != want:
        raise RuntimeError(f"slice {name}: loaded records differ from the frozen manifest")
    return recs
