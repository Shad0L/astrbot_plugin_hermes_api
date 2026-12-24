"""Opt-in network regression. Never print raw responses or credentials."""

import asyncio
import os
from contextlib import aclosing

import pytest

from ..api_client import TERMINAL, HermesClient

pytestmark = pytest.mark.integration


@pytest.fixture
async def client():
    if not all(os.environ.get(k) for k in ("HERMES_API_URL", "HERMES_API_KEY")):
        pytest.skip("Set HERMES_API_URL and HERMES_API_KEY")
    gateway = HermesClient(
        os.environ["HERMES_API_URL"], os.environ["HERMES_API_KEY"], os.getenv("HERMES_PROFILE", "")
    )
    try:
        yield gateway
    finally:
        await gateway.close()


async def test_gateway(client):
    await client.models()
    await client.list_sessions()
    sid = await client.create_session("AstrBot integration")
    try:
        await client.history(sid, 1)
        rid = await client.start_run(sid, "Reply with OK only. Do not call tools or change files.")

        async def consume():
            async with aclosing(client.events(rid)) as events:
                async for event in events:
                    name = event.get("event")
                    if name in TERMINAL:
                        return name

        try:
            terminal = await asyncio.wait_for(consume(), 120)
        except Exception:
            await client.stop(rid)
            raise
        assert terminal == "run.completed"
    finally:
        await client.delete_session(sid)
