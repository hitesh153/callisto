import pytest

from config import Settings, check_startup_security


def test_relay_mode_needs_no_ai_keys(monkeypatch):
    s = Settings(_env_file=None, callisto_internal_key="k" * 40)
    assert s.pipeline_mode == "relay" and s.openai_api_key == "" and s.deepgram_api_key == ""
    check_startup_security(s)


@pytest.mark.parametrize("key", ["", "short", "change-me-callisto-internal-key", "default" + "x" * 40])
def test_weak_key_refused_off_loopback(key):
    with pytest.raises(RuntimeError, match="CALLISTO_INTERNAL_KEY"):
        check_startup_security(Settings(_env_file=None, callisto_internal_key=key, fastapi_host="0.0.0.0"))


def test_weak_key_allowed_on_loopback():
    check_startup_security(Settings(_env_file=None, callisto_internal_key="short", fastapi_host="127.0.0.1"))


def test_pipecat_mode_still_needs_its_keys():
    with pytest.raises(RuntimeError, match="pipecat"):
        check_startup_security(Settings(_env_file=None, callisto_internal_key="k" * 40, pipeline_mode="pipecat"))


def test_port_falls_back_to_the_platform_port(monkeypatch):
    monkeypatch.delenv("FASTAPI_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert Settings(_env_file=None).fastapi_port == 8765
    monkeypatch.setenv("PORT", "10000")
    assert Settings(_env_file=None).fastapi_port == 10000
    monkeypatch.setenv("FASTAPI_PORT", "8765")
    assert Settings(_env_file=None).fastapi_port == 8765      # explicit FASTAPI_PORT wins


def test_stub_meet_is_refused_in_prod():
    key = "k" * 40
    with pytest.raises(RuntimeError, match="STUB_MEET"):
        check_startup_security(Settings(_env_file=None, callisto_internal_key=key, stub_meet=True, environment="prod"))
    # Outside prod (the local Docker E2E binds 0.0.0.0 in the container) it is still allowed.
    check_startup_security(Settings(_env_file=None, callisto_internal_key=key, stub_meet=True, fastapi_host="0.0.0.0"))
    check_startup_security(Settings(_env_file=None, callisto_internal_key=key, environment="prod", fastapi_host="0.0.0.0"))
