"""Origin-scoped, single-consumer prompts. All mutations run on the event loop."""

import asyncio
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime

from .api_client import GatewayError

CHOICES = {
    word: choice
    for choice, words in {
        "once": "y yes 确认 once",
        "session": "s session 会话",
        "always": "a always 永久",
        "deny": "n no 拒绝 deny",
    }.items()
    for word in words.split()
}

SENSITIVE = re.compile(
    r"(?i)\bbearer\s+|(?:api[_-]?key|token|password|secret|authorization|cookie|密码|密钥)"
    r"""["']?\s*[:=：]"""
)


def _numbered(text):
    match = re.fullmatch(r"([1-9][0-9]{0,8})\s+(.+)", text.strip(), re.S)
    return (int(match[1]), match[2]) if match else (None, text.strip())


def parse_approval(text):
    index, word = _numbered(text)
    choice = CHOICES.get(word)
    return (index, choice) if choice else None


# Natural language is only for the LLM tool. Keep the shortcut grammar separate.
_QUESTION = re.compile(
    r"[?？吗么]|会不会|干嘛|风险|是否|能否|要不要|还是|也许|可能|犹豫|…|[.。]{2}"
)
_NEGATIVE = re.compile(r"不|别|禁止|拒绝|算了|否|取消|放弃|暂停|停止")
_PERMANENT = re.compile(r"(?:永久同意|永久允许|always)[。！!.,，；;]?")
_PREFIX = r"(?:(?:好的?|嗯嗯?|行|可以|没问题)[，,。！!\s]*)?"
_ACTION = r"(?:这个操作|该操作|这项操作|本次操作|它|这个任务)"
_GRANT = r"(?:同意|允许|批准)"
_SCOPE = r"(?:本|本次|这次|当前)?(?:会话|对话)(?:内|里)?"
_IMPLIED_PERMANENT = re.compile(
    _PREFIX + rf"(?:以后|今后|往后|一直|永久)(?:都)?(?:{_GRANT}|(?:不用|不需要|无需)再?问)"
)
_ONCE = re.compile(
    _PREFIX
    + r"(?:请|帮我)?(?:仅限|仅|只)?(?:本次|这次)?"
    + rf"(?:我?{_GRANT}{_ACTION}?(?:执行|继续|一次)?|"
    + rf"(?:继续执行|执行|继续){_ACTION}?)(?:一下)?(?:吧|啊|啦)?"
)
_SESSION = re.compile(
    _PREFIX
    + rf"我?(?:在?{_SCOPE}[，,\s]*都?{_GRANT}|{_GRANT}{_SCOPE})"
    + rf"{_ACTION}?(?:执行)?吧?"
)
_DENY = re.compile(
    r"(?:我|请|那)?(?:算了[，,\s]*)?(?:先|暂时|暂)?"
    rf"(?:(?:拒绝|不同意|不允许|取消)(?:{_ACTION})?|"
    rf"(?:别|不|不要|禁止)(?:执行|继续|跑|运行|批准)(?:{_ACTION})?)(?:了|吧)?"
)
_CONFIRM = "用户意图不明确，请先解答问题或询问确认，严禁自行提交审批。"
_CONFIRM_PERMANENT = "请引导用户回复“永久同意”确认，严禁自行授予永久权限。"


def _check_intent(body: str, decision: str, answer: str) -> None:
    if decision == "clarify":
        # Require the entire answer. A substring can drop a negation or a condition.
        original = re.sub(r"^回复(?:\s+|[：:]\s*|$)", "", body)
        if (
            not original
            or original != answer.strip()
            or re.search(r"[?？]|吗$|为什么|会不会|干嘛", original)
        ):
            raise GatewayError("请核对用户回答并逐字提交，若用户在提问请先解答。")
        return

    if _QUESTION.search(body):
        raise GatewayError(_CONFIRM)
    phrase = body.rstrip("。.!！,，；;").strip()
    if decision == "deny":
        if not _DENY.fullmatch(phrase):
            raise GatewayError(_CONFIRM)
        return
    # A request to stop asking is never itself consent, even to a single run.
    if _IMPLIED_PERMANENT.match(body) and not _PERMANENT.fullmatch(body):
        raise GatewayError(_CONFIRM_PERMANENT)
    if _NEGATIVE.search(body):
        raise GatewayError(_CONFIRM)
    if decision == "always":
        if not _PERMANENT.fullmatch(body):
            raise GatewayError(_CONFIRM_PERMANENT if "永久" in body else _CONFIRM)
        return
    pattern = {"once": _ONCE, "session": _SESSION}.get(decision)
    if not pattern or not pattern.fullmatch(phrase):
        raise GatewayError(_CONFIRM)


