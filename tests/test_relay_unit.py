from array import array

from pipeline.livekit_relay import pacat_cmd, parec_cmd, rms_int16
from pipeline.relay_session import stub_url_for


def test_rms():
    assert rms_int16(b"") == 0.0
    assert rms_int16(array("h", [0] * 100).tobytes()) == 0.0
    assert abs(rms_int16(array("h", [1000, -1000] * 50).tobytes()) - 1000) < 1e-6


def test_pulse_commands_always_name_the_device():
    assert "--device=callisto_input.monitor" in parec_cmd("callisto_input.monitor", 48000)
    assert "--device=callisto_output" in pacat_cmd("callisto_output", 48000)
    assert "--rate=48000" in pacat_cmd("callisto_output", 48000)


def test_stub_url_uses_only_the_validated_code():
    assert stub_url_for("https://meet.google.com/abc-defg-hij?x=1", 8765) == \
        "http://127.0.0.1:8765/stub/meet.html?code=abc-defg-hij"
