"""End-to-end tests: a real MCP client talks to the real server over HTTP."""

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest

from conftest import OWNER_KEY, TEST_URL, VIEWER_KEY, mcp_session

pytestmark = pytest.mark.usefixtures("server")


def run(coro):
    return asyncio.run(coro)


async def call(key, tool, args=None):
    async with mcp_session(key) as session:
        return await session.call_tool(tool, args or {})


def error_text(result) -> str:
    assert result.isError, "expected the tool call to fail"
    return result.content[0].text


# ---------- authentication & transport security ----------

@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong-key"}, {"X-API-Key": ""}])
def test_requests_without_valid_key_get_401(headers):
    response = httpx.post(TEST_URL, json={}, headers=headers)
    assert response.status_code == 401


def test_foreign_website_origin_is_blocked():
    response = httpx.post(
        TEST_URL,
        headers={"Authorization": f"Bearer {OWNER_KEY}", "Origin": "https://evil.example",
                 "Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert response.status_code == 403


# ---------- website ----------

BASE = TEST_URL.removesuffix("/mcp")


@pytest.mark.parametrize("path,content_type", [
    ("/", "text/html"), ("/styles.css", "text/css"),
    ("/app.js", "text/javascript"), ("/mcp-client.js", "text/javascript"),
])
def test_website_files_are_public_with_security_headers(path, content_type):
    response = httpx.get(BASE + path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_whoami_reports_role_and_needs_key():
    assert httpx.get(BASE + "/api/whoami").status_code == 401
    owner = httpx.get(BASE + "/api/whoami", headers={"Authorization": f"Bearer {OWNER_KEY}"})
    viewer = httpx.get(BASE + "/api/whoami", headers={"X-API-Key": VIEWER_KEY})
    assert owner.json() == {"role": "owner"}
    assert viewer.json() == {"role": "viewer"}


# ---------- discovery ----------

def test_lists_tools_resources_and_prompt():
    async def scenario():
        async with mcp_session(VIEWER_KEY) as s:
            tools = {t.name: t for t in (await s.list_tools()).tools}
            resources = {str(r.uri) for r in (await s.list_resources()).resources}
            prompts = {p.name for p in (await s.list_prompts()).prompts}
            return tools, resources, prompts

    tools, resources, prompts = run(scenario())
    assert set(tools) == {"add_pantry_items", "get_pantry", "use_item", "suggest_recipes"}
    for tool in tools.values():  # every tool is linked to the UI resource
        assert tool.meta["ui"]["resourceUri"] == "ui://pantry-rescue/dashboard.html"
    schema = tools["add_pantry_items"].inputSchema
    assert schema["properties"]["items"]["maxItems"] == 20
    assert tools["get_pantry"].annotations.readOnlyHint is True
    assert resources == {"ui://pantry-rescue/dashboard.html", "pantry://inventory", "pantry://impact"}
    assert prompts == {"rescue_meal_plan"}


def test_ui_resource_is_an_mcp_app_with_inlined_library():
    async def scenario():
        async with mcp_session(VIEWER_KEY) as s:
            return await s.read_resource("ui://pantry-rescue/dashboard.html")

    content = run(scenario()).contents[0]
    assert content.mimeType == "text/html;profile=mcp-app"
    assert "globalThis.McpExtApps" in content.text
    assert "<!-- EXT_APPS_BUNDLE -->" not in content.text
    assert content.meta["ui"]["csp"]["resourceDomains"] == ["https://www.themealdb.com"]


def test_prompt_mentions_tools():
    async def scenario():
        async with mcp_session(VIEWER_KEY) as s:
            return await s.get_prompt("rescue_meal_plan", {"days": "5"})

    text = run(scenario()).messages[0].content.text
    assert "5 days" in text and "get_pantry" in text and "suggest_recipes" in text


# ---------- tools: happy paths ----------

def test_add_view_and_close_items():
    soon = (date.today() + timedelta(days=1)).isoformat()
    added = run(call(OWNER_KEY, "add_pantry_items", {"items": [
        {"name": "  Spinach ", "quantity": "200 g", "expires_on": soon},
        {"name": "eggs", "expires_in_days": 10},
        {"name": "paneer"},
    ]}))
    assert not added.isError
    data = added.structuredContent
    by_name = {item["name"]: item for item in data["added"]}
    assert set(by_name) == {"Spinach", "eggs", "paneer"}  # whitespace cleaned
    assert by_name["Spinach"]["freshness"] == "expiring_soon"
    assert by_name["eggs"]["days_left"] == 10
    assert by_name["paneer"]["expiry_estimated"] is True

    used = run(call(OWNER_KEY, "use_item", {"item_id": by_name["Spinach"]["id"], "outcome": "used"}))
    assert "rescued" in used.structuredContent["message"]
    assert used.structuredContent["impact"]["used"] >= 1

    again = run(call(OWNER_KEY, "use_item", {"item_id": by_name["Spinach"]["id"], "outcome": "wasted"}))
    assert "already marked as used" in error_text(again)

    pantry = run(call(VIEWER_KEY, "get_pantry")).structuredContent
    names = [item["name"] for item in pantry["items"]]
    assert "Spinach" not in names and "eggs" in names


def test_inventory_resource_matches_pantry():
    async def scenario():
        async with mcp_session(VIEWER_KEY) as s:
            return json.loads((await s.read_resource("pantry://inventory")).contents[0].text)

    inventory = run(scenario())
    assert inventory["summary"]["total"] == len(inventory["items"])


# ---------- permissions ----------

@pytest.mark.parametrize("tool,args", [
    ("add_pantry_items", {"items": [{"name": "milk"}]}),
    ("use_item", {"item_id": 1, "outcome": "used"}),
])
def test_viewer_cannot_change_anything(tool, args):
    assert "Permission denied" in error_text(run(call(VIEWER_KEY, tool, args)))


# ---------- input validation ----------

@pytest.mark.parametrize("items,expected", [
    ([{"name": ""}], "at least 1 character"),
    ([{"name": "1234"}], "at least one letter"),
    ([{"name": "milk", "expires_on": "31/12/2026"}], "date"),
    ([{"name": "milk", "expires_on": "2026-12-20", "expires_in_days": 3}], "not both"),
    ([{"name": "milk", "expires_in_days": -1}], "greater than or equal to 0"),
    ([{"name": "milk", "expires_on": "2099-01-01"}], "10 years"),
    ([{"name": "milk", "colour": "white"}], "Extra inputs"),
    ([{"name": "x" * 61}], "at most 60 characters"),
    ([], "at least 1 item"),
    ([{"name": f"item {i}"} for i in range(21)], "at most 20 items"),
])
def test_invalid_items_are_rejected(items, expected):
    result = run(call(OWNER_KEY, "add_pantry_items", {"items": items}))
    assert expected in error_text(result)


@pytest.mark.parametrize("args,expected", [
    ({"item_id": 0, "outcome": "used"}, "greater than or equal to 1"),
    ({"item_id": 99999, "outcome": "used"}, "No pantry item with id 99999"),
    ({"item_id": 1, "outcome": "eaten"}, "'used' or 'wasted'"),
])
def test_invalid_use_item(args, expected):
    assert expected in error_text(run(call(OWNER_KEY, "use_item", args)))


def test_suggest_recipes_limit_validated():
    assert "less than or equal to 8" in error_text(run(call(OWNER_KEY, "suggest_recipes", {"limit": 50})))


# ---------- external API (needs internet) ----------

def test_suggest_recipes_live_from_themealdb():
    try:
        httpx.get("https://www.themealdb.com/api/json/v1/1/categories.php", timeout=5)
    except httpx.HTTPError:
        pytest.skip("No internet connection to TheMealDB")
    run(call(OWNER_KEY, "add_pantry_items", {"items": [
        {"name": "chicken", "expires_in_days": 0}, {"name": "rice", "expires_in_days": 30},
    ]}))
    result = run(call(VIEWER_KEY, "suggest_recipes", {"limit": 3}))
    assert not result.isError, result.content
    recipes = result.structuredContent["recipes"]
    assert 1 <= len(recipes) <= 3
    assert all(r["uses"] and r["url"].startswith("https://www.themealdb.com/meal/") for r in recipes)
    assert any(u["name"] == "chicken" for u in recipes[0]["uses"])  # most urgent item used first
