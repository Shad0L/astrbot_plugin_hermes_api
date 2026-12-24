"""Framework-independent orchestration for commands and active runs."""

import asyncio
import json
import re
from contextlib import aclosing
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakValueDictionary

from .api_client import TERMINAL, GatewayError, ModelCatalog, ModelOption
from .interaction_manager import InteractionManager, validate_response
from .progress_tracker import ProgressTracker

EFFORTS = ("low", "medium", "high")
UNSUPPORTED_EFFORTS = {"ultra", "max", "xhigh", "minimal", "none", "persistent"}
EFFORT_HELP = "推理强度仅支持 low、medium、high"
CATALOG_LIMIT = 20


@dataclass
class Run:
    rid: str
    user: str
    task: asyncio.Task | None = None


def positive(value):
    if not value.isdecimal() or len(value) > 8 or int(value) < 1:
        raise GatewayError("请输入有效的正整数")
    return int(value)


def _normalized(name):
    return re.sub(r"[ ._-]", "", name.casefold())


def _alias_target(target):
    target = target.strip()
    if "::" in target:
        provider, _, model = target.partition("::")
    else:
        provider, sep, model = target.partition(":")
        if not sep or "/" in provider:
            return target or None, None
        if provider.casefold() == "custom" and ":" in model:
            key, _, model = model.partition(":")
            provider += ":" + key
    if not provider.strip() or not model.strip():
        return None, None
    return model.strip(), provider.strip()


def _model_selector(query, provider):
    parts = query.split(maxsplit=2)
    if parts[0] == "--provider":
        if len(parts) != 3:
            raise GatewayError(
                "用法：/hermes model --provider <provider> <model> [low|medium|high]"
            )
        _, selected, query = parts
    elif "::" in query:
        selected, _, query = query.partition("::")
    else:
        return query, provider
    selected, query = selected.strip(), query.strip()
    if not selected or not query or any(ch.isspace() for ch in selected):
        raise GatewayError("请提供完整的 provider 和模型 ID")
    if provider and provider.casefold() != selected.casefold():
        raise GatewayError("指定的 provider 冲突，请只选择一个")
    return query, selected


def resolve_model(
    query: str, available: list[str], aliases: dict[str, str]
) -> tuple[str | None, str | None, list[str]]:
    query = query.strip()
    if not query:
        return None, None, []
    folded = query.casefold()
    for name, target in aliases.items():
        if name.casefold() == folded:
            model, provider = _alias_target(target)
            return model, provider, [target.strip()] if model else []
    if query in available:
        return query, None, [query]
    names = list(dict.fromkeys(available))
    hits = [name for name in names if name.casefold() == folded]
    if "/" in query:
        return (hits[0] if len(hits) == 1 else None), None, hits
    if not hits:
        hits = [name for name in names if name.rsplit("/", 1)[-1].casefold() == folded]
    if not hits:
        hits = [name for name in names if folded in name.casefold()]
    if not hits and (key := _normalized(query)):
        hits = [
            name
            for name in names
            if key in (_normalized(name), _normalized(name.rsplit("/", 1)[-1]))
        ]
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


def _window_model(win):
    if not win.model:
        return "当前窗口无覆盖，继承 Hermes Profile 默认模型、Provider 和推理强度"
    route = f"{win.provider}:{win.model}" if win.provider else win.model
    return (
        f"当前窗口覆盖 {route}（Provider {win.provider or '继承 Profile 默认'}，"
        f"推理强度 {win.reasoning_effort or '继承 Profile 默认'}）\n"
        "下次任务将请求此设置，复用已有 Hermes 会话时，服务端会话级模型设置可能优先生效。"
    )


def _limited(items, separator="、", *, total=None):
    total = len(items) if total is None else total
    shown = separator.join(items[:CATALOG_LIMIT])
    if total > CATALOG_LIMIT:
        shown += f"\n共 {total} 项，省略 {total - CATALOG_LIMIT} 项，可直接指定模型 ID。"
    return shown


