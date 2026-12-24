import asyncio
import json

import pytest

from state_store import StateStore


async def test_legacy_window_fields_after_reset(tmp_path):
    path = tmp_path / "state.json"
    store = StateStore(path)
    await store.add("o", "sid", "demo")

    def legacy(*, sessions, current, model, provider):
        return current, model, provider

    def raw():
        return json.loads(path.read_text(encoding="utf8"))["o"]

    assert legacy(**raw()) == ("sid", None, None)
    await store.set_model("o", "one", "p", "low")
    assert raw()["reasoning_effort"] == "low"
    await store.set_model("o", "two", "p")
    assert legacy(**raw()) == ("sid", "two", "p")
    await store.set_model("o", "one", "p", "medium")
    await store.set_model("o", None)
    assert legacy(**raw()) == ("sid", None, None)


async def test_model_migrates_per_window(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"o":{"sessions":[{"id":"s","title":"demo"}],"current":"s"}}')
    store = StateStore(path)
    old = await store.read("o")
    assert old.model is old.provider is old.reasoning_effort is None
    await store.set_model("o", "gemini", "google")
    loaded = await StateStore(path).read("o")
    assert (loaded.model, loaded.provider, loaded.current) == ("gemini", "google", "s")
    assert (await store.read("other")).model is None
    assert (await store.set_model("o", "second")).provider is None
    await store.set_model("o", None)
    assert await StateStore(path).read("o") == old


async def test_profile_and_origin_effort_isolation(tmp_path, monkeypatch):
    a, b = (StateStore(tmp_path / profile / "state.json") for profile in ("a", "b"))
    await asyncio.gather(
        a.set_model("o", "a1", "p", "low"),
        a.set_model("other", "a2", "q", "medium"),
        b.set_model("o", "b1", "r", "high"),
    )

    async def values(store, origin):
        w = await StateStore(store.path).read(origin)
        return w.model, w.provider, w.reasoning_effort

    assert await values(a, "o") == ("a1", "p", "low")
    writes = []
    write = a._write

    def capture(data):
        writes.append(data["o"])
        write(data)

    monkeypatch.setattr(a, "_write", capture)
    await a.set_model("o", None)
    assert len(writes) == 1
    assert await values(a, "o") == (None, None, None)
    assert await values(a, "other") == ("a2", "q", "medium")
    assert await values(b, "o") == ("b1", "r", "high")


async def test_scoped_atomic_state(tmp_path):
    path = tmp_path / "data" / "state.json"
    store = StateStore(path)
    await store.add("o", "one", "一")
    await store.add("o", "two", "二")
    await asyncio.gather(*(store.add(str(i), str(i), "test") for i in range(8)))
    await store.switch("o", 1)
    loaded = StateStore(path)
    assert (await loaded.read("o")).current == "one"
    assert (await loaded.read("2")).current == "2"
    assert (await loaded.read("other")).sessions == []
    with pytest.raises(ValueError):
        await loaded.switch("o", 0)
    await loaded.remove("o", 1)
    assert (await loaded.read("o")).current == "two"
    assert list(path.parent.iterdir()) == [path]


async def test_failed_replace(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    s = StateStore(path)
    await s.add("o", "s", "title")

    def fail(*args):
        raise OSError

    monkeypatch.setattr("state_store.os.replace", fail)
    with pytest.raises(OSError):
        await s.remove("o", 1)
    assert (await s.read("o")).current == "s"
    assert list(tmp_path.iterdir()) == [path]
