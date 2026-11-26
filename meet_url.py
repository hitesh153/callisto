"""
Callisto — Google Meet URL validation.

Only `https://meet.google.com/<abc-defg-hij>` is accepted, parsed by
component (no userinfo, port, other host, or extra path), and the URL Chrome
is sent to is rebuilt from the code alone (query and fragment dropped). This
keeps the browser from being driven to arbitrary URLs (SSRF).
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlsplit

MEET_CODE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")


class InvalidMeetingUrl(ValueError):
    pass


def meet_code(url: str) -> str:
    """Return the meeting code, or raise InvalidMeetingUrl."""
    raw = (url or "").strip()
    if len(raw) > 200 or any(c.isspace() or ord(c) < 32 for c in raw):
        raise InvalidMeetingUrl("not a Google Meet link")
    try:
        parts = urlsplit(raw)
        port: Optional[int] = parts.port
    except ValueError as e:
        raise InvalidMeetingUrl("not a Google Meet link") from e
    if parts.scheme != "https" or parts.username or parts.password or port is not None:
        raise InvalidMeetingUrl("only https://meet.google.com/<code> links are supported")
    if (parts.hostname or "") != "meet.google.com" or parts.netloc.lower() != "meet.google.com":
        raise InvalidMeetingUrl("only https://meet.google.com/<code> links are supported")
    path = parts.path.rstrip("/")
    code = path[1:].lower() if path.startswith("/") else ""
    if not MEET_CODE.fullmatch(code):
        raise InvalidMeetingUrl("the link must be https://meet.google.com/abc-defg-hij")
    return code


def canonical_meet_url(url: str) -> str:
    return f"https://meet.google.com/{meet_code(url)}"
