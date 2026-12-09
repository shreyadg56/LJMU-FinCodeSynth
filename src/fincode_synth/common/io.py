"""Deterministic file I/O helpers (DESIGN.md §3 "Conventions for code").

All writers produce byte-stable output for identical inputs:

* JSON / JSONL: ``sort_keys=True, ensure_ascii=False``, UTF-8, ``\\n`` line endings and a
  trailing newline (DESIGN.md §3).
* CSV: explicit, caller-ordered ``fieldnames``; ``\\n`` line terminator; ``None`` written as an
  empty cell.
* Parent directories are created on demand.

``canonical_json`` is the single canonical serialisation used for record keys
(``content_without_id`` and ``prompt_schema``, DESIGN.md §4).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

__all__ = [
    "canonical_json",
    "iter_jsonl",
    "read_json",
    "read_jsonl",
    "sha256_bytes",
    "sha256_file",
    "sha256_text",
    "write_csv",
    "write_json",
    "write_jsonl",
    "write_text",
]

PathLike = str | Path

_CHUNK = 1 << 20


def canonical_json(obj: Any) -> str:
    """Return the canonical JSON form of ``obj`` (DESIGN.md §4).

    ``sort_keys=True``, ``separators=(",", ":")`` and ``ensure_ascii=False`` so that equal
    objects always serialise to the same string regardless of key insertion order.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def iter_jsonl(path: PathLike) -> Iterator[dict[str, Any]]:
    """Yield one decoded object per non-blank line of a UTF-8 JSONL file.

    Raises ``ValueError`` naming the file and 1-based line number on malformed JSON.
    """
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{p}:{lineno}: invalid JSON ({exc.msg})") from exc


def read_jsonl(path: PathLike) -> list[dict[str, Any]]:
    """Read a UTF-8 JSONL file into a list (blank lines are skipped)."""
    return list(iter_jsonl(path))


def read_json(path: PathLike) -> Any:
    """Read a UTF-8 JSON document."""
    with Path(path).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _ensure_parent(path: PathLike) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def write_jsonl(path: PathLike, records: Iterable[Mapping[str, Any]]) -> int:
    """Write ``records`` as JSONL (sorted keys, UTF-8, one object per line, trailing newline).

    Record order is preserved; callers sort beforehand when order is not meaningful
    (DESIGN.md §3). Returns the number of records written.
    """
    p = _ensure_parent(path)
    n = 0
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False))
            fh.write("\n")
            n += 1
    return n


def write_json(path: PathLike, obj: Any) -> None:
    """Write ``obj`` as pretty JSON (``sort_keys=True, indent=2``) with a trailing newline."""
    p = _ensure_parent(path)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False))
        fh.write("\n")


def write_text(path: PathLike, text: str) -> None:
    """Write UTF-8 text with ``\\n`` newlines, ensuring exactly one trailing newline."""
    p = _ensure_parent(path)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")


def write_csv(path: PathLike, rows: Iterable[Mapping[str, Any]], fieldnames: Sequence[str]) -> int:
    """Write ``rows`` (dicts) to CSV with the explicit column order ``fieldnames``.

    Keys missing from a row are written as empty cells; ``None`` is written as an empty cell;
    a key not in ``fieldnames`` raises ``ValueError`` (so columns are never silently dropped).
    Returns the number of data rows written.
    """
    p = _ensure_parent(path)
    n = 0
    with p.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(fieldnames), restval="", extrasaction="raise",
                                lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
            n += 1
    return n


def sha256_bytes(data: bytes) -> str:
    """Hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Hex SHA-256 of the UTF-8 encoding of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: PathLike) -> str:
    """Hex SHA-256 of a file's bytes, streamed in 1 MiB chunks."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI: print the SHA-256 of each given file (``python -m fincode_synth.common.io FILE...``)."""
    parser = argparse.ArgumentParser(description="Print SHA-256 digests of files (DESIGN.md §8 manifests).")
    parser.add_argument("files", nargs="+", type=Path, help="files to hash")
    args = parser.parse_args(argv)
    for f in args.files:
        print(f"{sha256_file(f)}  {f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
