"""`pstudio web` starts the app; `pstudio check` tests the text AI."""
from __future__ import annotations

import argparse
import logging
import sys

from .config import load_settings
from .llm import LLMError, make_llm


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pstudio", description="Prompt Studio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    web = sub.add_parser("web", help="start the web app")
    web.add_argument("--host")
    web.add_argument("--port", type=int)
    sub.add_parser("check", help="check that the text AI answers")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = load_settings()

    if args.cmd == "check":
        try:
            print(make_llm(s).check())
            return 0
        except LLMError as exc:
            print(f"Problem: {exc}", file=sys.stderr)
            return 1

    import uvicorn

    from .web.server import create_app

    host, port = args.host or s.app.host, args.port or s.app.port
    print(f"Prompt Studio on http://{host}:{port}  (text AI: {s.provider})")
    uvicorn.run(create_app(s), host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
