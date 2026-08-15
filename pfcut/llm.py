"""Model access, over whichever backend is available.

Two backends, one surface. `structured()` and `with_web()` behave the same either
way; see `backends/__init__.py` for how one is chosen.

    api  — the Anthropic SDK. Server-enforced JSON schemas and server-side web
           search. Needs ANTHROPIC_API_KEY or an `ant auth login` profile.
    cli  — the `claude` binary in headless mode. No API key: it runs on whatever
           Claude Code is already logged into. JSON conformance is validated and
           repaired client-side instead of enforced by the server.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Type, TypeVar

from pydantic import BaseModel

from . import backends

T = TypeVar("T", bound=BaseModel)

_client = None


def client():
    """The Anthropic SDK client (api backend only)."""
    global _client
    if _client is None:
        import anthropic

        # Resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or an `ant auth login` profile.
        _client = anthropic.Anthropic()
    return _client


# Adaptive thinking and `output_config.effort` are not universal. Haiku 4.5 and
# the older 4.0/4.1 models reject both with a 400, and the CLI backend ignores
# them entirely — so the mismatch only ever surfaces on the API path.
_NO_ADAPTIVE_OR_EFFORT = ("haiku", "opus-4-0", "opus-4-1", "sonnet-4-0", "sonnet-4-5")


def _supports_adaptive(model: str) -> bool:
    return not any(m in model for m in _NO_ADAPTIVE_OR_EFFORT)


def _schema_of(model: Type[BaseModel]) -> dict[str, Any]:
    """Pydantic -> a JSON Schema the structured-output validator accepts."""
    schema = model.model_json_schema()
    _strictify(schema, schema.get("$defs", {}))
    return schema


def _strictify(node: Any, defs: dict[str, Any]) -> None:
    """Structured outputs require additionalProperties:false and explicit required."""
    if isinstance(node, dict):
        if node.get("type") == "object":
            node["additionalProperties"] = False
            props = node.get("properties", {})
            if props:
                node["required"] = list(props.keys())
        # Constraints the validator rejects.
        for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                  "minLength", "maxLength", "minItems", "maxItems", "multipleOf", "format"):
            node.pop(k, None)
        for v in node.values():
            _strictify(v, defs)
    elif isinstance(node, list):
        for v in node:
            _strictify(v, defs)


def structured(
    *,
    model: str,
    schema: Type[T],
    system: str,
    user: str | list[dict[str, Any]],
    effort: str = "high",
    max_tokens: int = 16000,
    thinking: bool = True,
) -> T:
    """One call in, one validated pydantic object out."""
    if backends.choose() == "cli":
        # The CLI takes a single prompt string, so flatten any message list.
        prompt = user if isinstance(user, str) else _flatten(user)
        return backends.cli_backend.structured(
            model=model, schema=schema, system=system, user=prompt,
            effort=effort, max_tokens=max_tokens, thinking=thinking,
        )

    messages = [{"role": "user", "content": user}] if isinstance(user, str) else user
    output_config: dict[str, Any] = {
        "format": {"type": "json_schema", "schema": _schema_of(schema)}
    }
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "output_config": output_config,
    }
    if _supports_adaptive(model):
        output_config["effort"] = effort
        if thinking:
            kwargs["thinking"] = {"type": "adaptive"}

    resp = _with_retry(lambda: _send(**kwargs))
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Model declined: {getattr(resp.stop_details, 'category', None)}")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    if not text:
        raise RuntimeError(f"Empty structured response (stop_reason={resp.stop_reason})")
    return schema.model_validate(json.loads(text))


def with_web(
    *,
    model: str,
    schema: Type[T],
    system: str,
    user: str,
    effort: str = "medium",
    max_tokens: int = 32000,
    max_searches: int = 6,
    allowed_domains: Iterable[str] | None = None,
) -> T:
    """Same as `structured`, but the model may search and fetch the live web first.

    Structured outputs and server tools can't be combined in one request, so this
    runs a search turn and then a formatting turn over the same conversation.
    """
    if backends.choose() == "cli":
        return backends.cli_backend.with_web(
            model=model, schema=schema, system=system, user=user, effort=effort,
            max_tokens=max_tokens, max_searches=max_searches,
            allowed_domains=allowed_domains,
        )

    search_tool: dict[str, Any] = {
        "type": "web_search_20260209",
        "name": "web_search",
        "max_uses": max_searches,
    }
    if allowed_domains:
        search_tool["allowed_domains"] = list(allowed_domains)
    tools = [search_tool, {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": max_searches}]
    extra: dict[str, Any] = (
        {"thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
        if _supports_adaptive(model) else {}
    )

    messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
    for _ in range(6):  # bounded pause_turn resumption
        resp = _with_retry(
            lambda: _send(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                tools=tools,
                **extra,
            )
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("Model declined the search request.")
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "pause_turn":
            break

    messages.append(
        {
            "role": "user",
            "content": "Now return your findings in the required JSON format. "
            "Use only what you actually retrieved above — do not invent URLs, "
            "authors, dates, or quotations.",
        }
    )
    return structured(
        model=model,
        schema=schema,
        system=system,
        user=messages,
        effort="low",
        max_tokens=max_tokens,
        thinking=False,
    )


def _send(**kwargs: Any):
    """Issue one request, streaming so long generations don't hit the HTTP timeout.

    The SDK refuses a non-streaming call whose `max_tokens` could take over ten
    minutes — which the cutter's 32k budget does. Streaming and collecting with
    `get_final_message()` gives the same object back with timeout protection, so
    we simply always stream.
    """
    with client().messages.stream(**kwargs) as stream:
        return stream.get_final_message()


def _flatten(messages: list[dict[str, Any]]) -> str:
    """Collapse a message list into one prompt for the single-shot CLI backend."""
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            text = content
        else:
            parts = []
            for block in content or []:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block["text"])
                elif getattr(block, "type", None) == "text":
                    parts.append(block.text)
            text = "\n".join(parts)
        if text.strip():
            out.append(f"[{m.get('role', 'user')}]\n{text}")
    return "\n\n".join(out)


def _with_retry(fn, attempts: int = 4):
    import random
    import time

    import anthropic

    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except (anthropic.RateLimitError, anthropic.InternalServerError, anthropic.APIConnectionError) as e:
            last = e
            time.sleep(min(30, 2**i + random.random()))
    raise last  # type: ignore[misc]
