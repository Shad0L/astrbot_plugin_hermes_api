"""Hermes Gateway transport. Never expose an upstream error body to the caller."""

import asyncio
import json
import re
from asyncio import sleep as backoff
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import aiohttp

TERMINAL = {"run.completed", "run.failed", "run.interrupted", "run.cancelled"}
STALE = {"stale_generation", "approval_not_pending", "clarify_not_pending"}


@dataclass(frozen=True)
class ModelOption:
    provider: str
    model: str
    name: str = ""
    reasoning: bool | None = None
    aliases: tuple[str, ...] = ()
    reasoning_efforts: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ModelCatalog:
    options: tuple[ModelOption, ...]
    profile_model: str = ""
    profile_provider: str = ""
    # None means the picker was available, even if it had no configured models.
    entries: tuple[str, ...] | None = None
    routes: tuple[str, ...] = ()
    # Reserved virtual names must not participate in fuzzy model matching.
    entrances: tuple[str, ...] = ()


class GatewayError(Exception):
    def __init__(self, message, *, expired=False, kind="other"):
        super().__init__(message)
        self.expired = expired
        self.kind = kind


def http_error(status, payload):
    payload = payload if isinstance(payload, dict) else {}
    error = payload.get("error", {})
    code = str(payload.get("code") or (error.get("code", "") if isinstance(error, dict) else error))
    if status in (401, 403):
        return GatewayError("网关鉴权失败，请检查对应 profile 的 .env 和访问权限", kind="auth")
    if code in {"profile_unknown", "profile_not_served", "profile_not_found"}:
        return GatewayError(
            "目标 profile 不存在或未启用，请检查 gateway.multiplex_profiles 配置", kind="profile"
        )
    if status in (404, 405, 501):
        return GatewayError(
            f"接口或资源不可用（HTTP {status}），请检查 profile 和网关版本", kind="unsupported"
        )
    if status == 409:
        if code in STALE:
            return GatewayError("交互请求已过期", expired=True)
        if code == "admission_conflict":
            return GatewayError("会话不可写，可能被其他通道占用，请用 /hermes new")
    if status == 429:
        return GatewayError("达到网关并发上限，请稍后重试")
    if code == "invalid_title":
        return GatewayError("会话标题无效或已占用，请尝试其他标题")
    return GatewayError(f"Hermes 请求失败（HTTP {status}）", kind="http")


def segment(value):
    if not isinstance(value, str) or value in {"", ".", ".."} or "/" in value or "\\" in value:
        raise GatewayError("网关标识无效")
    return quote(value, safe="")


async def check(response):
    if 200 <= response.status < 300:
        return
    try:
        payload = await response.json(content_type=None)
    except (ValueError, LookupError):
        payload = {}
    raise http_error(response.status, payload)


