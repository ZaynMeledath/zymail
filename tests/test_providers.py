import json
from unittest.mock import Mock

import httpx
import pytest

from zymail import ai, native
from zymail.catalog import candidate, catalog, validate
from zymail.config import Problem
from zymail.providers import api_errors

SITE = "https://company.com"
RESEARCH = dict(
    sufficient=True, company="Example", facts=["Builds tools"], sources=[SITE]
)
DRAFT = dict(company="Example", subject="Work", body="Hello", sources=[SITE])


def transport(monkeypatch, handler):
    client = httpx.Client
    monkeypatch.setattr(
        native.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.parametrize("provider", ["google", "anthropic"])
@pytest.mark.parametrize("verified", [True, False])
def test_native_api(monkeypatch, provider, verified):
    requests = []
    google = provider == "google"
    ident = "new-release"

    def handle(req):
        requests.append(req)
        assert req.headers["x-goog-api-key" if google else "x-api-key"] == "PRIVATE"
        assert "PRIVATE" not in str(req.url)
        if req.method == "GET":
            assert req.url.path.endswith("/models")
            if google:
                if "pageToken" not in req.url.params:
                    return httpx.Response(
                        200,
                        json={
                            "models": [
                                {
                                    "name": "models/other",
                                    "supportedGenerationMethods": ["embedContent"],
                                }
                            ],
                            "nextPageToken": "next",
                        },
                    )
                assert req.url.params["pageToken"] == "next"
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "name": "models/" + ident,
                                "displayName": "New release",
                                "supportedGenerationMethods": ["generateContent"],
                            }
                        ]
                    },
                )
            if "after_id" not in req.url.params:
                return httpx.Response(
                    200,
                    json={
                        "data": [{"id": "old", "lifecycle": "retired"}],
                        "has_more": True,
                        "last_id": "next",
                    },
                )
            assert req.url.params["after_id"] == "next"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": ident,
                            "display_name": "New release",
                            "capabilities": {
                                "server_tools": {"web_search": {"supported": True}}
                            },
                        }
                    ]
                },
            )
        body = json.loads(req.content)
        research = "tools" in body
        assert ("private template" in req.content.decode()) != research
        text = json.dumps(RESEARCH if research else DRAFT)
        if google:
            assert req.url.path.endswith("/" + ident + ":generateContent")
            choice = {"finishReason": "STOP", "content": {"parts": [{"text": text}]}}
            if research:
                assert body["tools"] == [{"urlContext": {}}]
                choice["urlContextMetadata"] = {
                    "urlMetadata": [
                        {
                            "retrievedUrl": SITE,
                            "urlRetrievalStatus": "URL_RETRIEVAL_STATUS_SUCCESS"
                            if verified
                            else "URL_RETRIEVAL_STATUS_ERROR",
                        }
                    ]
                }
            return httpx.Response(
                200,
                json={
                    "candidates": [choice],
                    "usageMetadata": {"promptTokenCount": 10},
                },
            )
        assert body["model"] == ident and req.url.path == "/v1/messages"
        blocks = []
        if research:
            assert body["tools"][0]["allowed_domains"] == ["company.com"]
            blocks.append(
                {
                    "type": "web_search_tool_result",
                    "content": [
                        {
                            "type": "web_search_result",
                            "url": SITE if verified else SITE + "/invented",
                        }
                    ],
                }
            )
        blocks.append({"type": "text", "text": text})
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "content": blocks,
                "usage": {
                    "input_tokens": 10,
                    "server_tool_use": {"web_search_requests": int(research)},
                },
            },
        )

    transport(monkeypatch, handle)
    api = (native.GoogleAdapter if google else native.AnthropicAdapter)("PRIVATE")
    try:
        assert api.models() == [
            ai.Model(id=ident, name="New release", web=None if google else True)
        ]
        usage = ai.Usage(ident)
        args = (api, usage, SITE, "private template", "", "", "", lambda _: None)
        if verified:
            assert ai.generate(*args).model_dump() == DRAFT
            assert usage.inputs == 20 and usage.searches == 1
            assert len(requests) == 4
        else:
            with pytest.raises(Problem, match="verified"):
                ai.generate(*args)
            assert len(requests) == 3
    finally:
        api.close()


def test_cache(tmp_path):
    api = Mock()
    api.models.return_value = [ai.Model(id="dynamic", name="Example")]
    for key in ("one", "one", "two"):
        assert catalog(tmp_path, "google", key, api) == api.models.return_value
    assert api.models.call_count == 2
    path = tmp_path / "models-google.json"
    data = json.loads(path.read_text())
    data["fetched"] = 0
    path.write_text(json.dumps(data))
    catalog(tmp_path, "google", "two", api)
    path.write_text("invalid")
    catalog(tmp_path, "google", "two", api)
    assert api.models.call_count == 4
    api.models.side_effect = Problem("offline")
    with pytest.raises(Problem):
        catalog(tmp_path, "google", "two", api, refresh=True)
    assert catalog(tmp_path, "google", "two", api)[0].id == "dynamic"


def test_metadata():
    for raw in [
        {"id": "nontext", "outputModalities": ["IMAGE"]},
        {"id": "text-embedding"},
        {"id": "old", "shutdown_date": "soon"},
        {"id": "old", "deprecated": True},
    ]:
        assert candidate(raw) is None
    item = candidate(
        {
            "id": "dynamic",
            "capabilities": {"server_tools": {"web_search": {"supported": False}}},
        }
    )
    with pytest.raises(Problem, match="web research"):
        validate([item], "dynamic")


@pytest.mark.parametrize("status", [401, 403, 404, 429, 503])
def test_sanitized_error(status):
    with pytest.raises(Problem) as error, api_errors("google"):
        httpx.Response(
            status,
            text="PRIVATE",
            request=httpx.Request("GET", "https://example.com/PRIVATE"),
        ).raise_for_status()
    assert "PRIVATE" not in str(error.value)


def test_openai_catalog_sdk(monkeypatch):
    sdk = pytest.importorskip("openai")
    from zymail import openai_adapter

    def handle(request):
        assert request.url.path == "/v1/models"
        assert request.headers["authorization"] == "Bearer PRIVATE"
        rows = [
            dict(
                id=ident, created=1, object="model", owned_by="org", shutdown_date=date
            )
            for ident, date in [
                ("brand-new", None),
                ("withdrawn", "soon"),
                ("special-embedding", None),
            ]
        ]
        return httpx.Response(200, json={"object": "list", "data": rows})

    with sdk.OpenAI(
        api_key="PRIVATE",
        base_url="https://api.openai.com/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handle)),
    ) as client:
        monkeypatch.setattr(openai_adapter, "client", lambda _: client)
        assert openai_adapter.OpenAIAdapter("PRIVATE").models() == [
            ai.Model(id="brand-new", name="brand-new")
        ]
