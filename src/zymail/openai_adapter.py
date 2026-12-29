from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from .ai import Draft, Model, Research, Usage
from .catalog import candidate
from .config import Problem


def client(key: str) -> Any:
    from openai import OpenAI

    return OpenAI(
        api_key=key, base_url="https://api.openai.com/v1", timeout=90.0, max_retries=3
    )


def request(
    api: Any,
    usage: Usage,
    schema: type[BaseModel],
    instructions: str,
    data: dict[str, Any],
    **options: Any,
) -> Any:
    result = api.responses.parse(
        model=usage.model,
        store=False,
        text_format=schema,
        instructions=instructions,
        input=json.dumps(data, ensure_ascii=False),
        **options,
    )
    add(usage, result)
    if result.status != "completed" or result.output_parsed is None:
        raise Problem("OpenAI returned an incomplete or refused result.")
    return result


def add(total: Usage, response: Any) -> None:
    usage = response.usage
    if usage:
        total.inputs += usage.input_tokens
        total.outputs += usage.output_tokens
        total.cached += (
            getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0)
            or 0
        )
    else:
        total.known = False
    total.searches += sum(item.type == "web_search_call" for item in response.output)


class OpenAIAdapter:
    label = "OpenAI"

    def __init__(self, key: str):
        self.api = client(key)

    def close(self) -> None:
        self.api.close()

    def models(self) -> list[Model]:
        return [
            m for item in self.api.models.list() if (m := candidate(item.model_dump()))
        ]

    def research(
        self, usage: Usage, instructions: str, site: str, domain: str
    ) -> tuple[Research, set[str]]:
        result = request(
            self.api,
            usage,
            Research,
            instructions,
            {"website": site},
            tools=[{"type": "web_search", "filters": {"allowed_domains": [domain]}}],
            tool_choice="required",
            include=["web_search_call.action.sources"],
        )
        urls = set()
        searched = False
        for item in result.output:
            if item.type == "web_search_call" and item.status == "completed":
                searched = True
                urls.update(
                    getattr(s, "url", "")
                    for s in getattr(item.action, "sources", []) or []
                )
            if item.type == "message":
                for part in item.content:
                    urls.update(
                        a.url
                        for a in getattr(part, "annotations", [])
                        if a.type == "url_citation"
                    )
        return result.output_parsed, urls if searched else set()

    def draft(self, usage: Usage, instructions: str, data: dict[str, Any]) -> Draft:
        return request(self.api, usage, Draft, instructions, data).output_parsed
