import asyncio
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from .. import api_client


class Event:
    def __init__(self, text, user="u", origin="o"):
        self.message_str = text
        self.get_sender_id = lambda: user
        self.unified_msg_origin = origin
        self.stop_event = Mock()
        extras = {}
        self.get_extra = extras.get
        self.set_extra = extras.__setitem__


@pytest.fixture
async def plugin(tmp_path, monkeypatch, request):
    def group(name):
        def decorate(fn):
            fn.command = lambda name: lambda f: f
            return fn

        return decorate

    class Star:
        def __init__(self, context):
            self.context = context

    class Chain:
        def message(self, text):
            return text

    class FunctionTool:
        def __class_getitem__(cls, kind):
            return cls

        def __init__(self, name, description, parameters):
            self.name, self.description, self.parameters = name, description, parameters

    for path in (
        "astrbot",
        "astrbot.api",
        "astrbot.api.star",
        "astrbot.api.event",
        "astrbot.core",
        "astrbot.core.agent",
        "astrbot.core.agent.tool",
        "astrbot.core.astr_agent_context",
        "astrbot.api.provider",
    ):
        monkeypatch.setitem(sys.modules, path, ModuleType(path))
    sys.modules["astrbot.core.agent.tool"].FunctionTool = FunctionTool
    sys.modules["astrbot.core.astr_agent_context"].AstrAgentContext = object
    sys.modules["astrbot.api.provider"].ProviderRequest = SimpleNamespace
    star = sys.modules["astrbot.api.star"]
    star.Star = Star
    star.Context = object
    star.StarTools = SimpleNamespace(get_data_dir=lambda name: tmp_path)
    event = sys.modules["astrbot.api.event"]
    event.filter = SimpleNamespace(
        command_group=group,
        CustomFilter=object,
        custom_filter=lambda *a, **kw: lambda f: f,
        on_llm_request=lambda: lambda f: f,
        command=lambda name: lambda f: f,
    )
    event.MessageChain = Chain
    event.AstrMessageEvent = Event
    module = importlib.import_module("..main", __package__)
    registry = []
    config = {"api_key": "TOPSECRET", **getattr(request, "param", {})}
    context = SimpleNamespace(
        send_message=AsyncMock(),
        provider_manager=SimpleNamespace(llm_tools=SimpleNamespace(func_list=registry)),
    )
    if not config.pop("legacy", False):
        context.add_llm_tools = Mock(side_effect=lambda *tools: registry.extend(tools))
    p = module.HermesPlugin(context, config)
    c = p.service.client
    c.approve = AsyncMock()
    c.clarify = AsyncMock()
    c.create_session = AsyncMock(return_value="session")
    c.start_run = AsyncMock(return_value="run")
    c.steer = AsyncMock()
    c.stop = AsyncMock()
    c.models = AsyncMock(return_value=["google/gemini-pro", "TOPSECRET"])
    c.model_options = AsyncMock(
        return_value=api_client.ModelCatalog(
            (
                api_client.ModelOption("google", "google/gemini-pro"),
                api_client.ModelOption("google", "TOPSECRET"),
            )
        )
    )
    c.list_sessions = AsyncMock(return_value=[{"id": "ext", "source": "cli"}])
    c.history = AsyncMock(return_value=[{"role": "user", "content": "TOPSECRET hi"}])
    c.close = AsyncMock()

    async def stream(rid):
        yield dict(
            event="approval.request", prompt_id="p", execution_generation=1, command="TOPSECRET"
        )
        await asyncio.Event().wait()

    c.events = stream
    yield p, module.ShortcutFilter(), c
    await p.terminate()
    sys.modules.pop(module.__name__, None)


async def test_passthrough(plugin):
    p, f, _ = plugin
    for text in ("在吗", "y", "r hi", "1 y", "/other", "/hermesX", ">"):
        event = Event(text)
        assert not f.filter(event, {})
        await p.shortcut(event)
        event.stop_event.assert_not_called()
    p.context.send_message.assert_not_awaited()


