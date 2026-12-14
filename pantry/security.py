"""Authentication and permissions.

* Authentication: every request to /mcp (and /api/) must carry an API key, either as
  "Authorization: Bearer <key>" or "X-API-Key: <key>". Otherwise -> 401.
* Roles (permission checks):
    owner  - full access (add items, mark used/wasted)
    viewer - read-only (view pantry, get recipe suggestions)
* Rate limiting: each key may make a limited number of requests per minute.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
from collections import deque
from typing import Any, Mapping

log = logging.getLogger("pantry.security")

OWNER = "owner"
VIEWER = "viewer"


class PermissionDenied(PermissionError):
    pass


class KeyRing:
    def __init__(self, owner_key: str, viewer_key: str = ""):
        self._keys = [(owner_key, OWNER)]
        if viewer_key:
            self._keys.append((viewer_key, VIEWER))

    def role_for(self, token: str | None) -> str | None:
        if not token:
            return None
        found = None
        for key, role in self._keys:
            # compare_digest takes the same time whether or not the key matches,
            # so attackers can't guess a key from response timings.
            if hmac.compare_digest(token.encode(), key.encode()):
                found = role
        return found


def extract_token(headers: Mapping[str, str]) -> str | None:
    auth = headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip() or None
    return headers.get("x-api-key", "").strip() or None


def require_role(role: str | None, needed: str) -> None:
    if needed == OWNER and role != OWNER:
        raise PermissionDenied(
            "Permission denied: this API key is read-only (viewer). "
            "Use the owner key to change the pantry."
        )


class ApiKeyMiddleware:
    """ASGI middleware that guards the MCP endpoint."""

    def __init__(self, app, keyring: KeyRing, protected_prefixes: tuple[str, ...] = ("/mcp", "/api/"),
                 rate_limit_per_minute: int = 120):
        self.app = app
        self.keyring = keyring
        self.protected_prefixes = protected_prefixes
        self.rate_limit = rate_limit_per_minute
        self._hits: dict[str, deque[float]] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self._is_protected(scope["path"]):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        token = extract_token(headers)
        role = self.keyring.role_for(token)
        if role is None:
            reason = _rejection_reason(token)
            client = scope.get("client") or ("?", 0)
            log.warning("Rejected request from %s: %s", client[0], reason)
            # No WWW-Authenticate header on purpose: it would make clients such as
            # VS Code start an OAuth sign-in flow, but this server uses API keys.
            await _json_response(send, 401, {
                "error": "unauthorized",
                "message": f"{reason} Send 'Authorization: Bearer <PANTRY_OWNER_KEY>'.",
            })
            return

        if not self._allow(role):
            await _json_response(send, 429, {
                "error": "rate_limited",
                "message": f"Too many requests. Limit is {self.rate_limit} per minute.",
            }, extra_headers=[(b"retry-after", b"60")])
            return

        await self.app(scope, receive, send)

    def _is_protected(self, path: str) -> bool:
        """'/mcp' protects /mcp and /mcp/... but not e.g. /mcp-client.js."""
        for prefix in self.protected_prefixes:
            base = prefix.rstrip("/")
            if path == base or path.startswith(base + "/"):
                return True
        return False

    def _allow(self, bucket: str) -> bool:
        now = time.monotonic()
        hits = self._hits.setdefault(bucket, deque())
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= self.rate_limit:
            return False
        hits.append(now)
        return True


def _rejection_reason(token: str | None) -> str:
    """Explain a rejected key without ever revealing the key itself."""
    if not token:
        return "No API key was sent."
    if "=" in token or token.lower().startswith(("pantry_", "bearer")):
        return "The API key looks malformed: paste only the value after '=' in .env."
    return f"The API key is not valid ({len(token)} characters received)."


async def _json_response(send, status: int, body: dict[str, Any], extra_headers=()) -> None:
    payload = json.dumps(body).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            *extra_headers,
        ],
    })
    await send({"type": "http.response.body", "body": payload})
