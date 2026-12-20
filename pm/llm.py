"""Thin wrapper around the Anthropic SDK: structured JSON calls and web-researched notes."""
from __future__ import annotations

import json
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel

from . import spend
from .config import get_config

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _client() -> anthropic.Anthropic:
    # Reads ANTHROPIC_API_KEY (CI) or an `ant auth login` profile (local machine).
    return anthropic.Anthropic()


def _strictify(schema: dict[str, Any]) -> dict[str, Any]:
    """Structured outputs need additionalProperties: false and every property required."""
    if isinstance(schema, dict):
        if schema.get("type") == "object" and "properties" in schema:
            schema["additionalProperties"] = False
            schema["required"] = list(schema["properties"].keys())
        for v in list(schema.values()):
            if isinstance(v, dict):
                _strictify(v)
            elif isinstance(v, list):
                for item in v:
                    _strictify(item)
    return schema


def _schema_for(model_cls: type[BaseModel]) -> dict[str, Any]:
    schema = model_cls.model_json_schema()
    # Inline $defs so the schema is self-contained.
    defs = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(dict(defs[node["$ref"].split("/")[-1]]))
            node.pop("default", None)
            node.pop("title", None)
            node.pop("minimum", None)
            node.pop("maximum", None)
            return {k: resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return _strictify(resolve(schema))


def _final_text(response) -> str:
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined: {getattr(response, 'stop_details', None)}")
    return "".join(b.text for b in response.content if getattr(b, "type", "") == "text")


def structured(step: str, system: str, user: str, output: type[T], max_tokens: int = 16000) -> T:
    """One call that returns a validated pydantic object."""
    cfg = get_config()
    model = cfg.model(step)
    spend.check("anthropic", 0.5)
    with _client().beta.messages.stream(
        model=model,
        max_tokens=max_tokens,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={
            "effort": cfg.effort(step),
            "format": {"type": "json_schema", "schema": _schema_for(output)},
        },
    ) as stream:
        response = stream.get_final_message()
    spend.record("anthropic", spend.anthropic_cost(model, response.usage))
    return output.model_validate(json.loads(_final_text(response)))


def research(topic: str, context: str, max_searches: int = 5) -> str:
    """Fact-finding pass with Claude's web search tool. Returns notes with source URLs."""
    cfg = get_config()
    model = cfg.model("research")
    spend.check("anthropic", 0.5 + max_searches * spend.WEB_SEARCH_USD)
    system = (
        "You are a meticulous financial research assistant. Find the latest verifiable facts and numbers "
        "about the topic. Prefer primary sources (company filings, SEC, Fed, BLS, FRED, earnings releases) "
        "and reputable outlets. Output concise bullet notes. Every number must have its source URL and date "
        "next to it. Flag anything you could not verify as UNVERIFIED. Do not give investment advice."
    )
    with _client().beta.messages.stream(
        model=model,
        max_tokens=16000,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=system,
        tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches}],
        messages=[{"role": "user", "content": f"Topic: {topic}\n\nWhat we already know:\n{context}"}],
        output_config={"effort": cfg.effort("research")},
    ) as stream:
        response = stream.get_final_message()
    spend.record("anthropic", spend.anthropic_cost(model, response.usage))
    return _final_text(response).strip()