async def test_plugin_gateway_profile_paths(plugin):
    p, _, _ = plugin
    paths = []
    for host, profile in [("one", "a"), ("one", "b"), ("two", "a"), ("one", "a")]:
        instance = type(p)(
            p.context,
            {
                "api_base_url": f"https://{host}.invalid/",
                "profile": profile,
                "enable_llm_tools": False,
            },
        )
        try:
            store = instance.service.store
            paths.append(store.path)
            assert instance.service.client.base_url == f"https://{host}.invalid/p/{profile}"
            w = await store.read("o")
            if len(paths) == 4:
                assert (w.model, w.provider, w.reasoning_effort) == ("a", "one", "low")
            else:
                assert w.model is w.provider is w.reasoning_effort is None
                await store.set_model("o", profile, host, "low")
        finally:
            await instance.terminate()
    assert len(set(paths)) == 3 and paths[0] == paths[-1]


@pytest.mark.parametrize(
    "provider,mid", [("nous", "openai/gpt-6.3-astra"), ("custom:myprovider", "org/model:free")]
)
async def test_model_command_disambiguation_round_trip(plugin, provider, mid):
    p, _, c = plugin
    c.model_options.return_value = api_client.ModelCatalog(
        (
            api_client.ModelOption(provider, mid),
            api_client.ModelOption("other", mid),
        )
    )
    await p.cmd_model(Event(f"/hermes model {mid} low"))
    reply = p.context.send_message.await_args.args[1]
    command = f"/hermes model --provider {provider} {mid} low"
    assert command in reply.splitlines()
    for text in (command, f"/hermes model {provider}::{mid} low"):
        await p.cmd_model(Event(text))
        w = await p.service.store.read("o")
        assert (w.provider, w.model, w.reasoning_effort) == (provider, mid, "low")
        await p.cmd_model(Event("/hermes model reset"))
    for invalid in ("--provider", "--provider nous", "nous::", f"{provider}:{mid} low"):
        await p.cmd_model(Event("/hermes model " + invalid))
        assert (await p.service.store.read("o")).model is None


async def test_run_and_shutdown(plugin):
    p, f, c = plugin
    e = Event("> go")
    assert f.filter(e, {})
    await asyncio.gather(p.shortcut(e), p.shortcut(Event("> duplicate")))
    e.stop_event.assert_called_once()
    c.start_run.assert_awaited_once_with(
        "session", "go", model=None, provider=None, reasoning_effort=None
    )
    c.steer.assert_not_awaited()
    await asyncio.sleep(0)
    assert p.service.interactions.pending("o")
    assert "TOPSECRET" not in str(p.context.send_message.await_args_list)
    for e in (Event("y", "stranger"), Event("y!"), Event("y", origin="other"), Event("hi")):
        assert not f.filter(e, {})
        await p.shortcut(e)
        e.stop_event.assert_not_called()
    e = Event("1 y")
    assert f.filter(e, {})
    await p.shortcut(e)
    e.stop_event.assert_called_once()
    c.approve.assert_awaited_once_with("run", "p", 1, "once")
    await p.terminate()
    assert not p.service.runs and not p.service.interactions.tasks
    c.close.assert_awaited_once()


async def test_commands(plugin):
    p, _, c = plugin
    await p.cmd_new(Event("hermes new title words"))
    c.create_session.assert_awaited_once_with("title words")
    await p.shortcut(Event("> first"))
    await p.cmd_steer(Event("hermes steer two words"))
    c.steer.assert_awaited_once_with("run", "two words")
    await p.cmd_abort(Event("hermes abort"))
    c.stop.assert_awaited_once_with("run")
    tasks = set(p.service.interactions.tasks)
    await p.terminate()
    assert all(t.done() for t in tasks)


async def test_terminal_and_clarify(plugin):
    p, f, c = plugin
    resume = asyncio.Event()

    async def stream(rid):
        yield dict(
            event="approval.request",
            kind="clarify",
            prompt_id="q",
            execution_generation=3,
            question="which",
        )
        await resume.wait()
        yield dict(event="run.completed", output="TOPSECRET ok", usage={"total_tokens": 4})

    c.events = stream
    await p.shortcut(Event("> start"))
    await asyncio.sleep(0)
    assert not f.filter(Event("普通回复"), {})
    e = Event("r blue")
    assert f.filter(e, {})
    await p.shortcut(e)
    c.clarify.assert_awaited_once_with("run", "q", 3, "blue")
    resume.set()
    await asyncio.wait_for(p.service.runs["o"].task, 1)
    assert not p.service.runs
    assert "4 tokens" in str(p.context.send_message.await_args_list)
    assert "TOPSECRET" not in str(p.context.send_message.await_args_list)


