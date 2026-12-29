"""Messages and generateContent adapters using the providers' REST APIs."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from .ai import Draft, Model, Research, Usage
from .catalog import candidate
from .config import Problem

T = TypeVar("T", bound=BaseModel)


def parse(text: str, schema: type[T]) -> T:
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    try:
        return schema.model_validate_json(text)
    except ValueError:
        raise Problem(
            "Invalid or incomplete AI response. Retry or use zymail model select."
        ) from None


class RestAdapter(ABC):
    api: httpx.Client

    def close(self) -> None:
        self.api.close()

    @abstractmethod
    def complete(
        self, usage: Usage, system: str, message: str, domain: str | None
    ) -> tuple[str, set[str]]: ...

    def request(
        self,
        usage: Usage,
        instructions: str,
        data: dict[str, Any],
        schema: type[T],
        domain: str | None = None,
    ) -> tuple[T, set[str]]:
        system = (
            instructions
            + "\nReturn only a single JSON object matching this schema, without commentary, markdown or inline citations.\n"
            + json.dumps(schema.model_json_schema())
        )
        text, urls = self.complete(
            usage, system, json.dumps(data, ensure_ascii=False), domain
        )
        return parse(text, schema), urls

    def research(
        self, usage: Usage, instructions: str, site: str, domain: str
    ) -> tuple[Research, set[str]]:
        return self.request(usage, instructions, {"website": site}, Research, domain)

    def draft(self, usage: Usage, instructions: str, data: dict[str, Any]) -> Draft:
        return self.request(usage, instructions, data, Draft)[0]


class AnthropicAdapter(RestAdapter):
    label = "Anthropic"

    def __init__(self, key: str):
        self.api = httpx.Client(
            base_url="https://api.anthropic.com/v1/",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            timeout=90,
        )

    def models(self) -> list[Model]:
        items = []
        params = {"limit": "100"}
        seen = set()
        while True:
            page = self.api.get("models", params=params).raise_for_status().json()
            items.extend(m for row in page["data"] if (m := candidate(row)))
            if not page.get("has_more"):
                return items
            cursor = page["last_id"]
            if not cursor or cursor in seen:
                raise Problem(
                    "Anthropic returned an incomplete model list. Retry later."
                )
            seen.add(cursor)
            params["after_id"] = cursor

    def complete(
        self, usage: Usage, system: str, message: str, domain: str | None
    ) -> tuple[str, set[str]]:
        body: dict[str, Any] = {
            "model": usage.model,
            "system": system,
            "messages": [{"role": "user", "content": message}],
            "max_tokens": 8192,
        }
        if domain:
            body["tools"] = [
                {
                    "name": "web_search",
                    "type": "web_search_20250305",
                    "allowed_domains": [domain],
                    "max_uses": 4,
                }
            ]
        result = self.api.post("messages", json=body).raise_for_status().json()
        counts = result.get("usage") or {}
        usage.known &= bool(counts)
        cached = counts.get("cache_read_input_tokens", 0)
        usage.inputs += (
            counts.get("input_tokens", 0)
            + cached
            + counts.get("cache_creation_input_tokens", 0)
        )
        usage.cached += cached
        usage.outputs += counts.get("output_tokens", 0)
        usage.searches += (counts.get("server_tool_use") or {}).get(
            "web_search_requests", 0
        )
        if result.get("stop_reason") != "end_turn":
            raise Problem(
                "Anthropic did not complete the response. Retry or choose another model."
            )
        urls = set()
        parts = []
        for block in result["content"]:
            if block["type"] == "web_search_tool_result":
                if not isinstance(block["content"], list):
                    raise Problem(
                        "Anthropic search failed. Check web search permissions and quota."
                    )
                urls.update(
                    r["url"]
                    for r in block["content"]
                    if r["type"] == "web_search_result"
                )
                parts.clear()
            elif block["type"] == "text":
                parts.append(block["text"])
        return "".join(parts), urls


class GoogleAdapter(RestAdapter):
    label = "Google"

    def __init__(self, key: str):
        self.api = httpx.Client(
            base_url="https://generativelanguage.googleapis.com/v1beta/",
            headers={"x-goog-api-key": key},
            timeout=90,
        )

    def models(self) -> list[Model]:
        items = []
        params = {"pageSize": "100"}
        seen = set()
        while True:
            page = self.api.get("models", params=params).raise_for_status().json()
            for row in page.get("models", []):
                if "generateContent" in row.get("supportedGenerationMethods", []) and (
                    m := candidate(row, "url_context")
                ):
                    items.append(m)
            token = page.get("nextPageToken")
            if not token:
                return items
            if token in seen:
                raise Problem("Google returned an incomplete model list. Retry later.")
            seen.add(token)
            params["pageToken"] = token

    def complete(
        self, usage: Usage, system: str, message: str, domain: str | None
    ) -> tuple[str, set[str]]:
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": message}]}],
        }
        if domain:
            body["tools"] = [{"urlContext": {}}]
        else:
            body["generationConfig"] = {"responseMimeType": "application/json"}
        result = (
            self.api.post(
                "models/" + quote(usage.model, safe="") + ":generateContent", json=body
            )
            .raise_for_status()
            .json()
        )
        counts = result.get("usageMetadata") or {}
        usage.known &= bool(counts)
        usage.inputs += counts.get("promptTokenCount", 0)
        usage.cached += counts.get("cachedContentTokenCount", 0)
        usage.outputs += counts.get("candidatesTokenCount", 0) + counts.get(
            "thoughtsTokenCount", 0
        )
        choices = result.get("candidates")
        if not choices or choices[0].get("finishReason") != "STOP":
            raise Problem(
                "Google blocked or truncated the response. Check inputs or choose another model."
            )
        choice = choices[0]
        metadata = choice.get("urlContextMetadata", {}).get("urlMetadata", [])
        usage.searches += len(metadata)
        urls = {
            r["retrievedUrl"]
            for r in metadata
            if r.get("urlRetrievalStatus") == "URL_RETRIEVAL_STATUS_SUCCESS"
        }
        return "".join(
            p.get("text", "")
            for p in choice["content"]["parts"]
            if not p.get("thought")
        ), urls
