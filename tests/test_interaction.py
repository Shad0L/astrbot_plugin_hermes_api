import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from ..api_client import GatewayError
from ..interaction_manager import InteractionManager, parse_approval


@pytest.mark.parametrize(
    "tokens,value",
    [
        ("y yes 确认 once", "once"),
        ("session 会话 s", "session"),
        ("a always 永久", "always"),
        ("n no deny 拒绝", "deny"),
    ],
)
def test_commands(tokens, value):
    for token in tokens.split():
        assert parse_approval(token) == (None, value)
        assert parse_approval("1 " + token) == (1, value)
    for chat in ["yes please", "y!", "在吗", "0 y", "2yes", "r hello"]:
        assert parse_approval(chat) is None


def event(pid="p", **fields):
    return dict(event="approval.request", prompt_id=pid, execution_generation=2, **fields)


@pytest.fixture
async def manager():
    m = InteractionManager(AsyncMock(), AsyncMock(), {"friend"}, 10)
    yield m
    await m.close()


async def test_queue(manager):
    m = manager
    m.add("o", "r", "user", event())
    m.add("o", "r", "user", event("q", kind="clarify", prompt="颜色"))
    assert not m.match("other", "user", "y")
    assert not m.match("o", "stranger", "1 y")
    assert not m.match("o", "stranger", "r blue")
    assert not m.match("o", "user", "blue")
    assert not m.match("o", "user", "2 y")
    await m.submit(m.match("o", "friend", "2 r sky blue"))
    m.client.clarify.assert_awaited_once_with("r", "q", 2, "sky blue")
    await m.submit(m.match("o", "user", "y"))
    m.client.approve.assert_awaited_once_with("r", "p", 2, "once")
    assert not m.pending("o")


async def test_timeout(manager):
    manager.add("o", "r", "u", event(deadline_at=time.time() - 1))
    await asyncio.wait_for(asyncio.gather(*manager.tasks), 1)
    manager.client.approve.assert_awaited_once_with("r", "p", 2, "deny")
    manager.notify.assert_awaited_once()
    assert not manager.pending("o")


async def test_stale_and_duplicate(manager):
    m = manager
    m.add("o", "r", "u", event())
    assert not m.add("o", "r", "u", event())
    m.client.approve.side_effect = GatewayError("已过期", expired=True)
    with pytest.raises(GatewayError):
        await m.submit(m.match("o", "u", "y"))
    assert not m.pending("o")


async def test_settle(manager):
    manager.add("o", "r", "u", event())
    manager.settle("o", "r", {"prompt_id": "p"})
    assert not manager.pending("o")
    await manager.close()
    assert not manager.tasks


async def test_restricted_choices(manager):
    manager.add("o", "r", "u", event(choices=["once", "deny"]))
    assert manager.match("o", "u", "a") is None
    assert manager.match("o", "u", "y")
