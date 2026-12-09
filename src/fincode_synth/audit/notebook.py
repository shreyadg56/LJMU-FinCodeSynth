"""Execute a research notebook in place with ``nbclient`` (outputs are saved).

The kernel is ``python3``, which ``jupyter_client`` resolves to the running interpreter, and the
working directory is the repository root so notebooks can use repository-relative paths::

    PYTHONPATH=src python -m fincode_synth.audit.notebook notebooks/01_existing_dataset_audit.ipynb
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

__all__ = ["execute_notebook"]


def execute_notebook(path: str | Path, root: str | Path = ".", timeout: int = 900) -> int:
    """Execute every cell of ``path`` (cwd = ``root``) and write it back with outputs.

    Per-cell timing metadata is not recorded, so re-executions only differ where the cell
    output itself differs. Returns the number of code cells executed."""
    import nbformat
    from nbclient import NotebookClient

    nb_path = Path(path)
    nb = nbformat.read(nb_path, as_version=4)
    client = NotebookClient(nb, timeout=timeout, kernel_name="python3", record_timing=False,
                            resources={"metadata": {"path": str(Path(root).resolve())}})
    client.execute()
    nbformat.write(nb, nb_path)
    return sum(1 for c in nb.cells if c.cell_type == "code")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute a notebook in place with nbclient (kernel python3).")
    parser.add_argument("notebook", type=Path)
    parser.add_argument("--root", type=Path, default=Path("."), help="working directory for the kernel")
    parser.add_argument("--timeout", type=int, default=900, help="per-cell timeout in seconds")
    args = parser.parse_args(argv)
    n = execute_notebook(args.notebook, args.root, args.timeout)
    print(f"executed {n} code cells: {args.notebook}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