async def test_unload_while_sending_final(plugin):
    p, _, c = plugin
    sending = asyncio.Event()

    async def stream(rid):
        yield {"event": "run.completed", "output": "done"}

    async def blocking_send(origin, text):
        if "done" in text:
            sending.set()
            await asyncio.Event().wait()

    p.context.send_message.side_effect = blocking_send
    c.events = stream
    await p.shortcut(Event("> job"))
    task = p.service.runs["o"].task
    await asyncio.wait_for(sending.wait(), 1)
    await p.terminate()
    assert task.done()


async def test_busy_and_acl(plugin):
    p, f, c = plugin
    p.service.allowed.add("u")
    p.service.config["steer_on_busy"] = True
    assert not f.filter(Event("> no", "other"), {})
    await p.shortcut(Event("> job"))
    await p.shortcut(Event("> more"))
    c.steer.assert_awaited_once_with("run", "more")
    await p.cmd_new(Event("hermes new blocked"))
    c.create_session.assert_awaited_once()


async def test_owned_only(plugin):
    p, _, c = plugin
    c.history = AsyncMock(return_value=[{"role": "user", "content": "hello"}])
    c.delete_session = AsyncMock()
    await p.cmd_new(Event("hermes new test"))
    await p.cmd_del(Event("hermes del 1", origin="other"))
    await p.cmd_del(Event("hermes del fake"))
    c.delete_session.assert_not_awaited()
    await p.cmd_history(Event("hermes history 2"))
    c.history.assert_awaited_once_with("session", 2)
    await p.cmd_del(Event("hermes del 1"))
    c.delete_session.assert_awaited_once_with("session")


async def test_reply_cannot_jump_to_replacement_prompt(plugin):
    p, f, c = plugin
    await p.shortcut(Event("> job"))
    await asyncio.sleep(0)
    event = Event("y")
    assert f.filter(event, {})
    manager = p.service.interactions
    manager.clear("o", "run")
    manager.add(
        "o", "run", "u", dict(event="approval.request", prompt_id="p2", execution_generation=2)
    )
    await p.shortcut(event)
    c.approve.assert_not_awaited()


async def test_generated_titles_do_not_collide_across_origins(plugin):
    p, _, c = plugin
    await p.cmd_new(Event("hermes new", origin="a"))
    await p.cmd_new(Event("hermes new", origin="b"))
    first, second = c.create_session.await_args_list
    assert first.args != second.args


def tools_for(plugin):
    return {t.name: t for t in plugin.context.provider_manager.llm_tools.func_list}


def wrapper(event):
    return SimpleNamespace(context=SimpleNamespace(event=event))


def pending(p, pid="a", kind="approval"):
    return p.service.interactions.add(
        "o",
        "r",
        "u",
        dict(
            event=f"{kind}.request",
            prompt_id=pid,
            execution_generation=7,
            description="test TOPSECRET",
            question="color?",
            command="private-command",
        ),
    )


def test_schema():
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text("utf8"))
    assert schema["enable_llm_tools"]["default"] is True
    assert schema["llm_tool_mode"]["default"] == "explicit_only"
    assert schema["allow_read_external_sessions"]["default"] is False
    assert schema["history_max_chars"]["default"] == 4000
    assert json.loads(schema["model_aliases"]["default"]) == {}


@pytest.mark.parametrize("plugin", [{"enable_llm_tools": False}], indirect=True)
async def test_disabled(plugin):
    p, _, _ = plugin
    pending(p)
    assert not tools_for(p)
    req = SimpleNamespace(system_prompt="original")
    await p.on_llm_request(Event("同意"), req)
    assert req.system_prompt == "original"


