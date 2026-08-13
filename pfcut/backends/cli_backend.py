"""Run the pipeline through the `claude` CLI instead of the Anthropic API.

No API key, no separate billing — this rides whatever Claude Code is already
logged into. The tradeoff versus the API backend is that the CLI has no
`output_config.format`, so schema conformance is prompted for and then validated
and repaired here rather than guaranteed by the server.

Everything else is equivalent: same models, same prompts, and the CLI's own
WebSearch/WebFetch tools stand in for the server-side search tools.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Any, Iterable, Type, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

# The CLI takes short aliases; map our canonical IDs onto them.
_ALIAS = {
    "claude-opus-5": "opus",
    "claude-opus-4-8": "claude-opus-4-8",
    "claude-sonnet-5": "sonnet",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-haiku-4-5": "haiku",
}

_NO_TOOLS = [
    "Bash", "Read", "Write", "Edit", "Glob", "Grep", "Task", "TodoWrite",
    "NotebookEdit", "WebSearch", "WebFetch",
]

_JSON_SYSTEM = (
    "You are a JSON generation service. You reply with a single raw JSON object "
    "and nothing else — no prose before or after, no markdown code fences, no "
    "explanation. The object must validate against the schema you are given."
)


class CLIError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("claude") is not None


def _run(
    prompt: str,
    *,
    model: str,
    system: str,
    tools: Iterable[str] | None = None,
    timeout: int = 900,
) -> tuple[str, float]:
    """Invoke `claude -p` once. Returns (result_text, cost_usd)."""
    cmd = [
        "claude", "-p", prompt,
        "--model", _ALIAS.get(model, model),
        "--output-format", "json",
        "--system-prompt", system,
    ]
    if tools:
        cmd += ["--allowedTools", " ".join(tools)]
        blocked = [t for t in _NO_TOOLS if t not in set(tools)]
        if blocked:
            cmd += ["--disallowedTools", " ".join(blocked)]
    else:
        cmd += ["--disallowedTools", " ".join(_NO_TOOLS)]

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,   # else the CLI waits 3s for piped input
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "CLAUDE_CODE_DISABLE_TELEMETRY": "1"},
        )
    except subprocess.TimeoutExpired as e:
        raise CLIError(f"claude CLI timed out after {timeout}s") from e

    if proc.returncode != 0:
        raise CLIError(f"claude CLI exited {proc.returncode}: {proc.stderr[:400]}")

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise CLIError(f"claude CLI returned non-JSON envelope: {proc.stdout[:300]}") from e

    if payload.get("is_error"):
        raise CLIError(f"claude CLI error: {str(payload.get('result'))[:300]}")
    return payload.get("result", ""), float(payload.get("total_cost_usd") or 0.0)


def structured(
    *,
    model: str,
    schema: Type[T],
    system: str,
    user: str,
    max_tokens: int = 0,          # accepted for signature parity; unused here
    effort: str = "high",         # ditto — the CLI has no effort knob
    thinking: bool = True,
    attempts: int = 3,
) -> T:
    """Ask for JSON matching `schema`, validating and repairing until it fits."""
    schema_json = json.dumps(schema.model_json_schema(), indent=2)
    base = (
        f"{user}\n\n"
        f"Respond with a single JSON object matching this schema:\n```json\n{schema_json}\n```"
    )
    prompt = base
    last_err = ""
    for attempt in range(attempts):
        text, _cost = _run(prompt, model=model, system=f"{system}\n\n{_JSON_SYSTEM}")
        raw = _extract_json(text)
        if raw is not None:
            try:
                return schema.model_validate(raw)
            except ValidationError as e:
                last_err = _brief(e)
        else:
            last_err = f"no JSON object found in the reply (got: {text[:200]!r})"
        prompt = (
            f"{base}\n\nYour previous reply could not be used: {last_err}\n"
            "Return the corrected JSON object only."
        )
    raise CLIError(f"could not get schema-valid JSON after {attempts} attempts: {last_err}")


def with_web(
    *,
    model: str,
    schema: Type[T],
    system: str,
    user: str,
    max_searches: int = 6,
    allowed_domains: Iterable[str] | None = None,
    effort: str = "medium",
    max_tokens: int = 0,
) -> T:
    """Search the live web with the CLI's own tools, then return structured JSON."""
    domains = ""
    if allowed_domains:
        sample = sorted(allowed_domains)
        domains = (
            "\n\nRestrict yourself to reputable sources. Strongly prefer these domains:\n"
            + ", ".join(sample[:120])
            + "\nNever cite Wikipedia, Medium, Reddit, Quora, Investopedia, or social media."
        )
    schema_json = json.dumps(schema.model_json_schema(), indent=2)
    prompt = (
        f"{user}{domains}\n\n"
        f"Use WebSearch and WebFetch to research this — at most {max_searches} searches. "
        "Then reply with a single JSON object matching this schema, describing only what "
        "you actually retrieved. Never invent a URL, author, date, or quotation.\n"
        f"```json\n{schema_json}\n```"
    )
    text, _cost = _run(
        prompt,
        model=model,
        system=f"{system}\n\n{_JSON_SYSTEM}",
        tools=["WebSearch", "WebFetch"],
    )
    raw = _extract_json(text)
    if raw is not None:
        try:
            return schema.model_validate(raw)
        except ValidationError:
            pass
    # Reformat what came back rather than paying for the search again.
    return structured(
        model=model,
        schema=schema,
        system=system,
        user=(
            "Reformat the following research findings into the required JSON. "
            "Do not add, invent, or drop anything.\n\n"
            f"FINDINGS:\n{text[:60000]}"
        ),
        attempts=2,
    )


# --- JSON recovery -----------------------------------------------------------
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _extract_json(text: str) -> Any | None:
    """Pull a JSON object out of a reply that may be fenced or have stray prose."""
    if not text:
        return None
    for candidate in _candidates(text):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


def _candidates(text: str):
    text = text.strip()
    yield text
    for m in _FENCE.finditer(text):
        yield m.group(1).strip()
    # Outermost brace-balanced object, ignoring braces inside strings.
    start = text.find("{")
    if start < 0:
        return
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                yield text[start : i + 1]
                return


def _brief(e: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:4]
    )
