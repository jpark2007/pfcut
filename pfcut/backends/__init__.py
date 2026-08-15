"""Backend selection: Anthropic API, or the `claude` CLI (no API key needed).

Resolution order, unless `PFCUT_BACKEND` forces one:

    1. `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` set  → api
    2. `claude` on PATH                                  → cli
    3. neither                                           → a clear error

The two backends expose the same `structured()` / `with_web()` surface, so no
agent code knows or cares which one is in use.
"""
from __future__ import annotations

import os
import shutil

from dotenv import load_dotenv

from . import cli_backend

# Load .env here rather than relying on config.py having been imported first.
# Backend selection is often the very first thing that runs, and a key sitting
# unread in .env would silently route everything to the CLI while reporting
# "no API key" — wrong backend, no error.
load_dotenv()


def _forced() -> str:
    return (os.getenv("PFCUT_BACKEND") or "").strip().lower()


def has_api_key() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


def has_cli() -> bool:
    return shutil.which("claude") is not None


def choose() -> str:
    forced = _forced()
    if forced in ("api", "cli"):
        return forced
    if forced:
        raise RuntimeError(f"PFCUT_BACKEND must be 'api' or 'cli', got {forced!r}")
    if has_api_key():
        return "api"
    if has_cli():
        return "cli"
    raise RuntimeError(
        "No way to reach a model. Either:\n"
        "  • set ANTHROPIC_API_KEY (or run `ant auth login`) to use the API, or\n"
        "  • install the Claude Code CLI so pfcut can run through your existing\n"
        "    subscription — https://claude.com/claude-code\n"
        "Force one explicitly with PFCUT_BACKEND=api|cli."
    )


def describe() -> str:
    b = choose()
    return {
        "api": "Anthropic API (ANTHROPIC_API_KEY / ant profile)",
        "cli": "claude CLI — your Claude Code subscription, no API key",
    }[b]


__all__ = ["choose", "describe", "has_api_key", "has_cli", "cli_backend"]
