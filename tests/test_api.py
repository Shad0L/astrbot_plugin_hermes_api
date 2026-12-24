from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from api_client import GatewayError, HermesClient

KEY = "testing-secret"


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
