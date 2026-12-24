"""AstrBot boundary. Only explicit commands and matched shortcuts wake the plugin."""

import hashlib
import weakref
from pathlib import Path

from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

from .api_client import HermesClient
from .progress_tracker import split_text
from .service import HermesService
from .state_store import StateStore

PLUGIN = "astrbot_plugin_hermes_api"


def data_dir():
    try:
        from astrbot.api.star import StarTools

        return Path(StarTools.get_data_dir(PLUGIN))
    except (ImportError, AttributeError, TypeError, RuntimeError, OSError):
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path

            return Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN
        except (ImportError, AttributeError):
            return Path.home() / ".astrbot" / "plugin_data" / PLUGIN


def sender(event):
    return str(event.get_sender_id() or "")


class ShortcutFilter(filter.CustomFilter):
    # AstrBot constructs filters before the Star instance is available.
    active = None

    def filter(self, event, cfg):
        service = self.active() if self.active else None
        if not service:
            return False
        match = service.match(event.unified_msg_origin, sender(event), event.message_str.strip())
        if not match:
            return False
        # Keep only the local number. AstrBot may log event extras.
        event.set_extra(PLUGIN, match[1][0].number if match[0] == "reply" else 0)
        return True


class HermesPlugin(Star):
    def __init__(self, context: Context, config):
        super().__init__(context)
        client = HermesClient(
            config.get("api_base_url", "http://127.0.0.1:8642"),
            config.get("api_key", ""),
            config.get("profile", "").strip(),
            config.get("request_timeout", 30),
        )
        scope = hashlib.sha256(client.base_url.encode()).hexdigest()
        store = StateStore(data_dir() / scope / "state.json")
        self.limit = max(1, config.get("max_reply_length", 1500))
        self.service = HermesService(client, store, self._send, config)
        ShortcutFilter.active = weakref.ref(self.service)

    async def _send(self, origin, text):
        for part in split_text(self.service.client.redact(text), self.limit):
            try:
                await self.context.send_message(origin, MessageChain().message(part))
            except Exception:
                # Platform errors can contain message bodies. Do not echo or log them.
                return

    @filter.custom_filter(ShortcutFilter, raise_error=False, priority=100)
    async def shortcut(self, event: AstrMessageEvent):
        origin = event.unified_msg_origin
        user = sender(event)
        match = self.service.match(origin, user, event.message_str.strip())
        if match:
            number = match[1][0].number if match[0] == "reply" else 0
            if event.get_extra(PLUGIN, number) != number:
                return
            event.stop_event()
            await self.service.handle(origin, user, *match)

    @filter.command_group("hermes")
    def hermes(self):
        """Hermes 会话与任务控制"""

    async def _command(self, event, name):
        user = sender(event)
        if self.service.authorized(user):
            event.stop_event()
            parts = event.message_str.strip().split(maxsplit=2)
            await self.service.handle(
                event.unified_msg_origin, user, name, parts[2] if len(parts) > 2 else ""
            )

    @hermes.command("help")
    async def cmd_help(self, event: AstrMessageEvent):
        await self._command(event, "help")

    @hermes.command("health")
    async def cmd_health(self, event: AstrMessageEvent):
        await self._command(event, "health")

    @hermes.command("new")
    async def cmd_new(self, event: AstrMessageEvent):
        await self._command(event, "new")

    @hermes.command("list")
    async def cmd_list(self, event: AstrMessageEvent):
        await self._command(event, "list")

    @hermes.command("sw")
    async def cmd_sw(self, event: AstrMessageEvent):
        await self._command(event, "sw")

    @hermes.command("del")
    async def cmd_del(self, event: AstrMessageEvent):
        await self._command(event, "del")

    @hermes.command("status")
    async def cmd_status(self, event: AstrMessageEvent):
        await self._command(event, "status")

    @hermes.command("abort")
    async def cmd_abort(self, event: AstrMessageEvent):
        await self._command(event, "abort")

    @hermes.command("steer")
    async def cmd_steer(self, event: AstrMessageEvent):
        await self._command(event, "steer")

    @hermes.command("history")
    async def cmd_history(self, event: AstrMessageEvent):
        await self._command(event, "history")

    async def terminate(self):
        await self.service.close()