async def test_tools_and_acl(plugin):
    p, _, c = plugin
    tools = tools_for(p)
    p.context.add_llm_tools.assert_called_once()
    assert set(tools) == {
        "hermes_run_task",
        "hermes_control",
        "hermes_model",
        "hermes_respond",
        "hermes_read_sessions",
    }
    p.service.allowed.add("u")
    for tool in tools.values():
        assert "未授权" in await tool.call(wrapper(Event("Hermes", user="other")))
    run = tools["hermes_run_task"]
    assert "显式" in run.description
    await run.call(wrapper(Event("普通聊天")), task="oops")
    c.start_run.assert_not_awaited()
    ctx = wrapper(Event("让 Hermes 整理文件"))
    result = await run.call(ctx, task="整理文件")
    assert "异步" in result and "简短" in result and "推送" in result
    await p.terminate()
    assert not tools_for(p)
    await run.call(ctx, task="oops")
    c.start_run.assert_awaited_once()


@pytest.mark.parametrize("plugin", [{"legacy": True, "llm_tool_mode": "proactive"}], indirect=True)
async def test_proactive_legacy(plugin):
    p, _, c = plugin
    tools = tools_for(p)
    assert "主动" in tools["hermes_run_task"].description
    await tools["hermes_run_task"].call(wrapper(Event("整理文件")), task="go", new_session=True)
    c.start_run.assert_awaited_once()
    await p.terminate()
    assert not tools_for(p)


async def test_llm_prompt_and_explicit_consent(plugin):
    p, _, c = plugin
    p.service.allowed.add("u")
    req = SimpleNamespace(system_prompt="原文")
    await p.on_llm_request(Event("你好"), req)
    pending(p)
    await p.on_llm_request(Event("同意", "outsider"), req)
    await p.on_llm_request(Event("同意", origin="other"), req)
    assert req.system_prompt == "原文"
    respond = tools_for(p)["hermes_respond"]
    for text, decision in [
        ("继续解释", "once"),
        ("不同意", "once"),
        ("同意", "always"),
        ("仅本次同意", "session"),
        ("同意", "deny"),
    ]:
        event = Event(text)
        await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
        await respond.call(wrapper(event), decision=decision)
    c.approve.assert_not_awaited()
    event = Event("仅本次同意")
    await p.on_llm_request(event, req)
    assert req.system_prompt.startswith("原文")
    assert all(x in req.system_prompt for x in ("hermes_respond", "严禁", "本轮", "test"))
    assert "TOPSECRET" not in req.system_prompt and "private-command" not in req.system_prompt
    await respond.call(wrapper(event), decision="once")
    c.approve.assert_awaited_once_with("r", "a", 7, "once")
    pending(p, "b")
    await respond.call(wrapper(event), decision="once")
    c.approve.assert_awaited_once()
    pending(p, "q", "clarify")
    reply = Event("回复 蓝色")
    await p.on_llm_request(reply, SimpleNamespace(system_prompt=""))
    await respond.call(wrapper(reply), decision="clarify", answer="红色")
    c.clarify.assert_not_awaited()
    await respond.call(wrapper(reply), decision="clarify", answer="蓝色")
    c.clarify.assert_awaited_once_with("r", "q", 7, "蓝色")


@pytest.mark.parametrize("plugin", [{"allow_read_external_sessions": True}], indirect=True)
async def test_tools_model_history_control(plugin):
    p, _, c = plugin
    tools = tools_for(p)
    ctx = wrapper(Event("查看 hermes 历史"))
    history = tools["hermes_read_sessions"]
    assert "只读" in history.description
    assert "cli" in await history.call(ctx, action="list_all")
    text = await history.call(ctx, action="read_history", session_id="ext", limit=2)
    c.history.assert_awaited_once_with("ext", 2)
    assert "hi" in text and "TOPSECRET" not in text
    model = tools["hermes_model"]
    assert "TOPSECRET" not in await model.call(ctx, action="list")
    await model.call(ctx, action="set", model="gemini", provider="google")
    win = await p.service.store.read("o")
    assert win.model == "google/gemini-pro" and win.provider == "google"
    await model.call(ctx, action="reset")
    assert (await p.service.store.read("o")).model is None
    await p.service.store.add("o", "local", "test")
    control = tools["hermes_control"]
    assert "local" in await control.call(ctx, action="status")
    c.delete_session = AsyncMock()
    await control.call(ctx, action="del", arg="1")
    c.delete_session.assert_not_awaited()


