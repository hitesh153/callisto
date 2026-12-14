import json

from browser.playwright_driver import load_google_cookies


def test_no_file_means_guest(tmp_path):
    assert load_google_cookies(str(tmp_path / "missing.json")) == []
    assert load_google_cookies("") == []


def test_keeps_only_google_cookies(tmp_path):
    p = tmp_path / "state.json"
    p.write_text(json.dumps({"cookies": [
        {"name": "SID", "value": "x", "domain": ".google.com", "path": "/"},
        {"name": "other", "value": "y", "domain": ".example.com", "path": "/"},
    ], "origins": []}))
    assert [c["name"] for c in load_google_cookies(str(p))] == ["SID"]


def test_bad_file_falls_back_to_guest(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{not json")
    assert load_google_cookies(str(p)) == []