class HermesClient:
    def __init__(
        self, api_base_url="http://127.0.0.1:8642", api_key="", profile="", request_timeout=30
    ):
        base = api_base_url.strip().rstrip("/")
        try:
            parts = urlsplit(base)
            valid = (
                parts.scheme in ("http", "https")
                and parts.hostname
                and not (parts.username is not None or parts.query or parts.fragment)
            )
        except ValueError:
            valid = False
        if not valid:
            raise GatewayError("请检查 api_base_url")
        self.base_url = base + ("/p/" + segment(profile) if profile else "")
        self._key = api_key.strip()
        self.timeout = max(1, request_timeout)
        self._session = None

    def redact(self, text):
        return text.replace(self._key, "[已隐藏]") if self._key else text

    def _http(self):
        if not self._key or not self._key.isprintable():
            raise GatewayError("请配置有效的 API Key")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": "Bearer " + self._key},
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                cookie_jar=aiohttp.DummyCookieJar(),
            )
        return self._session

    async def close(self):
        if self._session is not None:
            await self._session.close()

    async def _request(self, method, path, body=None):
        try:
            async with self._http().request(
                method, self.base_url + path, json=body, allow_redirects=False
            ) as resp:
                await check(resp)
                data = await resp.json(content_type=None) if await resp.read() else {}
                if isinstance(data, (dict, list)):
                    return data
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError):
            raise GatewayError("网关连接失败或超时", kind="network") from None
        except (ValueError, LookupError):
            raise GatewayError("网关响应格式无效", kind="invalid") from None
        raise GatewayError("网关响应格式无效", kind="invalid")

    async def models(self):
        entries, routes = await self._compat_models()
        return [*entries, *routes]

    def _catalog_string(self, value):
        if not isinstance(value, str) or not value.isprintable() or len(value) > 256:
            return ""
        return self.redact(value.strip())

    async def _compat_models(self):
        data = await self._request("GET", "/v1/models")
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise GatewayError("网关入口列表格式无效", kind="invalid")
        entries, routes = [], []
        for row in data["data"]:
            if not isinstance(row, dict) or not (mid := self._catalog_string(row.get("id"))):
                continue
            # v1.0.8 marks the profile entrance with parent=null and each route with its parent ID.
            if self._catalog_string(row.get("parent")):
                routes.append(mid)
            else:
                entries.append(mid)
        return tuple(entries), tuple(routes)

    async def model_options(self, include_unconfigured: bool = False) -> ModelCatalog:
        """Read the profile picker. Never turn compatibility entries into model IDs."""

        path = "/api/model/options?include_unconfigured=" + str(include_unconfigured).lower()
        try:
            data = await self._request("GET", path)
        except GatewayError as exc:
            if exc.kind != "unsupported":
                raise
            entries, routes = await self._compat_models()
            if not entries:
                raise GatewayError("网关未返回有效兼容入口", kind="invalid") from None
            return ModelCatalog((), entries=entries, routes=routes)
        if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
            raise GatewayError("模型目录格式无效", kind="invalid")
        try:
            entrances, routes = await self._compat_models()
        except GatewayError as exc:
            if exc.kind != "unsupported":
                raise
            entrances, routes = (), ()
        return self._parse_catalog(data, routes, entrances)

    def _parse_catalog(self, data, routes, entrances):
        clean = self._catalog_string
        options = {}
        default = clean(data.get("provider"))
        default_model = clean(data.get("model"))
        for row in data["providers"]:
            if not isinstance(row, dict):
                continue
            provider = clean(row.get("slug") or row.get("provider"))
            raw = row.get("aliases")
            aliases = tuple(filter(None, map(clean, raw))) if isinstance(raw, list) else ()
            if row.get("configured") is False or row.get("authenticated") is False:
                if default and any(
                    default.casefold() == name.casefold() for name in (provider, *aliases)
                ):
                    default = default_model = ""
                continue
            if not provider or not isinstance(row.get("models"), list):
                continue
            caps = row.get("capabilities")
            for item in row["models"]:
                info = item if isinstance(item, dict) else {"id": item}
                mid = clean(info.get("id"))
                if not mid:
                    continue
                hints = caps.get(mid) if isinstance(caps, dict) else None
                if not isinstance(hints, dict):
                    hints = info.get("capabilities")
                if not isinstance(hints, dict):
                    hints = info
                reasoning = hints.get("reasoning", hints.get("supports_reasoning"))
                levels = hints.get("reasoning_efforts")
                efforts = None
                if isinstance(levels, list):
                    efforts = tuple(level.casefold() for level in map(clean, levels) if level)
                name = clean(info.get("display_name") or info.get("name")) or mid
                options[provider, mid] = ModelOption(
                    provider,
                    mid,
                    name,
                    reasoning if isinstance(reasoning, bool) else None,
                    aliases,
                    efforts,
                )
        return ModelCatalog(
            tuple(options.values()), default_model, default, routes=routes, entrances=entrances
        )

    async def create_session(self, title):
        data = await self._request("POST", "/api/sessions", {"title": title})
        session = data.get("session") or {}
        if session.get("source", data.get("source", "api_server")) != "api_server":
            raise GatewayError("网关返回了其他通道的会话，已拒绝使用")
        sid = session.get("id") or data.get("id") or data.get("session_id")
        segment(sid)
        return sid

    async def list_sessions(self):
        data = await self._request("GET", "/api/sessions")
        return data["data"]

    async def delete_session(self, sid):
        await self._request("DELETE", "/api/sessions/" + segment(sid))

    async def history(self, sid, limit):
        data = await self._request(
            "GET", f"/api/sessions/{segment(sid)}/messages?limit={int(limit)}"
        )
        return data["data"]

    async def start_run(
        self, sid, text, *, model=None, provider=None, reasoning_effort: str | None = None
    ):
        body = {"input": text, "session_id": sid}
        if model and model.strip():
            body["model"] = model.strip()
            if provider and provider.strip():
                body["provider"] = provider.strip()
        if reasoning_effort and reasoning_effort.strip():
            body["model_options"] = {
                "reasoning": {"enabled": True, "effort": reasoning_effort.strip()}
            }
        data = await self._request("POST", "/v1/runs", body)
        rid = data.get("run_id")
        segment(rid)
        return rid

    async def stop(self, rid):
        await self._request("POST", f"/v1/runs/{segment(rid)}/stop")

    async def steer(self, rid, text):
        await self._request("POST", f"/v1/runs/{segment(rid)}/steer", {"input": text})

    async def approve(self, rid, prompt_id, generation, choice):
        await self._request(
            "POST",
            f"/v1/runs/{segment(rid)}/approval",
            {"request_id": prompt_id, "execution_generation": generation, "choice": choice},
        )

    async def clarify(self, rid, prompt_id, generation, answer):
        await self._request(
            "POST",
            f"/v1/runs/{segment(rid)}/clarify",
            {"request_id": prompt_id, "execution_generation": generation, "answer": answer},
        )

    async def events(self, rid):
        url = f"{self.base_url}/v1/runs/{segment(rid)}/events"
        timeout = aiohttp.ClientTimeout(total=None, connect=self.timeout)
        last = None
        for attempt in range(4):
            headers = {"Accept": "text/event-stream"}
            if last is not None:
                headers["Last-Event-ID"] = str(last)
            seq = None
            try:
                async with self._http().get(
                    url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=False,
                    read_bufsize=4 * 1024 * 1024,
                ) as resp:
                    await check(resp)
                    async for raw in resp.content:
                        line = raw.decode().strip()
                        if line.startswith("id:"):
                            value = line[3:].strip()
                            if not re.fullmatch(r"[0-9]{1,30}", value):
                                raise GatewayError("事件序号无效")
                            seq = int(value)
                        elif line.startswith("data:"):
                            event = json.loads(line[5:])
                            if not isinstance(event, dict):
                                raise GatewayError("事件格式无效")
                            if seq is not None:
                                if last is not None and seq <= last:
                                    continue
                                last = seq
                            seq = None
                            yield event
                            if event.get("event") in TERMINAL:
                                return
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, LookupError):
                pass
            if attempt < 3:
                await backoff(2**attempt)
        raise GatewayError("事件流重连失败，远端任务可能仍在运行")
