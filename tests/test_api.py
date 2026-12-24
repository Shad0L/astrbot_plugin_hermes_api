from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from api_client import GatewayError, HermesClient

KEY = "testing-secret"


class AsyncTimeout(Exception):
    """Stand in for Python 3.10's separate asyncio.TimeoutError on newer Python."""


@pytest.mark.parametrize("timeout", [TimeoutError, AsyncTimeout])
async def test_distinct_timeout_classes(monkeypatch, timeout):
    monkeypatch.setattr("api_client.asyncio", SimpleNamespace(TimeoutError=AsyncTimeout))
    client = HermesClient()
    client._http = Mock(side_effect=timeout(KEY))
    with pytest.raises(GatewayError) as error:
        await client.model_options()
    assert error.value.kind == "network" and KEY not in str(error.value)
    client._http.assert_called_once()


@pytest.fixture
async def gateway():
    calls, replies = [], []

    async def handle(req):
        calls.append(
            (
                req.method,
                req.path_qs,
                dict(req.headers),
                await req.json() if req.can_read_body else None,
            )
        )
        status, data = replies.pop(0)
        if isinstance(data, str):
            return web.Response(text=data, status=status, content_type="text/event-stream")
        return web.json_response(data, status=status)

    app = web.Application()
    app.router.add_route("*", "/{rest:.*}", handle)
    async with TestServer(app) as server:
        client = HermesClient(str(server.make_url("/")), KEY, profile="atri")
        try:
            yield client, calls, replies
        finally:
            await client.close()


async def test_contract(gateway):
    c, calls, rs = gateway
    assert HermesClient("http://localhost:8642///", KEY).base_url == "http://localhost:8642"
    rs.extend(
        (200, item)
        for item in [
            {"session": {"id": "sid"}, "id": "wrong"},
            {"run_id": "rid", "status": "started"},
            {},
            {},
            {},
            {},
            {"object": "list", "data": [{"role": "assistant", "content": "ok"}]},
            {"object": "list", "data": [{"id": "sid"}]},
            {},
            {"data": [{"id": "model"}]},
        ]
    )
    sid = await c.create_session("demo")
    assert sid == "sid"
    rid = await c.start_run(sid, "hello")
    await c.approve(rid, "p", 1, "once")
    await c.clarify(rid, "q", 2, "ok")
    await c.steer(rid, "more")
    await c.stop(rid)
    assert await c.history(sid, 4) == [{"role": "assistant", "content": "ok"}]
    assert await c.list_sessions() == [{"id": "sid"}]
    await c.delete_session(sid)
    assert await c.models() == ["model"]
    assert [(m, p.removeprefix("/p/atri"), b) for m, p, _, b in calls] == [
        ("POST", "/api/sessions", {"title": "demo"}),
        ("POST", "/v1/runs", {"input": "hello", "session_id": "sid"}),
        (
            "POST",
            "/v1/runs/rid/approval",
            {"request_id": "p", "execution_generation": 1, "choice": "once"},
        ),
        (
            "POST",
            "/v1/runs/rid/clarify",
            {"request_id": "q", "execution_generation": 2, "answer": "ok"},
        ),
        ("POST", "/v1/runs/rid/steer", {"input": "more"}),
        ("POST", "/v1/runs/rid/stop", None),
        ("GET", "/api/sessions/sid/messages?limit=4", None),
        ("GET", "/api/sessions", None),
        ("DELETE", "/api/sessions/sid", None),
        ("GET", "/v1/models", None),
    ]
    assert all(
        p.startswith("/p/atri/") and h["Authorization"] == "Bearer " + KEY for _, p, h, _ in calls
    )


@pytest.mark.parametrize("field", ["id", "session_id"])
async def test_fallback(gateway, field):
    c, _, rs = gateway
    rs.append((200, {field: "s"}))
    assert await c.create_session("demo") == "s"


@pytest.mark.parametrize(
    "model,provider,extra",
    [
        (None, None, {}),
        (" ", "provider", {}),
        ("gemini", "", {"model": "gemini"}),
        ("gemini", "google", {"model": "gemini", "provider": "google"}),
    ],
)
async def test_run_overrides(gateway, model, provider, extra):
    client, calls, replies = gateway
    replies.append((200, {"run_id": "r"}))
    await client.start_run("sid", "task", model=model, provider=provider)
    assert [body for _, _, _, body in calls] == [{"session_id": "sid", "input": "task", **extra}]


async def test_model_options(gateway):
    client, calls, replies = gateway
    mid = "openai/gpt-6.3-astra"
    rows = [
        {
            "slug": "nous",
            "name": "Nous",
            "models": [mid],
            "private": "omit",
            "aliases": ["native"],
            "capabilities": {
                mid: {
                    "reasoning": True,
                    "reasoning_efforts": ["medium", "high"],
                    "unexpected": "omit",
                }
            },
        },
        {"slug": "openrouter", "models": [{"id": mid, "name": "Astra", "reasoning": False}]},
        {"slug": "other", "configured": False, "models": ["hidden"]},
        {"slug": "expired", "authenticated": False, "models": [mid]},
    ]
    replies.append((200, {"providers": rows, "model": "base", "provider": "default"}))
    replies.append(
        (
            200,
            {
                "data": [
                    {"id": "atri", "root": "atri", "parent": None},
                    {"id": "prod", "root": mid, "parent": "atri"},
                ]
            },
        )
    )
    catalog = await client.model_options()
    assert [call[1] for call in calls] == [
        "/p/atri/api/model/options?include_unconfigured=false",
        "/p/atri/v1/models",
    ]
    assert [(o.provider, o.model, o.name, o.reasoning) for o in catalog.options] == [
        ("nous", mid, mid, True),
        ("openrouter", mid, "Astra", False),
    ]
    assert (catalog.profile_model, catalog.profile_provider) == ("base", "default")
    assert "omit" not in repr(catalog)
    assert catalog.entries is None
    assert catalog.routes == ("prod",)
    assert catalog.options[0].aliases == ("native",)
    assert catalog.options[0].reasoning_efforts == ("medium", "high")


