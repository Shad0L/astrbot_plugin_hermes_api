import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from .. import api_client, service
from ..api_client import HermesClient
from ..state_store import StateStore


@pytest.fixture
async def svc(tmp_path):
    client = HermesClient(api_key="SECRET")
    client.models = AsyncMock(return_value=["gemini-pro", "gemini-mini", "other"])
    client.model_options = AsyncMock(
        return_value=api_client.ModelCatalog(
            tuple(api_client.ModelOption("google", mid) for mid in client.models.return_value)
        )
    )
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
        "local", "job", model="gemini-pro", provider="google", reasoning_effort=None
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
    svc.client.model_options.return_value = api_client.ModelCatalog((), entries=("SECRET",))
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
        return api_client.ModelCatalog(())

    svc.client.model_options.side_effect = hold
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


ASTRA = "openai/gpt-6.3-astra"


def catalog(*providers):
    return api_client.ModelCatalog(
        tuple(api_client.ModelOption(p, ASTRA) for p in providers),
        profile_model="base",
        profile_provider="gemini",
    )


@pytest.mark.parametrize("name", ["gpt6.3astra", "GPT-6.3-ASTRA", "Gpt 6_3.AsTra", ASTRA])
async def test_directory_and_start_effort(svc, name):
    svc.client.models.return_value = ["atri"]
    svc.client.model_options.return_value = catalog("nous")
    await svc.set_model("o", "u", name + " low")
    await svc.start_task("o", "u", "run")
    svc.client.models.assert_not_awaited()
    svc.client.start_run.assert_awaited_once_with(
        "local", "run", model=ASTRA, provider="nous", reasoning_effort="low"
    )


async def test_provider_ambiguity_and_alias(svc):
    svc.client.model_options.return_value = catalog("nous", "openrouter")
    for name in ("gpt6.3astra", ASTRA):
        reply = await svc.set_model("o", "u", name)
        assert all(f"/hermes model --provider {p} {ASTRA}" in reply for p in ("nous", "openrouter"))
        assert (await svc.store.read("o")).model is None
    await svc.set_model("o", "u", "gpt6.3astra", provider="OPENROUTER")
    assert (await svc.store.read("o")).provider == "openrouter"
    svc.config["model_aliases"] = {"astra low": "nous:" + ASTRA}
    svc.client.model_options.reset_mock()
    await svc.set_model("o", "u", "ASTRA low", provider="explicit")
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == (ASTRA, "explicit", None)
    svc.client.model_options.assert_not_awaited()


async def test_effort_only_reset_and_bad_queries(svc):
    svc.client.model_options.return_value = catalog("nous")
    assert "模型" in await svc.set_model("o", "u", reasoning_effort="high")
    assert (await svc.store.read("o")).model is None
    await svc.set_model("o", "u", "gpt6.3astra low")
    await svc.set_model("o", "u", reasoning_effort="medium")
    before = await svc.store.read("o")
    assert (before.model, before.provider, before.reasoning_effort) == (ASTRA, "nous", "medium")
    assert "未找到" in await svc.set_model("o", "u", "bogus high")
    assert "强度" in await svc.set_model("o", "u", "g", reasoning_effort="invalid")
    assert await svc.store.read("o") == before
    await svc.set_model("o", "u", "g")
    assert (await svc.store.read("o")).reasoning_effort is None
    await svc.set_model("o", "u", "g low")
    assert (await svc.store.read("o")).reasoning_effort == "low"
    assert "默认" in await svc.set_model("o", "u", "reset")
    w = await svc.store.read("o")
    assert w.model is w.provider is w.reasoning_effort is None


async def test_literal_effort_suffix_and_match_order(svc):
    svc.client.model_options.return_value = api_client.ModelCatalog(
        (
            api_client.ModelOption("p", "test low"),
            api_client.ModelOption("q", "test low plus"),
        )
    )
    await svc.set_model("o", "u", "TEST low")
    w = await svc.store.read("o")
    assert (w.provider, w.model, w.reasoning_effort) == ("p", "test low", None)
    assert service.resolve_model("GEM", ["gem", "gem-mini"], {})[0] == "gem"


async def test_listing_current_and_degraded_selection(svc):
    svc.client.model_options.return_value = catalog("nous")
    reply = await svc.list_models("o", "u")
    assert "Profile" in reply and "gemini:base" in reply and ASTRA in reply
    assert "未找到" in await svc.set_model("o", "u", "vendor/new-model")
    assert "未找到" in await svc.set_model("o", "u", "unlisted", provider="custom")
    svc.client.model_options.return_value = api_client.ModelCatalog((), entries=("atri",))
    reply = await svc.list_models("o", "u")
    assert "兼容入口" in reply and "非完整目录" in reply and "atri" in reply
    saved = await svc.set_model("o", "u", "next low")
    assert "未验证" in saved and "非完整目录" in saved
    svc.client.model_options.reset_mock()
    reply = await svc.current_model("o", "u")
    assert all(word in reply for word in ("next", "low", "下次任务", "会话", "优先"))
    assert "atri" not in reply
    svc.client.model_options.assert_not_awaited()


