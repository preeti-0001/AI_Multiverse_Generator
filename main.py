"""Convenience entry point: `python main.py ...` is the same as `mvgen ...`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from mvgen.cli import app  # noqa: E402

if __name__ == "__main__":
    app()