@pytest.mark.parametrize("status", [404, 405, 501])
async def test_model_options_fallback(gateway, status):
    client, calls, replies = gateway
    replies.extend([(status, {"invalid": KEY}), (200, {"data": [{"id": "atri"}]})])
    catalog = await client.model_options()
    assert not catalog.options and catalog.entries == ("atri",)
    assert not catalog.profile_model and KEY not in repr(catalog)
    assert calls[-1][1] == "/p/atri/v1/models"


@pytest.mark.parametrize(
    "status,body,kind",
    [
        (401, {}, "auth"),
        (403, {}, "auth"),
        (503, {}, "http"),
        (404, {"error": {"code": "profile_unknown"}}, "profile"),
        (404, {"error": "missing", "code": "profile_not_served"}, "profile"),
        (200, {"invalid": KEY}, "invalid"),
    ],
)
async def test_catalog_failure_is_not_legacy(gateway, status, body, kind):
    client, calls, replies = gateway
    replies.extend([(status, body), (200, {"data": [{"id": "atri"}]})])
    with pytest.raises(GatewayError) as exc:
        await client.model_options()
    assert exc.value.kind == kind and KEY not in str(exc.value)
    assert len(calls) == 1


@pytest.mark.parametrize("first", [(404, {}), (200, {"providers": []})])
async def test_compatible_endpoint_auth_failure(gateway, first):
    client, _, replies = gateway
    replies.extend([first, (401, {"message": KEY})])
    with pytest.raises(GatewayError) as exc:
        await client.model_options()
    assert exc.value.kind == "auth" and KEY not in str(exc.value)


@pytest.mark.parametrize("status", [200, 503])
async def test_effort_body_no_retry(gateway, status):
    client, calls, replies = gateway
    replies.append((status, {"run_id": "rid"}))
    run = client.start_run("s", "go", model="a/b", provider="p", reasoning_effort="low")
    if status == 200:
        assert await run == "rid"
    else:
        with pytest.raises(GatewayError):
            await run
    assert [call[3] for call in calls] == [
        {
            "session_id": "s",
            "input": "go",
            "model": "a/b",
            "provider": "p",
            "model_options": {"reasoning": {"enabled": True, "effort": "low"}},
        }
    ]


@pytest.mark.parametrize(
    "status,code,match",
    [
        (401, "bad", ".env"),
        (404, "profile_unknown", "multiplex_profiles"),
        (409, "stale_generation", "过期"),
        (409, "approval_not_pending", "过期"),
        (409, "admission_conflict", "/hermes new"),
        (429, "busy", "并发"),
        (500, KEY, "500"),
    ],
)
async def test_error(gateway, status, code, match):
    c, _, rs = gateway
    rs.append((status, {"error": {"code": code, "message": KEY}}))
    with pytest.raises(GatewayError, match=match) as exc:
        await c.models()
    assert KEY not in repr(exc.value)


async def test_stream(gateway, monkeypatch):
    c, calls, rs = gateway
    stream = (Path(__file__).parent / "events.sse").read_text(encoding="utf8")
    first, rest = stream.split("id: 3\n")
    rs.extend([(200, first), (200, "id: 3\n" + rest)])
    monkeypatch.setattr("api_client.backoff", AsyncMock())
    events = [item async for item in c.events("r")]
    assert [e["event"] for e in events] == [
        "tool.started",
        "tool.completed",
        "approval.request",
        "approval.settled",
        "clarify.request",
        "clarify.responded",
        "message.delta",
        "run.completed",
    ]
    assert events[-1]["output"] == "好了"
    assert calls[1][2]["Last-Event-ID"] == "2"
    assert calls[1][2]["Authorization"] == "Bearer " + KEY


async def test_retry_limit(gateway, monkeypatch):
    c, calls, rs = gateway
    rs.extend([(200, ": keepalive\n")] * 4)
    delay = AsyncMock()
    monkeypatch.setattr("api_client.backoff", delay)
    with pytest.raises(GatewayError):
        await anext(c.events("r"))
    assert len(calls) == 4
    assert [x.args[0] for x in delay.await_args_list] == [1, 2, 4]


async def test_large_terminal_frame(gateway, monkeypatch):
    c, _, rs = gateway
    monkeypatch.setattr("api_client.backoff", AsyncMock())
    output = "x" * 300000
    rs.extend([(200, 'id: 1\ndata: {"event":"run.completed","output":"' + output + '"}\n\n')] * 4)
    assert [item["output"] async for item in c.events("r")] == [output]


async def test_reject_foreign_source(gateway):
    c, _, rs = gateway
    rs.append((200, {"session": {"id": "foreign", "source": "telegram"}}))
    with pytest.raises(GatewayError):
        await c.create_session("test")