def _capability(option: ModelOption | None, effort=None):
    if option and option.reasoning is False:
        if effort:
            raise GatewayError("该模型不支持推理强度控制，已保留原设置")
        return "不支持推理强度控制"
    if option and option.reasoning_efforts is not None:
        levels = "、".join(option.reasoning_efforts) or "无"
        if effort and effort not in option.reasoning_efforts:
            raise GatewayError(f"该模型声明支持的推理强度为 {levels}，已保留原设置")
        return "目录声明推理强度 " + levels
    if option and option.reasoning is True:
        return "目录提示支持推理（以实际运行为准）"
    return "推理能力未知，最终效果以服务端执行为准" if effort else ""


def _catalog_text(catalog: ModelCatalog, aliases):
    lines = []
    if catalog.entries is not None:
        lines.append(
            "兼容降级，当前仅获得兼容入口（/v1/models），非完整目录：" + _limited(catalog.entries)
        )
    else:
        if catalog.profile_model:
            provider = catalog.profile_provider or "未知"
            lines.append(f"Hermes Profile 默认配置 {provider}:{catalog.profile_model}")
        rows = []
        for option in catalog.options[:CATALOG_LIMIT]:
            label = f" {option.name}" if option.name and option.name != option.model else ""
            hint = _capability(option)
            rows.append(
                f"{option.provider}::{option.model}{label}" + (f"（{hint}）" if hint else "")
            )
        lines.append("已配置模型：" + (_limited(rows, total=len(catalog.options)) or "暂无"))
    if catalog.routes:
        lines.append("服务端路由别名：" + _limited(catalog.routes))
    if aliases:
        lines.append("模型简称：" + _limited(list(aliases)))
    return "\n".join(lines)


def _candidates(catalog, provider):
    if not provider:
        return catalog.options
    key = provider.casefold()
    exact = [opt for opt in catalog.options if opt.provider.casefold() == key]
    return exact or [
        opt for opt in catalog.options if any(alias.casefold() == key for alias in opt.aliases)
    ]