async def test_effort_command_preserves_route_and_literal_names(svc):
    svc.client.model_options.return_value = catalog("nous")
    await svc.handle("o", "u", "model", "gpt6.3astra")
    await svc.handle("o", "u", "model", "high")
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == (ASTRA, "nous", "high")
    svc.client.model_options.return_value = api_client.ModelCatalog(
        (api_client.ModelOption("p", "low"),)
    )
    await svc.handle("o", "u", "model", "low")
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == ("low", "p", None)


def picker(svc, rows, routes=()):
    del svc.client.model_options, svc.client.models
    entries = [{"id": "atri", "root": "atri", "parent": None}]
    entries.extend({"id": name, "root": ASTRA, "parent": "atri"} for name in routes)

    async def request(method, path, body=None):
        assert method == "GET"
        if path == "/v1/models":
            return {"data": entries}
        assert path == "/api/model/options?include_unconfigured=false"
        return {"providers": rows}

    svc.client._request = AsyncMock(side_effect=request)


@pytest.mark.parametrize("healthy", [True, False])
async def test_ignore_expired_provider(svc, healthy):
    rows = [
        {"slug": "stale", "source": "configured-current", "authenticated": False, "models": [ASTRA]}
    ]
    if healthy:
        rows.append({"slug": "nous", "models": [ASTRA]})
    picker(svc, rows)
    assert "stale" not in await svc.list_models("o", "u")
    reply = await svc.set_model("o", "u", "gpt6.3astra low")
    win = await svc.store.read("o")
    assert "匹配多个" not in reply
    assert win.provider == ("nous" if healthy else None)
    assert win.model == (ASTRA if healthy else None)
    before = win
    await svc.set_model("o", "u", ASTRA, provider="stale")
    assert await svc.store.read("o") == before


@pytest.mark.parametrize(
    "failure,expected",
    [
        (401, "鉴权"),
        (403, "鉴权"),
        ("profile", "profile"),
        ("network", "连接"),
        (503, "503"),
        ("fallback", "profile"),
    ],
)
async def test_failed_catalog_keeps_all_prefs(svc, failure, expected):
    before = await svc.store.set_model("o", "old", "saved", "high")
    del svc.client.model_options, svc.client.models
    if failure == "network":
        svc.client._http = Mock(side_effect=TimeoutError("SECRET"))
    else:
        status = 404 if isinstance(failure, str) else failure
        code = "profile_unknown" if failure == "profile" else "missing"
        err = api_client.http_error(status, {"error": {"code": code, "message": "SECRET"}})
        svc.client._request = AsyncMock(side_effect=err)
    reply = await svc.set_model("o", "u", ASTRA + " low", provider="nous")
    assert await svc.store.read("o") == before
    assert expected in reply.lower() and "SECRET" not in reply


async def test_only_successful_legacy_fallback_allows_unverified(svc):
    del svc.client.model_options, svc.client.models
    svc.client._request = AsyncMock(
        side_effect=[api_client.http_error(404, {}), {"data": [{"id": "atri"}]}]
    )
    result = await svc.set_model("o", "u", ASTRA + " low", provider="nous")
    assert "兼容降级" in result and "未验证" in result
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == (ASTRA, "nous", "low")


async def test_exact_qualified_model_does_not_select_other_variant(svc):
    other = ASTRA + "-900k"
    svc.client.model_options.return_value = api_client.ModelCatalog(
        (api_client.ModelOption("p", other),)
    )
    before = await svc.store.set_model("o", "old", "saved", "high")
    for name in (ASTRA, ASTRA.upper(), "openai/gpt63astra"):
        reply = await svc.set_model("o", "u", name)
        assert await svc.store.read("o") == before
        assert "未找到" in reply and other in reply
    await svc.set_model("o", "u", other.upper())
    assert (await svc.store.read("o")).model == other


async def test_server_routes_separate_from_entrance(svc):
    picker(svc, [{"slug": "nous", "models": [ASTRA]}], ["prod"])
    reply = await svc.list_models("o", "u")
    assert "prod" in reply and "atri" not in reply
    await svc.set_model("o", "u", "prod low", provider="nous")
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == ("prod", None, "low")
    assert "未找到" in await svc.set_model("o", "u", "atri")
    assert await svc.store.read("o") == w
    await svc.start_task("o", "u", "run")
    svc.client.start_run.assert_awaited_once_with(
        "local", "run", model="prod", provider=None, reasoning_effort="low"
    )


