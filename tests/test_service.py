import asyncio
from unittest.mock import AsyncMock

import pytest

from .. import service
from ..api_client import HermesClient
from ..state_store import StateStore


@pytest.fixture
async def svc(tmp_path):
    client = HermesClient(api_key="SECRET")
    client.models = AsyncMock(return_value=["gemini-pro", "gemini-mini", "other"])
    client.create_session = AsyncMock(return_value="local")
    client.start_run = AsyncMock(return_value="running")
    client.delete_session = AsyncMock()
    client.history = AsyncMock(
        return_value=[
            {"role": "user", "content": "early" * 40},
            {"role": "assistant", "content": "SECRET latest"},
        ]
    )
    client.list_sessions = AsyncMock(
        return_value=[
            {"id": "ext", "title": "SECRET chat", "source": "cli", "private": "omit"},
            {"id": "other", "source": "api_server"},
        ]
    )

    async def stream(rid):
        await asyncio.Event().wait()
        yield {}

    client.events = stream
    s = service.HermesService(
        client,
        StateStore(tmp_path / "state.json"),
        AsyncMock(),
        {
            "allowed_users": ["u"],
            "history_max_chars": 40,
            "model_aliases": '{"g": "google:gemini-pro"}',
        },
    )
    yield s
    await s.close()


def test_resolution():
    resolve = service.resolve_model
    models = ["gem", "gem-pro", "gem-mini"]
    assert resolve("Gem", models, {"gEM": "p:model"}) == ("model", "p", ["p:model"])
    assert resolve("g", models, {"G": "google/g"}) == ("google/g", None, ["google/g"])
    assert resolve("gem", models, {}) == ("gem", None, ["gem"])
    assert resolve("PRO", models, {}) == ("gem-pro", None, ["gem-pro"])
    assert resolve("gem-", models, {}) == (None, None, models[1:])
    assert resolve("none", models, {}) == (None, None, [])


async def test_models_and_start(svc):
    await svc.store.add("o", "previous", "test")
    await svc.set_model("o", "u", "G")
    assert "google:gemini-pro" in await svc.list_models("o", "u")
    for query in ("gemini", "bad"):
        result = await svc.set_model("o", "u", query)
        assert "gemini-pro" in result and "gemini-mini" in result
    result = await asyncio.wait_for(svc.start_task("o", "u", "job", new_session=True), 2)
    assert "异步" in result and "推送" in result
    svc.client.start_run.assert_awaited_once_with(
        "local", "job", model="gemini-pro", provider="google"
    )
    assert not svc.runs["o"].task.done()
    assert (await svc.store.read("o")).current == "local"
    await svc.start_task("o", "u", "again", new_session=True)
    svc.client.create_session.assert_awaited_once()
    for word in ("reset", "default", "默认", "清除"):
        await svc.set_model("o", "u", "other")
        assert (await svc.store.read("o")).model == "other"
        await svc.set_model("o", "u", word)
        win = await svc.store.read("o")
        assert win.model is win.provider is None


@pytest.mark.parametrize("settings", [{}, {"allow_read_external_sessions": False}])
async def test_history_scopes(svc, settings):
    svc.config.update(settings)
    await svc.store.add("o", "old", "first")
    await svc.store.add("o", "current", "second")
    await svc.list_external_sessions("o", "u")
    await svc.read_history("o", "u", session_id="ext")
    svc.client.list_sessions.assert_not_awaited()
    svc.client.history.assert_not_awaited()
    for sid in (None, "old"):
        text = await svc.read_history("o", "u", session_id=sid)
        assert len(text) <= 40 and "截断" in text and "latest" in text and "SECRET" not in text
        svc.client.history.assert_awaited_with(sid or "current", 10)


async def test_external_read_only(svc):
    svc.config["allow_read_external_sessions"] = True
    await svc.list_external_sessions("o", "stranger")
    await svc.read_history("o", "stranger", session_id="ext")
    svc.client.list_sessions.assert_not_awaited()
    svc.client.history.assert_not_awaited()
    text = await svc.list_external_sessions("o", "u", limit=1)
    assert all(word in text for word in ("只读", "ext", "chat", "cli"))
    assert not any(word in text for word in ("SECRET", "other", "omit"))
    text = await svc.read_history("o", "u", session_id="ext", limit=3, max_chars=20)
    assert len(text) <= 20 and "截断" in text and text.endswith("latest")
    svc.client.history.assert_awaited_once_with("ext", 3)
    assert not svc.store.path.exists()
    for command in ("sw", "del"):
        await svc.handle("o", "u", command, "1")
    svc.client.delete_session.assert_not_awaited()
    await svc.start_task("o", "u", "task")
    assert svc.client.start_run.await_args.args[0] == "local"


async def test_service_acl_and_redaction(svc):
    await svc.start_task("o", "outsider", "task")
    await svc.set_model("o", "outsider", "other")
    svc.client.start_run.assert_not_awaited()
    assert not svc.store.path.exists()
    svc.client.models.return_value = ["SECRET"]
    assert "SECRET" not in await svc.list_models("o", "u")
    await svc.handle("o", "u", "health", "")
    assert "SECRET" not in svc._notify.await_args.args[1]


async def test_history_omits_partial_older_messages(svc):
    svc.config["allow_read_external_sessions"] = True
    text = await svc.read_history("o", "u", session_id="ext", max_chars=400)
    assert text == "【已截断】\nassistant · [已隐藏] latest"
    short = await svc.read_history("o", "u", session_id="ext", max_chars=5)
    assert len(short) <= 5 and "截断" in short


def test_literal_model_name_wins_over_case_variants():
    models = ["Model", "model"]
    assert service.resolve_model("model", models, {}) == ("model", None, ["model"])
    assert service.resolve_model("MODEL", models, {}) == (None, None, models)


async def test_busy_lock_does_not_block_interactions(svc):
    started, release = asyncio.Event(), asyncio.Event()

    async def hold():
        started.set()
        await release.wait()
        return []

    svc.client.models.side_effect = hold
    svc.client.approve = AsyncMock()
    svc.interactions.add(
        "o", "r", "u", dict(event="approval.request", prompt_id="p", execution_generation=3)
    )
    listing = asyncio.create_task(svc.list_models("o", "u"))
    await asyncio.wait_for(started.wait(), 1)
    next_task = asyncio.create_task(svc.start_task("o", "u", "task"))
    try:
        await asyncio.wait_for(svc.respond_interaction("o", "u", decision="deny"), 1)
        svc.client.approve.assert_awaited_once_with("r", "p", 3, "deny")
        svc.client.start_run.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(listing, next_task)
    svc.client.start_run.assert_awaited_once()
