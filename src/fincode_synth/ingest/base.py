"""Shared ingestion helpers for public datasets (DESIGN.md §1 1B, §9).

Conventions
-----------
* Downloads land in ``data/raw/<source_id>/`` (git-ignored). They are **untrusted data**: never
  import or execute anything from those directories; parse them only as data.
* Every source writes ``data/manifests/<source_id>.json`` (tracked) recording URLs, pinned
  revision, licence, retrieval time, byte sizes, SHA-256 and record counts, plus the environment.
* Network access is confined to this package (DESIGN.md §3).
* Hugging Face files are pinned to a commit ``revision`` so re-ingestion is reproducible.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Mapping

from ..common.env import environment, repo_root
from ..common.io import write_json

__all__ = [
    "RAW_ROOT", "MANIFEST_ROOT", "UA_DEFAULT", "ca_bundle", "download", "hf_dataset_info", "hf_resolve_url",
    "load_sources_config", "raw_dir", "utc_now", "write_manifest",
]

ROOT = repo_root()
RAW_ROOT = ROOT / "data" / "raw"
MANIFEST_ROOT = ROOT / "data" / "manifests"
UA_DEFAULT = "FinCodeSynth-academic-research/1.0 (LJMU MSc thesis; dataset ingestion)"


def ca_bundle() -> str | bool:
    """CA bundle for TLS verification (verification is never disabled).

    Corporate networks often re-sign TLS with an internal root CA. When ``REQUESTS_CA_BUNDLE`` is
    not set, the public certifi roots are combined with any extra roots the environment declares
    (``NODE_EXTRA_CA_CERTS`` / ``SSL_CERT_FILE``) into ``data/interim/ca-bundle.pem``.
    """
    import os

    if os.environ.get("REQUESTS_CA_BUNDLE"):
        return os.environ["REQUESTS_CA_BUNDLE"]
    extras = [os.environ.get(k) for k in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")]
    extras = [e for e in extras if e and Path(e).is_file()]
    try:
        import certifi

        base = certifi.where()
    except Exception:  # pragma: no cover
        return True
    if not extras:
        return base
    out = ROOT / "data" / "interim" / "ca-bundle.pem"
    out.parent.mkdir(parents=True, exist_ok=True)
    parts = [Path(base).read_text(encoding="utf-8")] + [Path(e).read_text(encoding="utf-8", errors="ignore") for e in extras]
    text = "\n".join(parts)
    if not out.exists() or out.read_text(encoding="utf-8") != text:
        out.write_text(text, encoding="utf-8")
    return str(out)


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def raw_dir(source_id: str) -> Path:
    p = RAW_ROOT / source_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: str | Path, *, headers: Mapping[str, str] | None = None, retries: int = 4,
             timeout: float = 60.0, force: bool = False, expected_sha256: str | None = None) -> dict[str, Any]:
    """Stream ``url`` to ``dest`` (atomic rename) and return a file record for the manifest.

    An existing file is reused unless ``force``; its SHA-256 is still recomputed and checked
    against ``expected_sha256`` when given.
    """
    import requests  # imported lazily: only ingestion needs network libraries

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    hdrs = {"User-Agent": UA_DEFAULT, **(headers or {})}
    meta: dict[str, Any] = {"url": url, "path": str(dest.relative_to(ROOT)) if dest.is_relative_to(ROOT) else str(dest)}
    if dest.exists() and not force:
        meta.update({"reused": True})
    else:
        tmp = dest.with_suffix(dest.suffix + ".part")
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                with requests.get(url, headers=hdrs, stream=True, timeout=timeout, allow_redirects=True,
                                  verify=ca_bundle()) as r:
                    if r.status_code != 200:
                        raise RuntimeError(f"HTTP {r.status_code} for {url}")
                    with tmp.open("wb") as fh:
                        for chunk in r.iter_content(chunk_size=1 << 20):
                            if chunk:
                                fh.write(chunk)
                    meta.update({"http_status": r.status_code, "etag": r.headers.get("ETag"),
                                 "last_modified": r.headers.get("Last-Modified"), "final_url": r.url})
                tmp.replace(dest)
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001 - retried, then re-raised
                last_exc = exc
                time.sleep(min(2 ** attempt, 20))
        if last_exc is not None:
            raise last_exc
        meta["reused"] = False
    meta["bytes"] = dest.stat().st_size
    meta["sha256"] = _sha256(dest)
    meta["retrieved_utc"] = utc_now()
    if expected_sha256 and meta["sha256"] != expected_sha256:
        raise ValueError(f"checksum mismatch for {dest}: {meta['sha256']} != {expected_sha256}")
    return meta


def hf_dataset_info(repo_id: str, revision: str | None = None) -> dict[str, Any]:
    """Hugging Face dataset metadata: pinned commit ``sha``, licence tags, last modified, files."""
    import requests

    url = f"https://huggingface.co/api/datasets/{repo_id}" + (f"/revision/{revision}" if revision else "")
    r = requests.get(url, headers={"User-Agent": UA_DEFAULT}, timeout=60, verify=ca_bundle())
    r.raise_for_status()
    info = r.json()
    card = info.get("cardData") or {}
    lic = card.get("license") or [t.split(":", 1)[1] for t in info.get("tags", []) if t.startswith("license:")]
    return {
        "repo_id": repo_id,
        "sha": info.get("sha"),
        "last_modified": info.get("lastModified"),
        "license": lic,
        "gated": info.get("gated"),
        "files": [s.get("rfilename") for s in info.get("siblings", [])],
    }


def hf_resolve_url(repo_id: str, path: str, revision: str = "main") -> str:
    return f"https://huggingface.co/datasets/{repo_id}/resolve/{revision}/{path}"


def write_manifest(source_id: str, manifest: Mapping[str, Any]) -> Path:
    """Write ``data/manifests/<source_id>.json`` with the environment record attached."""
    out = MANIFEST_ROOT / f"{source_id}.json"
    payload = {"source_id": source_id, **manifest, "environment": environment()}
    write_json(out, payload)
    return out


def load_sources_config(path: str | Path | None = None) -> dict[str, Any]:
    import yaml

    p = Path(path) if path else ROOT / "configs" / "dataset_sources.yaml"
    with p.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def read_manifest(source_id: str) -> dict[str, Any] | None:
    p = MANIFEST_ROOT / f"{source_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
