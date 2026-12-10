"""Queue the sample documents in a folder (default /docs) for indexing.

    python -m app.rag.seed_docs /docs

Only top-level PDF/TXT/MD files are taken (docs/source/ holds the PDF sources).
Files already uploaded (same content) are skipped, so this is safe to re-run.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from .. import db
from .documents import register_upload
from ..migrations import ensure_schema
from .parsing import ALLOWED_EXTENSIONS


def seed(folder: Path) -> list[dict]:
    """Register each top-level PDF/TXT/MD file in `folder` as an upload (source='sample').
    Files already uploaded (same content hash) are skipped.
    """
    results = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        out = register_upload(path.name, path.read_bytes(), source="sample")
        state = "already uploaded" if out["duplicate"] else ("queued" if out["queued"]
                                                             else "saved (worker will pick it up)")
        logging.info("%-34s %s", path.name, state)
        results.append(out)
    return results


def main() -> None:
    """Command line: python -m app.rag.seed_docs [folder]."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "/docs")
    db.open_pools()
    try:
        ensure_schema()
        seed(folder)
    finally:
        db.close_pools()


if __name__ == "__main__":
    main()