async def test_model_schema_and_turns(plugin):
    p, _, c = plugin
    tools = tools_for(p)
    assert len(tools) == 5
    model = tools["hermes_model"]
    schema = model.parameters
    assert schema["additionalProperties"] is False and schema["required"] == ["action"]
    props = schema["properties"]
    assert props["action"]["enum"] == ["list", "current", "set", "reset"]
    assert props["reasoning_effort"]["enum"] == ["low", "medium", "high"]
    assert "reasoning_effort" in model.description and "current" in model.description
    mid = "openai/gpt-6.3-astra"
    c.model_options.return_value = api_client.ModelCatalog((api_client.ModelOption("nous", mid),))

    async def invoke(text, action, **kwargs):
        return await model.call(wrapper(Event(text)), action=action, **kwargs)

    assert mid in await invoke("查看 Hermes 模型", "list")
    await invoke("把 Hermes 模型改成 gpt6.3astra", "set", model="gpt6.3astra")
    assert (await p.service.store.read("o")).model == mid
    await invoke(
        "把 Hermes 模型改成 gpt6.3astra low", "set", model="gpt6.3astra", reasoning_effort="low"
    )
    assert (await p.service.store.read("o")).reasoning_effort == "low"
    current = await invoke("Hermes 当前是什么模型", "current")
    assert "low" in current and mid in current
    await invoke("把 Hermes 推理调高", "set", reasoning_effort="high")
    assert (await p.service.store.read("o")).reasoning_effort == "high"
    await invoke("恢复 Hermes 默认模型", "reset")
    assert (await p.service.store.read("o")).model is None
    await p.cmd_model(Event("/hermes model gpt6.3astra low"))
    await tools["hermes_run_task"].call(wrapper(Event("用 Hermes 查询天气")), task="查询天气")
    c.start_run.assert_awaited_once_with(
        "session", "查询天气", model=mid, provider="nous", reasoning_effort="low"
    )


async def test_prompt_respects_available_tools(plugin):
    p, _, _ = plugin
    p.service.allowed.add("u")
    tool = tools_for(p)["hermes_model"]
    for event, selected, expected in [
        (Event("查询 HERMES 模型"), [tool], True),
        (Event("普通聊天"), [tool], False),
        (Event("Hermes", "outsider"), [tool], False),
        (Event("Hermes"), [], False),
        (Event("Hermes"), [SimpleNamespace(name="other")], False),
        (Event("Hermes"), [SimpleNamespace(name="hermes_model", active=False)], False),
    ]:
        req = SimpleNamespace(system_prompt="原文", func_tool=SimpleNamespace(tools=selected))
        await p.on_llm_request(event, req)
        assert ("hermes_*" in req.system_prompt) is expected
        assert req.func_tool.tools == selected
        if not expected:
            assert req.system_prompt == "原文"


async def test_deterministic_commands(plugin):
    p, f, c = plugin
    p.service.prefix = "/"
    for text in ("/approve", "/deny 3", "/hermes model gemini"):
        assert not f.filter(Event(text), {})
    pending(p)
    pending(p, "b")
    await p.cmd_approve(Event("/approve"))
    await p.cmd_approve(Event("/approve 1 no"))
    await p.cmd_deny(Event("/deny 2 extra"))
    c.approve.assert_not_awaited()
    await p.cmd_approve(Event("/approve 1 session"))
    c.approve.assert_awaited_once_with("r", "a", 7, "session")
    await p.cmd_deny(Event("/deny 2"))
    c.approve.assert_awaited_with("r", "b", 7, "deny")
    pending(p, "c")
    await p.cmd_approve(Event("approve"))
    c.approve.assert_awaited_with("r", "c", 7, "once")
    await p.cmd_model(Event("/hermes model gemini"))
    assert (await p.service.store.read("o")).model == "google/gemini-pro"
    await p.cmd_model(Event("/hermes model reset"))
    assert (await p.service.store.read("o")).model is None


