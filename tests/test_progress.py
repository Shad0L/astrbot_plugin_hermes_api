from ..progress_tracker import ProgressTracker, split_text


def test_tools_heartbeat_and_final():
    t = ProgressTracker(5, 10, now=0)
    t.feed({"event": "tool.started", "tool": "read", "preview": "file", "tool_call_id": "a"}, 1)
    t.feed({"event": "tool.completed", "tool": "read", "duration": 2, "tool_call_id": "a"}, 3)
    assert not t.tick(4)
    assert "read" in t.tick(5)
    assert not t.tick(11)
    assert not t.tick(16, waiting=True)
    assert not t.tick(18)
    assert "运行" in t.tick(27)
    t.feed({"event": "message.delta", "delta": "out"}, 28)
    assert not t.tick(34)
    result = t.finish({"event": "run.completed", "usage": {"total_tokens": 8}})
    assert "out" in result and "8" in result
    assert "中断" in t.finish({"event": "run.completed", "interrupted": True})


def test_split():
    text = "abc\ndef\n123456789"
    parts = list(split_text(text, 6))
    assert parts[0] == "abc\n" and "".join(parts) == text and max(map(len, parts)) <= 6


def test_progress_disabled():
    t = ProgressTracker(1, 2, enabled=False, now=0)
    t.feed({"event": "tool.started", "tool": "x"}, 0)
    assert not t.tick(10)
    assert "ok" in t.finish({"event": "run.completed", "output": "ok"})
