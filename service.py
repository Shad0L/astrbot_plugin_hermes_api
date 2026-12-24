"""Framework-independent orchestration for commands and active runs."""

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakValueDictionary

from .api_client import TERMINAL, GatewayError
from .interaction_manager import InteractionManager
from .progress_tracker import ProgressTracker


@dataclass
class Run:
    rid: str
    user: str
    task: asyncio.Task | None = None


def positive(value):
    if not value.isdecimal() or len(value) > 8 or int(value) < 1:
        raise GatewayError("请输入有效的正整数")
    return int(value)


class HermesService:
    def __init__(self, client, store, notify, config):
        self.client = client
        self.store = store
        self.notify = notify
        self.config = config
        self.prefix = config.get("quick_prefix", ">").strip()
        self.allowed = {str(u).strip() for u in config.get("allowed_users", []) if str(u).strip()}
        self.interactions = InteractionManager(
            client, notify, self.allowed, config.get("approval_timeout", 120)
        )
        self.runs = {}
        self._locks = WeakValueDictionary()
        self.closed = False

    def authorized(self, user):
        return not self.closed and bool(user) and (not self.allowed or user in self.allowed)

    def match(self, origin, user, text):
        if not self.authorized(user):
            return None
        reply = self.interactions.match(origin, user, text)
        if reply:
            return "reply", reply
        if self.prefix and text.startswith(self.prefix):
            body = text[len(self.prefix) :].strip()
            if body:
                return "start", body
        return None

    async def handle(self, origin, user, command, arg):
        if not self.authorized(user):
            return
        try:
            if command == "reply":
                await self.interactions.submit(arg)
                message = "已提交回复"
            else:
                async with self._locks.setdefault(origin, asyncio.Lock()):
                    if self.closed:
                        return
                    message = await self._command(origin, user, command, arg)
        except GatewayError as exc:
            message = str(exc)
        except Exception:
            message = "操作失败，请检查网关响应和本地数据目录"
        await self.notify(origin, message)

    async def _command(self, origin, user, command, arg):
        run = self.runs.get(origin)
        if command == "help":
            return (
                "/hermes help | health | new [标题] | list | sw <序号> | del <序号>\n"
                "/hermes status | history [条数] | steer <内容> | abort\n"
                + (f"{self.prefix} <任务>\n" if self.prefix else "")
                + "审批 [序号] y/s/a/n（一次/会话/永久/拒绝） · 澄清 [序号] r <回答>"
            )
        if command == "health":
            return "网关可用 · " + ", ".join(await self.client.models())
        if command in {"abort", "steer"} or (command == "start" and run):
            if not run:
                return "当前没有运行中的任务"
            if user != run.user and user not in self.allowed:
                return "仅发起人或白名单成员可控制任务"
            if command == "abort":
                await self.client.stop(run.rid)
                return "已请求中断"
            if command == "start" and not self.config.get("steer_on_busy", False):
                return "任务正在运行，请用 /hermes abort 或 /hermes steer <内容>"
            if not arg:
                return "用法 /hermes steer <内容>"
            await self.client.steer(run.rid, arg)
            return "已提交纠偏"
        window = await self.store.read(origin)
        sid = window.current
        if command == "status":
            state = f"运行中 {run.rid}" if run else "空闲"
            return f"会话 {sid or '未选择'} · {state} · 待交互 {len(self.interactions.pending(origin))}"
        if command == "list":
            return (
                "\n".join(
                    f"{i}. {'* ' if s['id'] == sid else ''}{s['title']}"
                    for i, s in enumerate(window.sessions, 1)
                )
                or "暂无会话"
            )
        if command == "history":
            if not sid:
                return "请先 /hermes new"
            rows = await self.client.history(sid, positive(arg or "10"))
            return (
                "\n".join(f"{row.get('role', '')} · {row.get('content', '')}" for row in rows)
                or "暂无消息"
            )
        if run:
            return "请先等待任务结束或 /hermes abort"
        if command in {"sw", "del"}:
            index = positive(arg)
            if index > len(window.sessions):
                return "会话序号无效"
            item = window.at(index)
            if command == "sw":
                await self.store.switch(origin, index)
                return "已切换至 " + item["title"]
            await self.client.delete_session(item["id"])
            await self.store.remove(origin, index)
            return "已删除 " + item["title"]
        if command == "new" or (command == "start" and not sid):
            if command == "start" and not self.config.get("auto_create_session", True):
                return "请先 /hermes new"
            title = (
                self.client.redact(arg)
                if command == "new" and arg
                else f"AstrBot {uuid4().hex[:12]}"
            )
            sid = await self.client.create_session(title)
            await self.store.add(origin, sid, title)
            if command == "new":
                return "已创建并切换至 " + title
        if command != "start":
            return "请查看 /hermes help"
        rid = await self.client.start_run(sid, arg)
        if self.closed:
            return "插件正在卸载"
        run = Run(rid, user)
        self.runs[origin] = run
        run.task = asyncio.create_task(self._watch(origin, run))
        return "Hermes 已开始运行"

    async def _clock(self, origin, tracker):
        while True:
            await asyncio.sleep(1)
            message = tracker.tick(waiting=bool(self.interactions.pending(origin)))
            if message:
                await self.notify(origin, message)

    async def _watch(self, origin, run):
        try:
            result = await self._consume(origin, run)
            await self.notify(origin, result)
        finally:
            self.runs.pop(origin, None)

    async def _consume(self, origin, run):
        tracker = ProgressTracker(
            self.config.get("progress_interval", 8),
            self.config.get("idle_heartbeat", 60),
            self.config.get("progress_enabled", True),
        )
        clock = asyncio.create_task(self._clock(origin, tracker))
        result = "事件流提前关闭，远端任务可能仍在运行"
        try:
            async with aclosing(self.client.events(run.rid)) as stream:
                async for event in stream:
                    name = event.get("event", "")
                    if name in TERMINAL:
                        result = tracker.finish(event)
                        break
                    tracker.feed(event)
                    if name in {
                        "approval.responded",
                        "approval.settled",
                        "clarify.responded",
                        "clarify.settled",
                    }:
                        self.interactions.settle(origin, run.rid, event)
                    elif (
                        name in {"approval.request", "clarify.request"}
                        or event.get("kind") == "clarify"
                    ):
                        p = self.interactions.add(origin, run.rid, run.user, event)
                        if p:
                            await self.notify(origin, p.render(event))
        except GatewayError as exc:
            result = str(exc)
        except Exception:
            result = "无法处理网关事件，请检查 API 版本"
        finally:
            clock.cancel()
            self.interactions.clear(origin, run.rid)
            await asyncio.gather(clock, return_exceptions=True)
        return result

    async def close(self):
        if self.closed:
            return
        self.closed = True
        tasks = [r.task for r in self.runs.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.runs.clear()
        await self.interactions.close()
        await self.client.close()
