import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from .. import interaction_manager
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


async def test_describe_and_respond(manager):
    m = manager
    m.client.redact = lambda text: text.replace("SECRET", "***")
    m.add("o", "r", "u", event(description="检查 SECRET", command="private"))
    m.add("o", "r", "u", event("q", kind="clarify", question="颜色？"))
    items = m.describe_pending("o")
    assert [i["kind"] for i in items] == ["approval", "clarify"]
    assert items[0]["summary"] == "检查 ***"
    assert items[0]["choices"] == ["once", "session", "always", "deny"]
    assert 0 < items[0]["remaining_seconds"] <= 10
    assert items[1]["summary"] == "颜色？" and items[1]["choices"] == []
    assert set(items[0]) == {"number", "kind", "summary", "choices", "remaining_seconds"}
    assert not m.describe_pending("other")
    assert "空" in await m.respond("o", "u", decision="clarify", answer="  ")
    m.client.clarify.assert_not_awaited()
    await m.respond("o", "friend", decision="clarify", answer="蓝色")
    m.client.clarify.assert_awaited_once_with("r", "q", 2, "蓝色")
    await m.respond("o", "u", decision="once")
    m.client.approve.assert_awaited_once_with("r", "p", 2, "once")
    assert not m.describe_pending("o")


async def test_safe_summary_and_duplicate_while_sending(manager):
    m = manager
    m.client.redact = lambda text: text
    m.add("o", "r", "u", event(description="check token=private-value"))
    assert "private-value" not in m.describe_pending("o")[0]["summary"]
    sending, finish = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        sending.set()
        await finish.wait()

    m.client.approve.side_effect = hold
    first = asyncio.create_task(m.respond("o", "u", decision="once"))
    await asyncio.wait_for(sending.wait(), 1)
    try:
        assert "处理" in await m.respond("o", "u", decision="once")
        m.client.approve.assert_awaited_once()
    finally:
        finish.set()
        await first


async def test_respond_checks(manager):
    m = manager
    first = m.add("o", "r", "u", event(choices=["once", "deny"]))
    m.add("o", "r", "u", event("second"))
    result = await m.respond("o", "u", decision="once")
    assert "1" in result and "2" in result
    for user, decision in [("other", "once"), ("u", "always"), ("u", "invalid")]:
        assert await m.respond("o", user, decision=decision, number=1)
    first.busy = True
    await m.respond("o", "u", decision="once", number=1)
    m.client.approve.assert_not_awaited()
    first.busy = False
    m.client.approve.side_effect = GatewayError("已过期", expired=True)
    assert "过期" in await m.respond("o", "u", decision="deny", number=1)
    m.client.approve.assert_awaited_once_with("r", "p", 2, "deny")
    m.settle("o", "r", {"prompt_id": "second"})
    assert not m.describe_pending("o")


@pytest.mark.parametrize(
    "decision,phrases",
    [
        (
            "once",
            [
                "同意",
                "好的，同意",
                "可以，执行吧",
                "允许它执行",
                "没问题，继续",
                "这次允许",
                "帮我批准一下",
                "同意这个操作",
                "嗯，允许吧！",
                "行，继续执行",
                "仅本次同意",
            ],
        ),
        (
            "session",
            [
                "本会话同意",
                "会话同意",
                "这次会话都允许",
                "当前会话都同意",
                "本次对话允许",
                "当前会话，允许它执行",
                "我同意本次会话",
                "好的，允许本次对话执行",
            ],
        ),
        ("always", ["永久同意", "永久允许。", "always!"]),
        (
            "deny",
            [
                "拒绝",
                "不同意",
                "我不同意这个操作",
                "不允许",
                "别执行",
                "不要执行",
                "先别执行",
                "取消",
                "算了，别跑了",
                "算了不跑了",
            ],
        ),
    ],
)
async def test_tiered_approval(manager, decision, phrases):
    manager.add("o", "r", "u", event())
    for text in phrases:
        assert (
            interaction_manager.validate_response(
                text, {"approval": [1]}, manager.pending("o"), decision=decision
            )
            == 1
        ), text


@pytest.mark.parametrize("decision", ["once", "session", "always", "deny"])
async def test_questions_ambivalence_and_contradictions(manager, decision):
    manager.add("o", "r", "u", event())
    for text in [
        "可以执行吗？",
        "这个操作具体是干什么的？",
        "要拒绝吗？",
        "拒绝?",
        "为什么拒绝",
        "本会话同意吗",
        "永久同意？",
        "有什么风险",
        "同意还是拒绝",
        "我说的是“同意”",
        "如果安全就同意",
        "同意，但先别执行",
        "可以",
        "行",
        "继续解释",
        "全部同意",
        "永久同意吧",
        "以后都允许这个操作",
        "以后都不用问我了",
        "嗯，永久允许",
        "同意。。。",
        "我执行",
        "我继续",
        "会话全部同意",
    ]:
        with pytest.raises(GatewayError):
            interaction_manager.validate_response(
                text, {"approval": [1]}, manager.pending("o"), decision=decision
            )


@pytest.mark.parametrize("decision", ["once", "session", "always"])
async def test_no_positive_consent_from_negation(manager, decision):
    manager.add("o", "r", "u", event())
    for text in [
        "我不同意这个操作",
        "先别执行",
        "算了不跑了",
        "禁止执行",
        "拒绝同意",
        "暂不同意",
        "本会话不允许",
        "别永久同意",
        "否",
        "不要执行",
        "不，允许它执行",
    ]:
        with pytest.raises(GatewayError):
            interaction_manager.validate_response(
                text, {"approval": [1]}, manager.pending("o"), decision=decision
            )


async def test_clarification_source(manager):
    manager.add("o", "r", "u", event(kind="clarify"))
    for text, answer in [
        ("回复 蓝色", "蓝色"),
        ("蓝色", "蓝色"),
        ("1 选蓝色", "选蓝色"),
        ("1 回复 蓝色", "蓝色"),
        ("选蓝色就行", "选蓝色就行"),
        ("不要红色", "不要红色"),
    ]:
        assert (
            interaction_manager.validate_response(
                text, {"clarify": [1]}, manager.pending("o"), decision="clarify", answer=answer
            )
            == 1
        )
    for text, answer in [
        ("回复 蓝色", "红色"),
        ("蓝色", "红色"),
        ("选蓝色", "红色"),
        ("不要红色", "红色"),
        ("回复 ", "回复"),
        ("蓝色", ""),
        ("蓝色吗？", "蓝色吗？"),
        ("为什么要选蓝色", "为什么要选蓝色"),
    ]:
        with pytest.raises(GatewayError):
            interaction_manager.validate_response(
                text, {"clarify": [1]}, manager.pending("o"), decision="clarify", answer=answer
            )