def _select_route(query, provider, candidates, catalog, aliases, effort):
    """Resolve IDs first, then expand back to every matching provider route."""
    if query in catalog.routes:
        return ModelOption("", query), ""
    if any(query.casefold() == name.casefold() for name in (catalog.entries or catalog.entrances)):
        raise GatewayError("未找到底层模型，该名称是 Profile 兼容入口，请指定模型 ID")
    _, _, hits = resolve_model(query, [opt.model for opt in candidates], {})
    matched = set(hits)
    routes = [opt for opt in candidates if opt.model in matched]
    if len(routes) > 1:
        suffix = f" {effort}" if effort else ""
        choices = [f"/hermes model --provider {opt.provider} {opt.model}{suffix}" for opt in routes]
        raise GatewayError("匹配多个模型，请复制其中一条命令：\n" + _limited(choices, "\n"))
    if routes:
        return routes[0], ""
    if not catalog.entries:
        if "/" in query:
            near = [opt for opt in candidates if query.casefold() in opt.model.casefold()]
            if near:
                raise GatewayError(
                    "未找到精确模型 ID，请确认相近候选：\n"
                    + _limited([f"{opt.provider}::{opt.model}" for opt in near], "\n")
                )
        raise GatewayError("未找到模型。\n" + _catalog_text(catalog, aliases))
    if not provider and re.match(r"^[^/:\s]+:[^/\s]+/", query):
        raise GatewayError("请使用 /hermes model --provider <provider> <model> 指定提供商")
    return ModelOption(provider, query), _catalog_text(catalog, {}) + "\n已保存未验证的窗口覆盖。\n"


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

    async def current_model(self, origin, user) -> str:
        return await self._execute(origin, user, "model", "current")

    async def set_model(
        self, origin, user, query: str = "", *, provider=None, reasoning_effort: str | None = None
    ) -> str:
        return await self._execute(
            origin,
            user,
            "model",
            query.strip(),
            provider=provider,
            reasoning_effort=reasoning_effort,
        )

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

    async def _model(self, origin, query, provider, reasoning_effort=None):
        action = query.casefold()
        if action in {"reset", "default", "默认", "清除"}:
            await self.store.set_model(origin, None)
            return "已清空当前窗口覆盖，恢复 Hermes Profile 默认模型、Provider 和推理强度"
        if action == "current":
            return _window_model(await self.store.read(origin))
        if reasoning_effort is not None and reasoning_effort not in EFFORTS:
            return EFFORT_HELP
        if not query and reasoning_effort:
            return await self._set_effort(origin, reasoning_effort)
        aliases = model_aliases(self.config.get("model_aliases", {}))
        if action in {"", "list"}:
            win = await self.store.read(origin)
            return (
                _window_model(win)
                + "\n"
                + _catalog_text(await self.client.model_options(), aliases)
            )

        provider = (provider or "").strip()
        if not any(key.casefold() == action for key in aliases):
            query, provider = _model_selector(query, provider)
        model, source, _ = resolve_model(query, [], aliases)
        if model:
            return await self._save_model(
                origin, ModelOption(provider or source or "", model), reasoning_effort
            )

        catalog = await self.client.model_options()
        candidates = _candidates(catalog, provider)
        folded = query.casefold()
        # Literal IDs and aliases may themselves end in an effort word.
        if query not in catalog.routes and not any(
            opt.model.casefold() == folded for opt in candidates
        ):
            if folded in EFFORTS and not provider and not reasoning_effort:
                return await self._set_effort(origin, folded, catalog)
            parts = query.rsplit(None, 1)
            if len(parts) == 2 and parts[1].casefold() in UNSUPPORTED_EFFORTS:
                return EFFORT_HELP
            if len(parts) == 2 and parts[1].casefold() in EFFORTS:
                query = parts[0]
                reasoning_effort = reasoning_effort or parts[1].casefold()
                model, source, _ = resolve_model(query, [], aliases)
        if model:
            option, notice = ModelOption(provider or source or "", model), ""
        else:
            option, notice = _select_route(
                query, provider, candidates, catalog, aliases, reasoning_effort
            )
        return notice + await self._save_model(origin, option, reasoning_effort)

    async def _save_model(self, origin, option, effort):
        hint = _capability(option, effort)
        win = await self.store.set_model(origin, option.model, option.provider or None, effort)
        return _window_model(win) + ("\n" + hint if hint else "")

    async def _set_effort(self, origin, effort, catalog=None):
        win = await self.store.read(origin)
        if not win.model:
            return "请先为当前窗口设置模型"
        catalog = catalog or await self.client.model_options()
        option = next(
            (
                opt
                for opt in catalog.options
                if opt.model == win.model and opt.provider == win.provider
            ),
            ModelOption(win.provider or "", win.model),
        )
        return await self._save_model(origin, option, effort)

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
        reasoning_effort=None,
        session_id=None,
        max_chars=None,
    ):
        run = self.runs.get(origin)
        if command == "help":
            return (
                "/hermes help | health | new [标题] | list | sw <序号> | del <序号>\n"
                "/hermes status | history [条数] | steer <内容> | abort\n"
                "/hermes model [list|current|reset] · /hermes model [--provider 提供商] 模型 [low|medium|high]\n"
                "/approve [编号] [once|session|always] · /deny [编号]\n"
                + (f"{self.prefix} <任务>\n" if self.prefix else "")
                + "审批 [序号] y/s/a/n（一次/会话/永久/拒绝） · 澄清 [序号] r <回答>"
            )
        if command == "health":
            return "网关可用 · 兼容入口 " + ", ".join(await self.client.models())
        if command == "model":
            return await self._model(origin, arg.strip(), provider, reasoning_effort)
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
        rid = await self.client.start_run(
            sid,
            arg,
            model=window.model,
            provider=window.provider,
            reasoning_effort=window.reasoning_effort,
        )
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
