from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .ai import Model, Provider
from .config import Problem, write

# Some catalogs publish no modalities. Exclude task descriptors without
# maintaining a list of product families or requiring a known ID prefix.
NON_TEXT = re.compile(
    r"(?:^|[-_.:/ ])(?:embeddings?|moderation|rerank|tts|stt|transcri(?:be|ption)|realtime|audio|speech|image|video|music|live)(?:$|[-_.:/ ])",
    re.I,
)


def candidate(raw: dict[str, Any], tool: str = "web_search") -> Model | None:
    ident = raw.get("id") or raw["name"].removeprefix("models/")
    name = raw.get("displayName") or raw.get("display_name") or ident
    if (
        raw.get("deprecated")
        or raw.get("deprecated_at")
        or raw.get("shutdown_date")
        or raw.get("lifecycle", raw.get("status", "")).lower()
        in {"deprecated", "retired", "disabled", "unavailable"}
        or "deprecated" in name.lower()
    ):
        return None
    modes = raw.get("outputModalities") or raw.get("output_modalities")
    if modes:
        if "text" not in {m.lower() for m in modes}:
            return None
    elif NON_TEXT.search(ident) or NON_TEXT.search(name):
        return None
    caps = raw.get("capabilities") or {}
    server = caps.get("server_tools") or {}
    web = server.get(tool, caps.get(tool))
    if isinstance(web, dict):
        web = web.get("supported")
    if server.get("supported") is False:
        web = False
    return Model(id=ident, name=name, web=web)


class Cache(BaseModel):
    account: str
    fetched: float
    models: list[Model]


def catalog(
    root: Path, provider: str, key: str, api: Provider, *, refresh: bool = False
) -> list[Model]:
    path = root / f"models-{provider}.json"
    account = hashlib.sha256(key.encode()).hexdigest()
    if not refresh:
        try:
            cache = Cache.model_validate_json(path.read_bytes())
            if (
                cache.account == account
                and 0 <= time.time() - cache.fetched < 86400
                and cache.models
            ):
                return cache.models
        except (OSError, ValueError):
            pass
    items = sorted(
        {m.id: m for m in api.models()}.values(),
        key=lambda m: (m.name.casefold(), m.id),
    )
    write(
        path,
        Cache(account=account, fetched=time.time(), models=items).model_dump_json(),
    )
    return items


def validate(items: list[Model], selected: str) -> None:
    for item in items:
        if item.id == selected:
            if item.web is False:
                raise Problem("This model lacks web research. Run zymail model select.")
            return
    raise Problem(
        "Model unavailable, deprecated or unsuitable. Run zymail models refresh and zymail model select."
    )
