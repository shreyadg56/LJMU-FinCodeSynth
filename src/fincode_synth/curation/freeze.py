"""Freeze the curated corpora of FinCodeSynth v2.0 (deliverable 1E, DESIGN.md §8–9).

Layout of ``data/curated/v2.0/`` (commit-friendly):

* our own data (synthetic v2, paired benchmark) as **deterministic gzip JSONL** (``mtime=0``, no file
  name in the header, records sorted by ``task_id``, full v2 records plus a ``curation`` block):
  ``finance/{train,validation}.jsonl.gz`` and ``eval/<slice>.jsonl.gz``;
* views as id lists: ``eval/paraphrase.ids.txt``, ``eval/financial_edge_case.ids.txt``;
* licence-restricted external content (FINCH/BookSQL, Spider, CoNaLa, MBPP, DS-1000) is **never**
  written here – only id manifests ``external/<pool>.<source>.ids.jsonl`` (task id, source record id,
  partition, slices, group, flags, compact gate vector, SHA-256 of the curated record and of the
  source record). :func:`rebuild_external` reconstructs those records deterministically from the
  git-ignored ``data/interim`` into the git-ignored ``_external/`` directory and checks every hash;
* ``FROZEN_MANIFEST.json`` – dataset version, configuration hashes, hashes of the internal inputs the
  expected outputs depend on (``inputs_sha256``: tasks.jsonl and fixture files), per-file SHA-256,
  per-slice ``[task_id, record SHA-256]`` lists, counts by corpus/partition/language/domain/category/
  difficulty, and the environment. ``content_sha256`` covers everything except the environment block.

``python -m fincode_synth.curation.freeze --verify`` recomputes every hash and fails on any change;
``--rebuild-external`` regenerates ``_external/`` (add ``--verify`` to also check it).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from ..common.env import environment
from ..common.io import canonical_json, sha256_file, write_json, write_text
from ..common.keys import record_keys
from .config import Config, config_hashes, load_config
from .gates import GATES, gate_vector, gates_from_vector
from .inputs import EXTERNAL_SOURCES, INTERNAL_SOURCES, source_path
from .items import Item, stream_records
from .leakage import EVAL_SLICES

__all__ = ["MANIFEST", "curate_record", "freeze", "iter_gz_jsonl", "record_sha", "rebuild_external",
           "verify", "write_gz_jsonl"]

MANIFEST = "FROZEN_MANIFEST.json"
EXTERNAL_DIR = "_external"
MANAGED = ("finance", "eval", "external")


# ------------------------------------------------------------------------------- primitives
def record_sha(rec: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of a record (DESIGN.md §4 ``canonical_json``)."""
    return hashlib.sha256(canonical_json(rec).encode("utf-8")).hexdigest()


