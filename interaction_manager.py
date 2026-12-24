"""Origin-scoped, single-consumer prompts. All mutations run on the event loop."""

import asyncio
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


def _numbered(text):
    match = re.fullmatch(r"([1-9][0-9]{0,8})\s+(.+)", text.strip(), re.S)
    return (int(match[1]), match[2]) if match else (None, text.strip())


def parse_approval(text):
    index, word = _numbered(text)
    choice = CHOICES.get(word)
    return (index, choice) if choice else None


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
        choices = tuple(event.get("choices", ("once", "session", "always", "deny")))
        p = Prompt(origin, run, user, number, pid, gen, clarify, expires, choices)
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
