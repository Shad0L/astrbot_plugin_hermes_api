"""Framework-independent orchestration for commands and active runs."""

import asyncio
import json
from contextlib import aclosing
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakValueDictionary

from .api_client import TERMINAL, GatewayError
from .interaction_manager import InteractionManager, validate_response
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


def resolve_model(
    query: str, available: list[str], aliases: dict[str, str]
) -> tuple[str | None, str | None, list[str]]:
    query = query.strip()
    if not query:
        return None, None, []
    folded = query.casefold()
    for name, target in aliases.items():
        if name.casefold() == folded:
            target = target.strip()
            provider, sep, model = target.partition(":")
            if sep and provider.strip() and model.strip():
                return model.strip(), provider.strip(), [target]
            if target and not sep:
                return target, None, [target]
            return None, None, []
    if query in available:
        return query, None, [query]
    hits = [name for name in dict.fromkeys(available) if folded in name.casefold()]
    return (hits[0] if len(hits) == 1 else None), None, hits


def model_aliases(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


class HermesService:
    def __init__(self, client, store, notify, config):
        self.client = client
        self.store = store
        self._notify = notify
        self.config = config
        self.prefix = config.get("quick_prefix", ">").strip()
        self.allowed = {str(u).strip() for u in config.get("allowed_users", []) if str(u).strip()}
        self.interactions = InteractionManager(
            client, self.notify, self.allowed, config.get("approval_timeout", 120)
        )
        self.runs = {}
        self._locks = WeakValueDictionary()
        self.closed = False

    def authorized(self, user):
        return not self.closed and bool(user) and (not self.allowed or user in self.allowed)

    async def notify(self, origin, text):
        await self._notify(origin, self.client.redact(text))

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
        message = await self._execute(origin, user, command, arg)
        if not self.closed:
            await self.notify(origin, message)

    async def start_task(self, origin, user, task: str, *, new_session: bool = False) -> str:
        return await self._execute(origin, user, "start", task.strip(), new_session=new_session)

    async def list_models(self, origin, user) -> str:
        return await self._execute(origin, user, "model")

    async def set_model(self, origin, user, query: str, *, provider=None) -> str:
        return await self._execute(origin, user, "model", query.strip(), provider=provider)

    async def respond_interaction(
        self, origin, user, *, decision: str, number: int | None = None, answer: str = ""
    ) -> str:
        return await self._execute(
            origin, user, "respond", decision=decision, number=number, answer=answer
        )

    async def respond_from_message(
        self, origin, user, raw_text, visible, *, decision, number=None, answer=""
    ) -> str:
        if not self.authorized(user):
            return self.client.redact("未授权或插件已卸载")
        try:
            index = validate_response(
                raw_text,
                visible,
                self.interactions.pending(origin),
                decision=decision,
                number=number,
                answer=answer,
            )
        except GatewayError as exc:
            return self.client.redact(str(exc))
        # Consume this event's snapshot before the first await, including concurrent tool calls.
        visible.clear()
        return await self.respond_interaction(
            origin, user, decision=decision, number=index, answer=answer
        )

    async def read_history(
        self,
        origin,
        user,
        *,
        limit: int = 10,
        session_id: str | None = None,
        max_chars: int | None = None,
    ) -> str:
        return await self._execute(
            origin, user, "history", str(limit), session_id=session_id, max_chars=max_chars
        )

    async def list_external_sessions(self, origin, user, *, limit: int = 20) -> str:
        return await self._execute(origin, user, "external", str(limit))

    async def control(self, origin, user, action, arg=""):
        if action not in {"status", "abort", "steer", "list", "switch", "history"}:
            return self.client.redact("无效的控制操作")
        return await self._execute(origin, user, "sw" if action == "switch" else action, arg)

    async def _execute(self, origin, user, command, arg="", **options):
        if not self.authorized(user):
            return self.client.redact("未授权或插件已卸载")
        try:
            if command == "reply":
                await self.interactions.submit(arg)
                message = "已提交回复"
            elif command == "respond":
                message = await self.interactions.respond(origin, user, **options)
            else:
                async with self._locks.setdefault(origin, asyncio.Lock()):
                    if self.closed:
                        return self.client.redact("插件正在卸载")
                    message = await self._command(origin, user, command, arg, **options)
        except GatewayError as exc:
            message = str(exc)
        except Exception:
            message = "操作失败，请检查网关响应和本地数据目录"
        return self.client.redact(message)

    async def _model(self, origin, query, provider):
        if query.casefold() in {"reset", "default", "默认", "清除"}:
            await self.store.set_model(origin, None)
            return "已恢复 Hermes 默认模型"
        aliases = model_aliases(self.config.get("model_aliases", {}))
        model, source, hits = resolve_model(query, [], aliases)
        if not model:
            available = await self.client.models()
            choices = "、".join([*available, *aliases]) or "无"
            if not query:
                win = await self.store.read(origin)
                current = (f"{win.provider}:" if win.provider else "") + (win.model or "默认")
                return f"当前模型 {current}\n可用模型及简称 {choices}"
            model, source, hits = resolve_model(query, available, aliases)
            if not model:
                if hits:
                    return "匹配多个模型，请指定 " + "、".join(hits)
                return "未找到模型，可选 " + choices
        source = (provider or "").strip() or source
        await self.store.set_model(origin, model, source)
        return "下次任务使用 " + (f"{source}:" if source else "") + model

    async def _history(self, window, limit, session_id, max_chars):
        sid = session_id or window.current
        if not sid:
            return "请先 /hermes new"
        if not any(s["id"] == sid for s in window.sessions) and not self.config.get(
            "allow_read_external_sessions", False
        ):
            return "未开启外部会话只读查询"
        cap = max(1, self.config.get("history_max_chars", 4000))
        if max_chars is not None:
            cap = min(cap, max(1, max_chars))
        rows = await self.client.history(sid, limit)
        messages = [
            self.client.redact(f"{r.get('role', '')} · {r.get('content', '')}") for r in rows
        ]
        text = "\n".join(messages) or "暂无消息"
        if len(text) <= cap:
            return text
        marker = "【已截断】\n"
        room = cap - len(marker)
        if room <= 0:
            return marker[:cap]
        # Keep complete messages whenever the newest one fits.
        if len(messages[-1]) > room:
            return marker + messages[-1][-room:]
        start = len(messages) - 1
        room -= len(messages[start])
        while start and len(messages[start - 1]) + 1 <= room:
            start -= 1
            room -= len(messages[start]) + 1
        return marker + "\n".join(messages[start:])

    async def _command(
        self,
        origin,
        user,
        command,
        arg,
        *,
        new_session=False,
        provider=None,
        session_id=None,
        max_chars=None,
    ):
        run = self.runs.get(origin)
        if command == "help":
            return (
                "/hermes help | health | new [标题] | list | sw <序号> | del <序号>\n"
                "/hermes status | history [条数] | steer <内容> | abort\n"
                "/hermes model [名称|reset] · /approve [编号] [once|session|always] · /deny [编号]\n"
                + (f"{self.prefix} <任务>\n" if self.prefix else "")
                + "审批 [序号] y/s/a/n（一次/会话/永久/拒绝） · 澄清 [序号] r <回答>"
            )
        if command == "health":
            return "网关可用 · " + ", ".join(await self.client.models())
        if command == "model":
            return await self._model(origin, arg.strip(), provider)
        if command == "external":
            if not self.config.get("allow_read_external_sessions", False):
                return "未开启外部会话只读查询"
            limit = positive(arg)
            sessions = await self.client.list_sessions()
            return "同 Profile 会话，仅供只读查询历史\n" + (
                "\n".join(
                    f"{s['id']} · {s.get('title', '')} · {s.get('source', '')}"
                    for s in sessions[:limit]
                )
                or "暂无会话"
            )
        if command == "start" and not arg:
            return "任务不能为空"
        if new_session and run:
            return "请先等待任务结束或 /hermes abort"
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
            return await self._history(window, positive(arg or "10"), session_id, max_chars)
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
        if command == "new" or (command == "start" and (new_session or not sid)):
            if (
                command == "start"
                and not new_session
                and not self.config.get("auto_create_session", True)
            ):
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
        rid = await self.client.start_run(sid, arg, model=window.model, provider=window.provider)
        if self.closed:
            return "插件正在卸载"
        run = Run(rid, user)
        self.runs[origin] = run
        run.task = asyncio.create_task(self._watch(origin, run))
        return "Hermes 任务已异步提交，结果会直接推送。"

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
