"""Status callbacks: every status change is posted in order with the secret,
terminal states are sticky, and `ended` survives a cancelled run task."""
import asyncio
import json

import httpx
import pytest

import session_manager as smod
from session_manager import BotSession, SessionManager


@pytest.fixture
def posts(monkeypatch):
    seen = []

    def handler(request: httpx.Request):
        seen.append((request.url.path, request.headers.get("x-callisto-secret"), json.loads(request.content)))
        return httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(smod.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


def make(**kw):
    return BotSession(session_id="s1", meeting_url="https://meet.google.com/abc-defg-hij", persona_name="Ava",
                      system_prompt=None, context=None, callback_url="http://cb/meetings/callbacks/callisto",
                      callback_secret="sek", **kw)


async def test_posts_each_status_in_order_with_secret(posts):
    s = make()
    for st in ("joining", "waiting_admission", "in_meeting", "leaving", "leaving", "ended"):
        s.update_status(st)
    s.update_status("in_meeting")  # after a terminal state: ignored
    await s.flush_callbacks()
    assert [p[2]["status"] for p in posts] == ["joining", "waiting_admission", "in_meeting", "leaving", "ended"]
    assert all(p[1] == "sek" and p[2]["session_id"] == "s1" for p in posts)


async def test_error_carries_message_and_is_terminal(posts):
    s = make()
    s.update_status("joining")
    await s.set_error("The host did not admit the bot in time")
    s.update_status("ended")
    await s.flush_callbacks()
    assert [p[2]["status"] for p in posts] == ["joining", "error"]
    assert posts[-1][2]["error_message"] == "The host did not admit the bot in time"


async def test_terminate_cancelled_run_still_reports_ended(posts):
    sm = SessionManager(max_sessions=1)
    s = await sm.create_session(meeting_url="https://meet.google.com/abc-defg-hij", persona_name="Ava",
                                callback_url="http://cb/x", callback_secret="sek")

    async def stuck():
        s.update_status("in_meeting")
        await asyncio.sleep(3600)  # ignores stop_event

    s.task = asyncio.create_task(stuck())
    await asyncio.sleep(0)
    orig = asyncio.wait_for

    async def fast_wait_for(aw, timeout):  # keep the 10s grace short in tests
        return await orig(aw, min(timeout, 0.2))

    smod.asyncio.wait_for = fast_wait_for
    try:
        assert await sm.terminate_session(s.session_id)
    finally:
        smod.asyncio.wait_for = orig
    assert [p[2]["status"] for p in posts] == ["in_meeting", "leaving", "ended"]


async def test_no_callback_url_means_no_posts(posts):
    s = BotSession(session_id="s2", meeting_url="u", persona_name="p", system_prompt=None, context=None)
    s.update_status("in_meeting")
    await s.flush_callbacks()
    assert posts == []
