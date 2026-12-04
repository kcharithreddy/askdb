"""Index target databases (wrapper around `python -m app.cli index`).

Usage, from the repo root:  python indexer/index.py [--db ID] [--force]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["index", *sys.argv[1:]]))
