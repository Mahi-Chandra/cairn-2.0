"""Wrapper entrypoint allowing `python scripts/import_claude_export.py` from repo root."""

import sys
from pathlib import Path

_SERVER_DIR = Path(__file__).resolve().parent.parent / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from scripts.import_claude_export import main

if __name__ == "__main__":
    raise SystemExit(main())
