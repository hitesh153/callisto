"""HTTP contract: auth on every route but /health, URL validation, relay
fields, and that relay mode never imports Pipecat or PyAudio."""
import asyncio
import sys

import pytest
from fastapi.testclient import TestClient

KEY = "k" * 40
URL = "https://meet.google.com/abc-defg-hij"


@pytest.fixture
def client(monkeypatch):
    import main
    import routers.bot_router as br

    started = []

    async def fake_runner(session):
        started.append(session)
        session.update_status("in_meeting")
        await session.stop_event.wait()
        session.update_status("ended")

    monkeypatch.setattr(br, "_runner", lambda mode: fake_runner)
    with TestClient(main.app) as c:
        c.started = started
        yield c


def H(key=KEY):
    return {"X-Internal-Key": key}


def body(**kw):
    b = {"meeting_url": URL, "livekit_url": "wss://x.livekit.cloud", "livekit_token": "tok",
         "callback_url": "http://host.docker.internal:8000/cb", "callback_secret": "s", "persona_name": "Ava"}
    b.update(kw)
    return b


def test_health_is_open_and_reports_mode(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["pipeline_mode"] == "relay"


@pytest.mark.parametrize("method,path", [
    ("post", "/join"), ("post", "/leave"), ("get", "/status/abc"), ("get", "/sessions"),
    ("post", "/sessions/abc/mute"), ("post", "/sessions/abc/unmute"),
])
def test_every_route_needs_the_key(client, method, path):
    for headers in ({}, H("wrong")):
        r = getattr(client, method)(path, headers=headers, **({"json": body()} if method == "post" else {}))
        assert r.status_code == 401, (path, r.status_code)


def test_websocket_needs_the_key(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/transcript/abc") as ws:
            ws.receive_text()


def test_no_open_docs_or_schema_by_default(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_no_open_ui_and_no_cors_by_default(client):
    assert client.get("/ui/").status_code == 404 and client.get("/").status_code == 404
    r = client.options("/join", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") is None


@pytest.mark.parametrize("url", ["https://evil.com/abc-defg-hij", "http://meet.google.com/abc-defg-hij",
                                 "https://meet.google.com/lookup/x"])
def test_join_rejects_non_meet_urls(client, url):
    r = client.post("/join", headers=H(), json=body(meeting_url=url))
    assert r.status_code == 422 and not client.started


def test_join_requires_livekit_in_relay_mode(client):
    r = client.post("/join", headers=H(), json=body(livekit_token=None))
    assert r.status_code == 422


def test_join_status_leave_lifecycle(client):
    r = client.post("/join", headers=H(), json=body(meeting_url=URL + "?authuser=0"))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    for _ in range(50):
        if client.get(f"/status/{sid}", headers=H()).json()["status"] == "in_meeting":
            break
    s = client.started[0]
    assert s.meeting_url == URL and s.persona_name == "Ava" and s.guest is True
    assert s.livekit_token == "tok" and s.callback_secret == "s"

    st = client.get(f"/status/{sid}", headers=H()).json()
    assert st["status"] == "in_meeting"
    assert "livekit_token" not in st and "callback_secret" not in st

    # one session at a time
    assert client.post("/join", headers=H(), json=body()).status_code == 429

    assert client.post("/leave", headers=H(), json={"session_id": sid}).status_code == 200
    assert client.get(f"/status/{sid}", headers=H()).json()["status"] == "ended"
    assert client.post("/leave", headers=H(), json={"session_id": "nope"}).status_code == 404


def test_relay_mode_imports_no_pipecat_or_pyaudio(client):
    client.post("/join", headers=H(), json=body())
    import pipeline.relay_session  # noqa: F401  (the real relay runner)

    assert "pipecat" not in sys.modules and "pyaudio" not in sys.modules


def test_health_rechecks_audio_and_is_degraded_without_it(client, monkeypatch):
    import main
    state = {"ok": False}
    monkeypatch.setattr(main, "audio_devices_ok", lambda settings: state["ok"])
    main.app.state.audio_checked_at = 0.0
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "degraded" and r.json()["audio_devices"] == "not_found"
    state["ok"] = True                       # PulseAudio came up after boot
    main.app.state.audio_checked_at = 0.0    # past the short cache
    r = client.get("/health")
    assert r.json()["status"] == "ok" and r.json()["audio_devices"] == "found"
