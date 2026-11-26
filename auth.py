"""
Callisto — internal-key auth for every route except /health.

The platform backend sends `X-Internal-Key: <CALLISTO_INTERNAL_KEY>`. The
WebSocket route accepts the same header or a `key` query parameter.
"""
from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header, HTTPException, WebSocket, status

from config import get_settings


def key_ok(candidate: Optional[str]) -> bool:
    expected = get_settings().callisto_internal_key or ""
    return bool(candidate) and bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


async def require_internal_key(x_internal_key: Optional[str] = Header(None, alias="X-Internal-Key")) -> None:
    if not key_ok(x_internal_key):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid internal key")


def websocket_key_ok(websocket: WebSocket) -> bool:
    return key_ok(websocket.headers.get("x-internal-key") or websocket.query_params.get("key"))
