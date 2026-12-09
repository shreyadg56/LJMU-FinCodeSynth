"""Environment record attached to every Phase 1 artefact (DESIGN.md §2).

``environment()`` captures the interpreter, key library versions, the bundled SQLite version,
the platform, the git commit (and whether the working tree is dirty), a UTC timestamp and the
seed used. Optional libraries that are not installed are reported as ``None`` rather than
raising, so the record can be produced in any environment.
"""
from __future__ import annotations

import datetime as _dt
import importlib
import platform
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

__all__ = ["environment", "git_info", "repo_root"]

_LIBS = ("pandas", "numpy", "pyarrow", "sqlparse", "yaml", "requests", "openpyxl")


def repo_root(start: str | Path | None = None) -> Path:
    """Return the repository root (the first ancestor containing ``.git`` or ``pyproject.toml``)."""
    p = Path(start or __file__).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists() or (cand / "pyproject.toml").exists():
            return cand
    return Path.cwd()


def _version(mod_name: str) -> str | None:
    try:
        mod = importlib.import_module(mod_name)
    except Exception:  # pragma: no cover - optional dependency missing
        return None
    return str(getattr(mod, "__version__", "unknown"))


CODE_PATHS = ("src", "configs", "tests", "requirements.txt", "requirements-phase1.txt", "pyproject.toml")


def git_info(root: str | Path | None = None) -> dict[str, Any]:
    """Return ``{"commit", "branch", "dirty", "code_dirty"}`` for the repository (``None`` values if git
    fails). ``dirty`` covers every tracked file; ``code_dirty`` only the code and configuration
    (:data:`CODE_PATHS`), so regenerated data outputs do not mask which code produced them."""
    cwd = str(root or repo_root())

    def _run(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10)
        except Exception:
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    commit = _run("rev-parse", "HEAD")
    branch = _run("rev-parse", "--abbrev-ref", "HEAD")
    status = _run("status", "--porcelain", "--untracked-files=no")
    code_status = _run("status", "--porcelain", "--untracked-files=no", "--", *CODE_PATHS)
    return {"commit": commit, "branch": branch, "dirty": None if status is None else bool(status),
            "code_dirty": None if code_status is None else bool(code_status)}


def environment(seed: int | None = None, root: str | Path | None = None) -> dict[str, Any]:
    """Return the environment record defined in DESIGN.md §2."""
    libs = {name: _version(name) for name in _LIBS}
    return {
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "sqlite": sqlite3.sqlite_version,
        "libraries": libs,
        "git": git_info(root),
        "generated_utc": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "seed": seed,
    }


if __name__ == "__main__":  # pragma: no cover
    import json

    print(json.dumps(environment(), indent=2, sort_keys=True))