def validate_response(
    raw_text: str,
    visible: dict,
    pending,
    *,
    decision: str,
    number: int | None = None,
    answer: str = "",
) -> int:
    """Resolve a tool reply against both the turn snapshot and the live queue."""
    text = raw_text.strip()
    prefix = re.match(r"^#?([1-9][0-9]{0,8})\s+", text)
    index = int(prefix[1]) if prefix else None
    body = text[prefix.end() :] if prefix else text
    clarify = decision == "clarify"
    seen = visible.get("clarify" if clarify else "approval", [])
    current = [p.number for p in pending if p.clarify == clarify]
    if not seen:
        raise GatewayError("本轮无匹配请求，请用户核对编号")
    if index is None:
        if len(seen) > 1 or len(current) > 1:
            raise GatewayError("请用户指定待处理编号 " + "、".join(map(str, current)))
        index = seen[0]
    if (
        index not in seen
        or index not in current
        or (number is not None and (type(number) is not int or number != index))
    ):
        raise GatewayError("本轮无匹配请求，请用户核对编号")
    _check_intent(body, decision, answer)
    return index


def remaining(deadline, timeout):
    if deadline is None:
        return timeout
    try:
        end = float(deadline)
    except (ValueError, TypeError):
        end = datetime.fromisoformat(deadline.replace("Z", "+00:00")).timestamp()
    return max(0, min(timeout, end - time.time()))


@dataclass
class Prompt:
    origin: str
    run: str
    user: str
    number: int
    prompt_id: str
    generation: int
    clarify: bool
    expires: float
    choices: tuple[str, ...]
    summary: str = ""
    timer: asyncio.Task | None = None
    busy: bool = False

    def render(self, event):
        if self.clarify:
            question = event.get("question") or event.get("prompt", "")
            return f"澄清 #{self.number} · {question}\n回复 {self.number} r <回答>"
        options = self.choices
        return (
            f"审批 #{self.number} · {event.get('description', '')}\n{event.get('command', '')}\n"
            f"可选 {', '.join(map(str, options))}\n回复 {self.number} <选项>，超时自动拒绝"
        )


