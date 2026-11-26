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
