import asyncio
import importlib
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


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
async def plugin(tmp_path, monkeypatch):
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

    for path in ("astrbot", "astrbot.api", "astrbot.api.star", "astrbot.api.event"):
        monkeypatch.setitem(sys.modules, path, ModuleType(path))
    star = sys.modules["astrbot.api.star"]
    star.Star = Star
    star.Context = object
    star.StarTools = SimpleNamespace(get_data_dir=lambda name: tmp_path)
    event = sys.modules["astrbot.api.event"]
    event.filter = SimpleNamespace(
        command_group=group, CustomFilter=object, custom_filter=lambda *a, **kw: lambda f: f
    )
    event.MessageChain = Chain
    event.AstrMessageEvent = Event
    module = importlib.import_module("..main", __package__)
    p = module.HermesPlugin(AsyncMock(), {"api_key": "TOPSECRET"})
    c = p.service.client
    c.approve = AsyncMock()
    c.clarify = AsyncMock()
    c.create_session = AsyncMock(return_value="session")
    c.start_run = AsyncMock(return_value="run")
    c.steer = AsyncMock()
    c.stop = AsyncMock()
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


async def test_run_and_shutdown(plugin):
    p, f, c = plugin
    e = Event("> go")
    assert f.filter(e, {})
    await asyncio.gather(p.shortcut(e), p.shortcut(Event("> duplicate")))
    e.stop_event.assert_called_once()
    c.start_run.assert_awaited_once_with("session", "go")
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