class InteractionManager:
    def __init__(self, client, notify, allowed, timeout):
        self.client = client
        self.notify = notify
        self.allowed = allowed
        self.timeout = timeout
        self._queues = {}
        self.tasks = set()
        self._numbers = {}

    def pending(self, origin):
        return tuple(self._queues.get(origin, {}).values())

    def add(self, origin, run, user, event):
        pid, gen = event["prompt_id"], event["execution_generation"]
        if any((p.run, p.prompt_id, p.generation) == (run, pid, gen) for p in self.pending(origin)):
            return None
        clarify = event.get("kind") == "clarify" or event["event"] == "clarify.request"
        expires = time.monotonic() + remaining(event.get("deadline_at"), self.timeout)
        number = self._numbers.get(origin, 0) + 1
        self._numbers[origin] = number
        defaults = () if clarify else ("once", "session", "always", "deny")
        choices = tuple(event.get("choices", defaults))
        summary = event.get("description")
        if clarify:
            summary = event.get("question") or event.get("prompt")
        p = Prompt(origin, run, user, number, pid, gen, clarify, expires, choices, summary or "")
        self._queues.setdefault(origin, {})[number] = p
        self._schedule(p)
        return p

    def _schedule(self, p):
        p.timer = asyncio.create_task(self._expire(p))
        self.tasks.add(p.timer)
        p.timer.add_done_callback(self.tasks.discard)

    def _remove(self, p):
        queue = self._queues.get(p.origin, {})
        queue.pop(p.number, None)
        if not queue:
            self._queues.pop(p.origin, None)
        if p.timer and p.timer is not asyncio.current_task():
            p.timer.cancel()

    def settle(self, origin, run, event):
        pid = event.get("prompt_id") or event.get("request_id")
        for p in self.pending(origin):
            if (
                p.run == run
                and p.prompt_id == pid
                and event.get("execution_generation", p.generation) == p.generation
            ):
                self._remove(p)

    def clear(self, origin, run):
        for p in self.pending(origin):
            if p.run == run:
                self._remove(p)

    def match(self, origin, user, text):
        index, body = _numbered(text)
        answer = re.fullmatch(r"r\s+(.+)", body, re.S)
        parsed = parse_approval(text)
        if not (answer or parsed):
            return None
        candidates = [
            p
            for p in self.pending(origin)
            if p.clarify == bool(answer)
            and (index is None or index == p.number)
            and (user == p.user or user in self.allowed)
        ]
        if len(candidates) != 1 or candidates[0].busy or candidates[0].expires <= time.monotonic():
            return None
        if parsed and parsed[1] not in candidates[0].choices:
            return None
        return candidates[0], answer[1] if answer else parsed[1]

    def _safe_summary(self, value):
        if not isinstance(value, str) or SENSITIVE.search(value):
            return "[已隐藏]"
        return self.client.redact(value)[:240]

    def describe_pending(self, origin) -> list[dict]:
        now = time.monotonic()
        return [
            {
                "number": p.number,
                "kind": "clarify" if p.clarify else "approval",
                "summary": self._safe_summary(p.summary),
                "choices": [self._safe_summary(c) for c in p.choices],
                "remaining_seconds": math.ceil(p.expires - now),
            }
            for p in self.pending(origin)
            if not p.busy and p.expires > now
        ]

    async def respond(
        self, origin, user, *, decision: str, number: int | None = None, answer: str = ""
    ) -> str:
        clarify = decision == "clarify"
        if not clarify and decision not in CHOICES.values():
            return "无效的审批选项"
        if clarify and not answer.strip():
            return "澄清回答不能为空"
        candidates = [
            p
            for p in self.pending(origin)
            if p.clarify == clarify and (number is None or number == p.number)
        ]
        if not candidates or not any(user == p.user or user in self.allowed for p in candidates):
            return "没有可回复的请求或无权限"
        if len(candidates) > 1:
            return "请指定待处理编号 " + "、".join(str(p.number) for p in candidates)
        p = candidates[0]
        if not clarify and decision not in p.choices:
            return "该请求不允许此审批选项"
        try:
            await self.submit((p, answer.strip() if clarify else decision))
        except GatewayError as exc:
            return str(exc)
        return "已提交回复"

    async def submit(self, reply):
        p, value = reply
        if p.busy or p not in self.pending(p.origin) or time.monotonic() >= p.expires:
            raise GatewayError("请求已过期或已在处理")
        p.busy = True
        p.timer.cancel()
        try:
            send = self.client.clarify if p.clarify else self.client.approve
            await send(p.run, p.prompt_id, p.generation, value)
        except GatewayError as exc:
            if exc.expired:
                self._remove(p)
            elif p in self.pending(p.origin):
                p.busy = False
                self._schedule(p)
            raise
        self._remove(p)

    async def _expire(self, p):
        await asyncio.sleep(max(0, p.expires - time.monotonic()))
        if p.busy or p not in self.pending(p.origin):
            return
        self._remove(p)
        result = "澄清已超时"
        if not p.clarify:
            try:
                await self.client.approve(p.run, p.prompt_id, p.generation, "deny")
                result = "审批超时，已自动拒绝"
            except GatewayError as exc:
                result = f"审批超时，自动拒绝未确认。{exc}"
        await self.notify(p.origin, f"#{p.number} {result}")

    async def close(self):
        self._queues.clear()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
