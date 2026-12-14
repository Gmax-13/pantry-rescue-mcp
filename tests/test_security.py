"""Unit tests for API key authentication, roles and rate limiting."""

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from pantry.security import (
    OWNER,
    VIEWER,
    ApiKeyMiddleware,
    KeyRing,
    PermissionDenied,
    extract_token,
    require_role,
)

OWNER_KEY = "owner-key-0123456789abcdef"
VIEWER_KEY = "viewer-key-0123456789abcdef"


def test_keyring_roles():
    keys = KeyRing(OWNER_KEY, VIEWER_KEY)
    assert keys.role_for(OWNER_KEY) == OWNER
    assert keys.role_for(VIEWER_KEY) == VIEWER
    assert keys.role_for("wrong") is None
    assert keys.role_for("") is None
    assert keys.role_for(None) is None


def test_viewer_key_optional():
    assert KeyRing(OWNER_KEY).role_for(VIEWER_KEY) is None


@pytest.mark.parametrize("headers,expected", [
    ({"authorization": "Bearer abc"}, "abc"),
    ({"authorization": "bearer abc"}, "abc"),
    ({"x-api-key": "abc"}, "abc"),
    ({"authorization": "Basic abc"}, None),
    ({}, None),
])
def test_extract_token(headers, expected):
    assert extract_token(headers) == expected


def test_require_role():
    require_role(OWNER, OWNER)
    require_role(VIEWER, VIEWER)
    with pytest.raises(PermissionDenied):
        require_role(VIEWER, OWNER)
    with pytest.raises(PermissionDenied):
        require_role(None, OWNER)


def make_client(limit=100):
    inner = Starlette(routes=[
        Route("/mcp", lambda r: PlainTextResponse("mcp ok"), methods=["GET", "POST"]),
        Route("/health", lambda r: PlainTextResponse("healthy")),
    ])
    return TestClient(ApiKeyMiddleware(inner, KeyRing(OWNER_KEY, VIEWER_KEY), rate_limit_per_minute=limit))


def test_middleware_rejects_missing_and_wrong_keys():
    client = make_client()
    for headers, reason in (
        ({}, "No API key was sent"),
        ({"Authorization": "Bearer nope"}, "not valid (4 characters"),
        ({"Authorization": f"Bearer PANTRY_OWNER_KEY={OWNER_KEY}"}, "malformed"),
    ):
        response = client.post("/mcp", headers=headers)
        assert response.status_code == 401
        assert response.json()["error"] == "unauthorized"
        assert reason in response.json()["message"]
        assert OWNER_KEY not in response.text  # never echo secrets
        # No OAuth challenge: clients must not start an OAuth sign-in flow.
        assert "www-authenticate" not in response.headers


def test_middleware_accepts_valid_keys():
    client = make_client()
    assert client.post("/mcp", headers={"Authorization": f"Bearer {OWNER_KEY}"}).text == "mcp ok"
    assert client.post("/mcp", headers={"X-API-Key": VIEWER_KEY}).text == "mcp ok"


def test_public_route_needs_no_key():
    assert make_client().get("/health").text == "healthy"


@pytest.mark.parametrize("path,protected", [
    ("/mcp", True), ("/mcp/", True), ("/mcp/.well-known/x", True), ("/api/whoami", True),
    ("/mcp-client.js", False), ("/apis", False), ("/", False), ("/health", False),
])
def test_protected_paths(path, protected):
    middleware = ApiKeyMiddleware(None, KeyRing(OWNER_KEY))
    assert middleware._is_protected(path) is protected


def test_rate_limit():
    client = make_client(limit=3)
    headers = {"Authorization": f"Bearer {OWNER_KEY}"}
    assert [client.post("/mcp", headers=headers).status_code for _ in range(4)] == [200, 200, 200, 429]