def write_gz_jsonl(path: Path, records: Iterable[Mapping[str, Any]], level: int = 9) -> int:
    """Byte-deterministic gzip JSONL: ``mtime=0``, empty header file name, sorted keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, compresslevel=level, mtime=0) as gz:
        for rec in records:
            gz.write((json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
            n += 1
    return n


def iter_gz_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def curation_block(it: Item, cfg: Config) -> dict[str, Any]:
    return {"curated_version": cfg.splits["curated_version"], "partition": it.partition, "pool": it.pool,
            "primary_slice": it.primary_slice, "slices": sorted(it.slices) if it.partition == "test" else [],
            "group_id": it.group, "flags": sorted(f for f in it.flags if f in cfg.rules.get("flags", {})),
            "gates": {g: it.gates.get(g) for g in GATES}}


def curate_record(rec: Mapping[str, Any], block: Mapping[str, Any]) -> dict[str, Any]:
    """The curated record: the source record with ``split`` / ``eval_slices`` filled and a
    ``curation`` block; the generator's own ``eval_slices`` tags move to ``curation.source_eval_tags``.
    Stored ``keys`` are recomputed with the current :func:`common.keys.record_keys` (same key names),
    so records ingested before a normalisation fix never carry stale digests.
    A pure function of (source record, block), so external records can be rebuilt bit-identically."""
    out = dict(rec)
    stored = rec.get("keys")
    if isinstance(stored, Mapping) and stored:
        fresh = record_keys(rec)
        out["keys"] = {k: fresh.get(k, v) for k, v in stored.items()}
    out["split"] = block["partition"]
    out["eval_slices"] = list(block["slices"])
    out["curation"] = {**dict(block), "source_eval_tags": sorted(rec.get("eval_slices") or [])}
    return out


def target_file(it: Item) -> str:
    if it.source in EXTERNAL_SOURCES:
        return f"external/{it.pool}.{it.source}.ids.jsonl"
    if it.partition == "test":
        return f"eval/{it.primary_slice}.jsonl.gz"
    return f"finance/{it.partition}.jsonl.gz"


def _ids_line(it: Item, block: Mapping[str, Any], sha: str, src_sha: str, codes: Mapping[str, str]) -> dict[str, Any]:
    return {"task_id": it.task_id, "source": it.source, "source_record_id": it.source_record_id,
            "partition": block["partition"], "pool": block["pool"], "primary_slice": block["primary_slice"],
            "slices": block["slices"], "group_id": block["group_id"], "flags": block["flags"],
            "gates": gate_vector(it, codes), "sha256": sha, "source_sha256": src_sha}


def _block_from_ids(line: Mapping[str, Any], cfg: Config) -> dict[str, Any]:
    return {"curated_version": cfg.splits["curated_version"], "partition": line["partition"], "pool": line["pool"],
            "primary_slice": line["primary_slice"], "slices": list(line["slices"]), "group_id": line["group_id"],
            "flags": list(line["flags"]), "gates": gates_from_vector(line["gates"], cfg.rules["outcome_codes"])}


# -------------------------------------------------------------------------- external rebuild
def _external_ids(curated: Path) -> dict[str, dict[str, tuple[str, dict[str, Any]]]]:
    """``{source: {task_id: (ids_file, line)}}`` from ``external/*.ids.jsonl``."""
    out: dict[str, dict[str, tuple[str, dict[str, Any]]]] = defaultdict(dict)
    for p in sorted((curated / "external").glob("*.ids.jsonl")):
        rel = p.relative_to(curated).as_posix()
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                out[d["source"]][d["task_id"]] = (rel, d)
    return out


def rebuild_external(cfg: Config, curated: Path | None = None, *, write: bool = True,
                     log: Callable[[str], None] = print) -> dict[str, Any]:
    """Reconstruct every external curated record from ``data/interim`` using the id manifests,
    check the record and source SHA-256 and (``write``) write ``_external/<ids name>.jsonl.gz``.
    Returns ``{"records", "missing", "sha_mismatch", "source_changed", "files"}``."""
    curated = curated or cfg.path(cfg.splits["output"]["curated_dir"])
    ids = _external_ids(curated)
    out_dir = curated / EXTERNAL_DIR
    level = int(cfg.splits["output"].get("external_gzip_level", 6))
    res: dict[str, Any] = {"records": 0, "missing": [], "sha_mismatch": [], "source_changed": [], "files": {}}
    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for source in EXTERNAL_SOURCES:
        want = ids.get(source)
        if not want:
            continue
        paths = [p for p in source_path(cfg, source) if p.exists()]
        if not paths:
            res["missing"] += sorted(want)
            log(f"[rebuild] {source}: input missing in data/interim - {len(want)} records not rebuilt")
            continue
        seen: set[str] = set()
        for path in paths:
            for rec, _ in stream_records(path):
                hit = want.get(rec["task_id"])
                if hit is None:
                    continue
                rel, line = hit
                seen.add(rec["task_id"])
                if record_sha(rec) != line["source_sha256"]:
                    res["source_changed"].append(rec["task_id"])
                cur = curate_record(rec, _block_from_ids(line, cfg))
                if record_sha(cur) != line["sha256"]:
                    res["sha_mismatch"].append(rec["task_id"])
                by_file[rel].append(cur)
                res["records"] += 1
        res["missing"] += sorted(set(want) - seen)
    if write:
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        write_text(out_dir / ".gitignore", "# rebuilt locally from data/interim; licence-restricted, never commit\n*")
        for rel, recs in sorted(by_file.items()):
            name = Path(rel).name.replace(".ids.jsonl", ".jsonl.gz")
            recs.sort(key=lambda r: r["task_id"])
            write_gz_jsonl(out_dir / name, recs, level)
            res["files"][f"{EXTERNAL_DIR}/{name}"] = len(recs)
    log(f"[rebuild] external records {res['records']}, missing {len(res['missing'])}, "
        f"sha mismatches {len(res['sha_mismatch'])}, source changes {len(res['source_changed'])}")
    return res


# ------------------------------------------------------------------------------------ freeze
def _counts(kept: Sequence[Item]) -> dict[str, Any]:
    def c(fn: Callable[[Item], str]) -> dict[str, int]:
        return dict(sorted(Counter(fn(it) for it in kept).items()))
    return {
        "total": len(kept),
        "by_pool_language": c(lambda it: f"{it.pool}|{it.language}"),
        "by_corpus_partition": c(lambda it: f"{it.corpus}|{it.partition}"),
        "by_source_partition": c(lambda it: f"{it.source}|{it.partition}"),
        "by_partition_language": c(lambda it: f"{it.partition}|{it.language}"),
        "by_domain": c(lambda it: it.domain),
        "by_category": c(lambda it: it.category),
        "by_difficulty": c(lambda it: it.difficulty),
        "by_slice": dict(sorted(Counter(s for it in kept if it.partition == "test" for s in it.slices).items())),
    }


def _manifest_core_sha(man: Mapping[str, Any]) -> str:
    core = {k: v for k, v in man.items() if k not in ("environment", "content_sha256")}
    return hashlib.sha256(canonical_json(core).encode("utf-8")).hexdigest()


def input_hashes(cfg: Config) -> dict[str, str]:
    """SHA-256 of every internal input the frozen expected outputs depend on: each internal
    ``tasks.jsonl`` and every file of its ``fixtures/`` tree (CSV, SQLite, fixture.json). They are
    git-ignored build outputs, so the manifest pins them and :func:`verify` detects fixture drift."""
    out: dict[str, str] = {}
    for source in INTERNAL_SOURCES:
        for path in source_path(cfg, source):
            if not path.exists():
                continue
            out[path.relative_to(cfg.root).as_posix()] = sha256_file(path)
            for p in sorted((path.parent / "fixtures").rglob("*")):
                if p.is_file() and not p.name.startswith("."):
                    out[p.relative_to(cfg.root).as_posix()] = sha256_file(p)
    return dict(sorted(out.items()))


def freeze(items: Sequence[Item], cfg: Config, *, log: Callable[[str], None] = print,
           rebuild: bool = True) -> dict[str, Any]:
    """Write ``data/curated/v2.0`` from the curated items (see module docstring)."""
    curated = cfg.path(cfg.splits["output"]["curated_dir"])
    curated.mkdir(parents=True, exist_ok=True)
    for sub in MANAGED:
        if (curated / sub).exists():
            shutil.rmtree(curated / sub)
    if (curated / MANIFEST).exists():
        (curated / MANIFEST).unlink()
    codes = cfg.rules["outcome_codes"]
    level = int(cfg.splits["output"].get("gzip_level", 9))
    kept = sorted((it for it in items if it.kept), key=lambda it: it.task_id)
    sha_of: dict[str, str] = {}

    # internal records -> gzip JSONL
    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in kept:
        if it.source in EXTERNAL_SOURCES:
            continue
        cur = curate_record(it.record or {}, curation_block(it, cfg))
        sha_of[it.task_id] = record_sha(cur)
        by_file[target_file(it)].append(cur)
    files: dict[str, dict[str, Any]] = {}
    for rel, recs in sorted(by_file.items()):
        n = write_gz_jsonl(curated / rel, recs, level)
        files[rel] = {"records": n}

    # external records -> id manifests (hashes computed from the interim source records)
    ext = [it for it in kept if it.source in EXTERNAL_SOURCES]
    lines_by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    want = {it.task_id: it for it in ext}
    by_source: dict[str, set[str]] = defaultdict(set)
    for it in ext:
        by_source[it.source].add(it.task_id)
    for source in EXTERNAL_SOURCES:
        if not by_source.get(source):
            continue
        found = 0
        for path in source_path(cfg, source):
            if not path.exists():
                continue
            for rec, _ in stream_records(path):
                it = want.get(rec["task_id"])
                if it is None or it.source != source:
                    continue
                block = curation_block(it, cfg)
                sha = record_sha(curate_record(rec, block))
                sha_of[it.task_id] = sha
                lines_by_file[target_file(it)].append(_ids_line(it, block, sha, record_sha(rec), codes))
                found += 1
        if found != len(by_source[source]):
            raise RuntimeError(f"{source}: {len(by_source[source]) - found} curated records not found in data/interim")
    for rel, lines in sorted(lines_by_file.items()):
        lines.sort(key=lambda d: d["task_id"])
        write_text(curated / rel, "\n".join(json.dumps(d, sort_keys=True, ensure_ascii=False) for d in lines))
        files[rel] = {"records": len(lines)}

    # views as id lists
    views = {"paraphrase": "eval/paraphrase.ids.txt", "financial_edge_case": "eval/financial_edge_case.ids.txt"}
    for view, rel in views.items():
        ids = [it.task_id for it in kept if it.partition == "test" and view in it.slices]
        write_text(curated / rel, "\n".join(ids))
        files[rel] = {"records": len(ids)}
    for rel in files:
        p = curated / rel
        files[rel].update(sha256=sha256_file(p), bytes=p.stat().st_size)

    slices = {}
    for s in EVAL_SLICES:
        mem = [it for it in kept if it.partition == "test" and s in it.slices]
        slices[s] = {"count": len(mem), "records": [[it.task_id, sha_of[it.task_id]] for it in mem]}
    pools: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "files": set()})
    for it in kept:
        pools[it.pool]["count"] += 1
        pools[it.pool]["files"].add(target_file(it))
    man = {
        "dataset": "FinCodeSynth",
        "curated_version": cfg.splits["curated_version"],
        "dataset_version": cfg.splits["dataset_version"],
        "seed": cfg.seed,
        "config_sha256": config_hashes(cfg.root),
        "inputs_sha256": input_hashes(cfg),
        "gate_order": list(GATES),
        "outcome_codes": dict(codes),
        "files": files,
        "pools": {p: {"count": v["count"], "files": sorted(v["files"])} for p, v in sorted(pools.items())},
        "slices": slices,
        "counts": _counts(kept),
        "external_rebuild": {
            "command": "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.curation.freeze --rebuild-external --verify",
            "target_dir": f"{cfg.splits['output']['curated_dir']}/{EXTERNAL_DIR}",
            "note": "external benchmark content is licence-restricted (FINCH CC BY-NC 4.0 with BookSQL no-redistribution and "
                    "upstream ShareAlike terms; Spider/DS-1000 CC BY-SA 4.0; CoNaLa MIT/Stack Overflow CC BY-SA; MBPP CC BY 4.0) "
                    "and is reconstructed from data/interim (1B outputs) by id; every record hash is checked",
        },
    }
    man["content_sha256"] = _manifest_core_sha(man)
    man["environment"] = environment(cfg.seed, cfg.root)
    write_json(curated / MANIFEST, man)
    log(f"[freeze] {len(files)} files, {len(kept)} records, content_sha256 {man['content_sha256'][:16]}")
    out: dict[str, Any] = {"manifest": man}
    if rebuild:
        out["rebuild"] = rebuild_external(cfg, curated, write=True, log=log)
        if out["rebuild"]["sha_mismatch"] or out["rebuild"]["missing"]:
            raise RuntimeError("external rebuild does not reproduce the frozen hashes")
    return out


# ------------------------------------------------------------------------------------ verify
def verify(cfg: Config, curated: Path | None = None, *, external: bool = False, require_inputs: bool = False,
           log: Callable[[str], None] = print) -> list[str]:
    """Recompute every hash of a frozen release; returns a list of problems (empty = intact).

    Internal inputs (``inputs_sha256``: tasks.jsonl and fixtures) are git-ignored build outputs: a
    present file whose hash differs is always a problem; missing files are a problem only with
    ``require_inputs`` (a fresh clone has not regenerated them yet)."""
    curated = curated or cfg.path(cfg.splits["output"]["curated_dir"])
    problems: list[str] = []
    mpath = curated / MANIFEST
    if not mpath.exists():
        return [f"{mpath} missing"]
    man = json.loads(mpath.read_text(encoding="utf-8"))
    if _manifest_core_sha(man) != man.get("content_sha256"):
        problems.append("FROZEN_MANIFEST.json content_sha256 mismatch (manifest edited)")
    now = config_hashes(cfg.root)
    for rel, sha in (man.get("config_sha256") or {}).items():
        if now.get(rel) != sha:
            problems.append(f"config changed since freeze: {rel}")
    missing_inputs = 0
    for rel, sha in (man.get("inputs_sha256") or {}).items():
        p = cfg.root / rel
        if not p.exists():
            missing_inputs += 1
            if require_inputs:
                problems.append(f"internal input missing: {rel}")
        elif sha256_file(p) != sha:
            problems.append(f"internal input changed since freeze: {rel}")
    if missing_inputs:
        log(f"[verify] {missing_inputs} internal input file(s) not present (regenerate with "
            "synthetic_v2.generate / paired.generate to check them)")
    listed = set(man["files"])
    present = {p.relative_to(curated).as_posix() for p in curated.rglob("*") if p.is_file()
               and p.name != MANIFEST and not p.relative_to(curated).as_posix().startswith(EXTERNAL_DIR + "/")}
    for rel in sorted(present - listed):
        problems.append(f"unlisted file: {rel}")
    rec_sha: dict[str, str] = {}
    for rel, meta in sorted(man["files"].items()):
        p = curated / rel
        if not p.exists():
            problems.append(f"missing file: {rel}")
            continue
        if sha256_file(p) != meta["sha256"]:
            problems.append(f"file hash mismatch: {rel}")
        if rel.endswith(".jsonl.gz"):
            prev = ""
            n = 0
            for rec in iter_gz_jsonl(p):
                n += 1
                if rec["task_id"] <= prev:
                    problems.append(f"{rel}: records not sorted by task_id at {rec['task_id']}")
                prev = rec["task_id"]
                rec_sha[rec["task_id"]] = record_sha(rec)
            if n != meta["records"]:
                problems.append(f"{rel}: {n} records, manifest says {meta['records']}")
        elif rel.endswith(".ids.jsonl"):
            lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
            for d in lines:
                rec_sha[d["task_id"]] = d["sha256"]
            if len(lines) != meta["records"]:
                problems.append(f"{rel}: {len(lines)} ids, manifest says {meta['records']}")
    for s, meta in man["slices"].items():
        for tid, sha in meta["records"]:
            if rec_sha.get(tid) != sha:
                problems.append(f"slice {s}: record {tid} changed or missing")
        if len(meta["records"]) != meta["count"]:
            problems.append(f"slice {s}: count mismatch")
    for view in ("paraphrase", "financial_edge_case"):
        rel = f"eval/{view}.ids.txt"
        if rel in man["files"] and (curated / rel).exists():
            ids = [x for x in (curated / rel).read_text(encoding="utf-8").splitlines() if x]
            if sorted(ids) != sorted(t for t, _ in man["slices"].get(view, {}).get("records", [])):
                problems.append(f"view {view}: id list differs from manifest slice")
    if external:
        res = rebuild_external(cfg, curated, write=False, log=log)
        problems += [f"external record missing in data/interim: {t}" for t in res["missing"][:20]]
        problems += [f"external record hash mismatch: {t}" for t in res["sha_mismatch"][:20]]
        if res["source_changed"]:
            problems.append(f"{len(res['source_changed'])} external source records changed upstream")
        ext_dir = curated / EXTERNAL_DIR
        if ext_dir.exists():
            for p in sorted(ext_dir.glob("*.jsonl.gz")):
                for rec in iter_gz_jsonl(p):
                    if rec_sha.get(rec["task_id"]) != record_sha(rec):
                        problems.append(f"{EXTERNAL_DIR}/{p.name}: {rec['task_id']} differs from its id manifest")
                        break
    log(f"[verify] {'OK' if not problems else f'{len(problems)} problem(s)'}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify or rebuild the frozen FinCodeSynth v2.0 release")
    ap.add_argument("--verify", action="store_true", help="recompute every hash; non-zero exit on any change")
    ap.add_argument("--rebuild-external", action="store_true", help="rebuild _external/ from data/interim")
    ap.add_argument("--external", action="store_true", help="with --verify: also re-derive external records")
    ap.add_argument("--require-inputs", action="store_true",
                    help="with --verify: fail when pinned internal tasks/fixtures are missing (not only when changed)")
    ap.add_argument("--curated", type=Path, default=None)
    a = ap.parse_args(argv)
    cfg = load_config()
    rc = 0
    if a.rebuild_external:
        res = rebuild_external(cfg, a.curated, write=True)
        rc |= int(bool(res["missing"] or res["sha_mismatch"]))
    if a.verify:
        problems = verify(cfg, a.curated, external=a.external or a.rebuild_external, require_inputs=a.require_inputs)
        for p in problems[:50]:
            print("  -", p)
        rc |= int(bool(problems))
    if not (a.verify or a.rebuild_external):
        ap.print_help()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