async def test_consent_is_bound_to_visible_number(plugin):
    p, _, c = plugin
    tool = tools_for(p)["hermes_respond"]
    pending(p)
    pending(p, "b")
    event = Event("同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=None))
    result = await tool.call(wrapper(event), decision="once", number=2)
    assert "编号" in result
    c.approve.assert_not_awaited()
    event = Event("2 同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    await tool.call(wrapper(event), decision="once", number=1)
    c.approve.assert_not_awaited()
    await tool.call(wrapper(event), decision="once", number=2)
    c.approve.assert_awaited_once_with("r", "b", 7, "once")
    event = Event("同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    p.service.interactions.clear("o", "r")
    pending(p, "c")
    await tool.call(wrapper(event), decision="once")
    c.approve.assert_awaited_once()


async def test_plugin_reload_preserves_new_registration(plugin):
    p, _, c = plugin
    pending(p)
    event = Event("同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    replacement = type(p)(p.context, p.service.config)
    try:
        await p.terminate()
        assert len(tools_for(replacement)) == 5
        pending(replacement, "after")
        replacement.service.client.approve = AsyncMock()
        await tools_for(replacement)["hermes_respond"].call(wrapper(event), decision="once")
        replacement.service.client.approve.assert_not_awaited()
        c.approve.assert_not_awaited()
    finally:
        await replacement.terminate()


async def test_tiered_tool_and_instructions(plugin):
    p, f, c = plugin
    tool = tools_for(p)["hermes_respond"]
    pending(p)
    pending(p, "b")
    req = SimpleNamespace(system_prompt="")
    event = Event("#2 可以，执行吧")
    assert not f.filter(event, {})
    await p.on_llm_request(event, req)
    for prompt in (req.system_prompt, tool.description):
        assert all(x in prompt for x in ("永久同意", "确认", "提问", "澄清", "拒绝"))
    for decision in ("session", "always"):
        await tool.call(wrapper(event), decision=decision, number=2)
    c.approve.assert_not_awaited()
    await tool.call(wrapper(event), decision="once", number=2)
    c.approve.assert_awaited_once_with("r", "b", 7, "once")


@pytest.mark.parametrize("plugin", [{}, {"llm_tool_mode": "proactive"}], indirect=True)
async def test_permanent_confirmation_and_choices(plugin):
    p, _, c = plugin
    tool = tools_for(p)["hermes_respond"]
    first = pending(p)
    first.choices = ("once", "deny")
    for text in ("以后都允许这个操作", "以后都不用问我了", "今后都不需要再问了"):
        event = Event(text)
        await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
        for decision in ("always", "session", "once"):
            result = await tool.call(wrapper(event), decision=decision)
            assert "永久同意" in result and "确认" in result
    for text, decision in [
        ("同意", "session"),
        ("可以，执行吧", "always"),
        ("我不同意这个操作", "once"),
        ("要拒绝吗？", "deny"),
        ("永久同意", "always"),
    ]:
        event = Event(text)
        await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
        await tool.call(wrapper(event), decision=decision)
    c.approve.assert_not_awaited()
    pending(p, "b")
    event = Event("2 永久同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    await tool.call(wrapper(event), decision="always")
    c.approve.assert_awaited_once_with("r", "b", 7, "always")


async def test_approval_arriving_after_snapshot_requires_number(plugin):
    p, _, c = plugin
    tool = tools_for(p)["hermes_respond"]
    pending(p)
    event = Event("同意")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    pending(p, "b")
    assert "编号" in await tool.call(wrapper(event), decision="once", number=1)
    for text in ("全部同意", "1 全部同意"):
        event = Event(text)
        await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
        await tool.call(wrapper(event), decision="once", number=1)
    c.approve.assert_not_awaited()


async def test_natural_clarification_with_multiple_prompts(plugin):
    p, _, c = plugin
    tool = tools_for(p)["hermes_respond"]
    pending(p, "q", "clarify")
    pending(p, "q2", "clarify")
    event = Event("蓝色")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    await tool.call(wrapper(event), decision="clarify", number=1, answer="蓝色")
    c.clarify.assert_not_awaited()
    event = Event("1 选蓝色")
    await p.on_llm_request(event, SimpleNamespace(system_prompt=""))
    await tool.call(wrapper(event), decision="clarify", number=1, answer="选蓝色")
    c.clarify.assert_awaited_once_with("r", "q", 7, "选蓝色")
