"""Run progress with an injectable monotonic clock."""

import time


def split_text(text, limit):
    if limit < 1:
        raise ValueError("max_reply_length must be positive")
    start = 0
    while start < len(text):
        end = start + limit
        if end < len(text):
            boundary = text.rfind("\n", start, end)
            if boundary >= start:
                end = boundary + 1
        yield text[start:end]
        start = end


class ProgressTracker:
    def __init__(self, interval, heartbeat, enabled=True, now=None):
        self.interval = interval
        self.heartbeat = heartbeat
        self.enabled = enabled
        self.last_progress = self.last_activity = time.monotonic() if now is None else now
        self.steps = []
        self.deltas = []

    def feed(self, event, now=None):
        self.last_activity = time.monotonic() if now is None else now
        name = event.get("event")
        if name == "message.delta":
            self.deltas.append(event.get("delta") or "")
        elif self.enabled and name in {"tool.started", "tool.completed"}:
            tool = event.get("tool", "工具")
            if name == "tool.started":
                self.steps.append(f"开始 {tool} {str(event.get('preview') or '')[:160]}".strip())
            else:
                status = "失败" if event.get("error") else "完成"
                seconds = event.get("duration")
                duration = f" ({seconds}s)" if seconds is not None else ""
                self.steps.append(f"{status} {tool}{duration}")

    def _flush(self):
        text = "\n".join(self.steps)
        self.steps.clear()
        return text

    def tick(self, now=None, waiting=False):
        now = time.monotonic() if now is None else now
        if not self.enabled:
            return None
        if waiting:
            self.last_activity = now
            return None
        if self.steps and now - self.last_progress >= self.interval:
            self.last_progress = self.last_activity = now
            return self._flush()
        if self.heartbeat > 0 and now - self.last_activity >= self.heartbeat:
            self.last_activity = now
            return "Hermes 仍在运行…"
        return None

    def finish(self, event):
        name = event["event"]
        if event.get("interrupted") or name == "run.interrupted":
            status = "任务已中断"
        elif name == "run.cancelled":
            status = "任务已取消"
        elif name == "run.failed" or event.get("completed") is False:
            status = "任务未完成"
        else:
            status = "任务完成"
        tokens = (event.get("usage") or {}).get("total_tokens")
        if tokens is not None:
            status += f" · {tokens} tokens"
        output = event.get("output") or "".join(self.deltas)
        return "\n".join(filter(None, [self._flush(), str(output), status]))
