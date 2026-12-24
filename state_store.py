"""Small, single-process, per-gateway registry of plugin-owned sessions."""

import asyncio
import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Window:
    sessions: list[dict[str, str]] = field(default_factory=list)
    current: str | None = None
    model: str | None = None
    provider: str | None = None
    reasoning_effort: str | None = None

    def at(self, index):
        if not 1 <= index <= len(self.sessions):
            raise ValueError("会话序号无效")
        return self.sessions[index - 1]


class StateStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _write(self, data):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        tmp = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf8", dir=self.path.parent, delete=False
        )
        try:
            with tmp:
                json.dump(data, tmp, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def _transaction(self, origin, edit=None):
        # The worker keeps the lock even if the awaiting coroutine is cancelled.
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf8"))
            except FileNotFoundError:
                data = {}
            window = Window(**data.get(origin, {}))
            if window.current is not None and not any(
                s["id"] == window.current for s in window.sessions
            ):
                raise ValueError("无效的当前会话")
            if edit:
                edit(window)
                data[origin] = asdict(window)
                # Older Window constructors reject unknown keys, even when null.
                if window.reasoning_effort is None:
                    data[origin].pop("reasoning_effort")
                self._write(data)
            return window

    async def read(self, origin):
        return await asyncio.to_thread(self._transaction, origin)

    async def set_model(
        self,
        origin,
        model: str | None,
        provider: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Window:
        def edit(w):
            w.model = model
            w.provider = provider if model else None
            w.reasoning_effort = reasoning_effort if model else None

        return await asyncio.to_thread(self._transaction, origin, edit)

    async def add(self, origin, sid, title):
        def edit(w):
            w.sessions.append({"id": sid, "title": title})
            w.current = sid

        return await asyncio.to_thread(self._transaction, origin, edit)

    async def switch(self, origin, index):
        def edit(w):
            w.current = w.at(index)["id"]

        return await asyncio.to_thread(self._transaction, origin, edit)

    async def remove(self, origin, index):
        def edit(w):
            session = w.at(index)
            w.sessions.remove(session)
            if session["id"] == w.current:
                w.current = w.sessions[-1]["id"] if w.sessions else None

        return await asyncio.to_thread(self._transaction, origin, edit)
