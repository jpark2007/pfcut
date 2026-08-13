"""python -m pfcut.web — start the local UI."""
from __future__ import annotations

import argparse
import threading
import webbrowser

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(description="pfcut local web UI")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="don't open a browser")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"\n  pfcut UI → {url}\n")
    if not args.no_open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    # Long pipeline runs hold a worker; keep the timeout generous.
    uvicorn.run("pfcut.web.app:app", host=args.host, port=args.port,
                log_level="warning", timeout_keep_alive=120)


if __name__ == "__main__":
    main()
