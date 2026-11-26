import pytest

from meet_url import InvalidMeetingUrl, canonical_meet_url


@pytest.mark.parametrize("url,expected", [
    ("https://meet.google.com/abc-defg-hij", "https://meet.google.com/abc-defg-hij"),
    ("https://meet.google.com/ABC-defg-hij/", "https://meet.google.com/abc-defg-hij"),
    ("https://meet.google.com/abc-defg-hij?authuser=0&pli=1#x", "https://meet.google.com/abc-defg-hij"),
    ("  https://meet.google.com/abc-defg-hij ", "https://meet.google.com/abc-defg-hij"),
])
def test_valid_links_are_rebuilt_from_the_code(url, expected):
    assert canonical_meet_url(url) == expected


@pytest.mark.parametrize("url", [
    "http://meet.google.com/abc-defg-hij",
    "https://meet.google.com.evil.com/abc-defg-hij",
    "https://evil.com/meet.google.com/abc-defg-hij",
    "https://user@meet.google.com/abc-defg-hij",
    "https://meet.google.com:8443/abc-defg-hij",
    "https://meet.google.com/abc-defg-hij/extra",
    "https://meet.google.com/lookup/abcdef",
    "https://meet.google.com/",
    "javascript:alert(1)",
    "file:///etc/passwd",
    "https://127.0.0.1/abc-defg-hij",
    "https://meet.google.com/abc-defg-hij\nhttps://evil.com",
    "",
])
def test_everything_else_is_rejected(url):
    with pytest.raises(InvalidMeetingUrl):
        canonical_meet_url(url)