async def test_provider_native_alias_and_custom_route(svc):
    picker(svc, [{"slug": "copilot", "aliases": ["github-copilot"], "models": [ASTRA]}])
    await svc.set_model("o", "u", "gpt6.3astra", provider="GITHUB-COPILOT")
    win = await svc.store.read("o")
    assert (win.provider, win.model) == ("copilot", ASTRA)
    svc.client._request.reset_mock()
    for sep in ("::", ":"):
        svc.config["model_aliases"] = {"mine": "custom:myprovider" + sep + "org/model:free"}
        await svc.set_model("o", "u", "mine", reasoning_effort="low")
        win = await svc.store.read("o")
        assert (win.provider, win.model) == ("custom:myprovider", "org/model:free")
    svc.client._request.assert_not_awaited()


@pytest.mark.parametrize(
    "caps,words",
    [
        ({"reasoning": False}, ["不支持推理强度"]),
        ({"reasoning": True, "reasoning_efforts": ["medium", "high"]}, ["medium", "high"]),
    ],
)
async def test_incompatible_reasoning_keeps_old_state(svc, caps, words):
    picker(svc, [{"slug": "p", "models": [ASTRA], "capabilities": {ASTRA: caps}}])
    before = await svc.store.set_model("o", "old", "saved", "high")
    result = await svc.set_model("o", "u", ASTRA + " low")
    assert all(word in result for word in words)
    assert await svc.store.read("o") == before
    await svc.set_model("o", "u", ASTRA)
    result = await svc.set_model("o", "u", reasoning_effort="low")
    assert all(word in result for word in words)
    assert (await svc.store.read("o")).reasoning_effort is None


@pytest.mark.parametrize(
    "caps,hint",
    [
        ({"reasoning": True}, "目录提示支持推理（以实际运行为准）"),
        ({}, "以服务端执行为准"),
    ],
)
async def test_reasoning_hint(svc, caps, hint):
    picker(svc, [{"slug": "p", "models": [ASTRA], "capabilities": {ASTRA: caps}}])
    assert hint in await svc.set_model("o", "u", ASTRA + " low")
    assert (await svc.store.read("o")).reasoning_effort == "low"


@pytest.mark.parametrize("suffix", ["ultra", "max", "xhigh", "minimal", "none"])
async def test_unsupported_suffix_even_in_legacy(svc, suffix):
    svc.client.model_options.return_value = api_client.ModelCatalog((), entries=("atri",))
    literal = ASTRA + " " + suffix
    reply = await svc.set_model("o", "u", literal)
    assert all(word in reply for word in ("low", "medium", "high"))
    assert (await svc.store.read("o")).model is None
    svc.client.model_options.return_value = api_client.ModelCatalog(
        (api_client.ModelOption("p", literal),)
    )
    await svc.set_model("o", "u", literal)
    assert (await svc.store.read("o")).model == literal
    svc.config["model_aliases"] = {literal: "q:m"}
    await svc.set_model("o", "u", literal)
    assert (await svc.store.read("o")).model == "m"


async def test_output_bounded_but_search_complete(svc):
    svc.client.model_options.return_value = api_client.ModelCatalog(
        tuple(api_client.ModelOption("p", f"org/model-{i}") for i in range(1000))
    )
    reply = await svc.list_models("o", "u")
    assert "1000" in reply and "省略" in reply and "org/model-999" not in reply
    assert len(reply) < 2000
    await svc.set_model("o", "u", "org/model-999")
    assert (await svc.store.read("o")).model == "org/model-999"


async def test_profile_name_cannot_fuzzy_match_model(svc):
    picker(svc, [{"slug": "p", "models": ["org/matrix"]}])
    before = await svc.store.set_model("o", "old", "saved", "high")
    await svc.set_model("o", "u", "ATRI low")
    assert await svc.store.read("o") == before


async def test_legacy_selector_rejects_pasted_prefix_and_respects_explicit_id(svc):
    svc.client.model_options.return_value = api_client.ModelCatalog((), entries=("atri",))
    before = await svc.store.set_model("o", "old", "saved", "high")
    for query in ("ATRI", "nous:" + ASTRA, "custom:myprovider:" + ASTRA):
        await svc.set_model("o", "u", query)
        assert await svc.store.read("o") == before
    await svc.set_model("o", "u", "--provider custom:lab variant:org/model low")
    w = await svc.store.read("o")
    assert (w.model, w.provider, w.reasoning_effort) == ("variant:org/model", "custom:lab", "low")


async def test_full_selector_preserves_alias_and_excludes_unauthorized(svc):
    svc.config["model_aliases"] = {"test::x": "custom:team::org/id:free"}
    await svc.set_model("o", "outsider", "test::x")
    assert not svc.store.path.exists()
    await svc.set_model("o", "u", "test::x")
    svc.client.model_options.assert_not_awaited()
    w = await svc.store.read("o")
    assert (w.model, w.provider) == ("org/id:free", "custom:team")
