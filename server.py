"""Pantry Rescue MCP server.

Transport: Streamable HTTP at http://127.0.0.1:8790/mcp (protected by an API key).

  Tools      add_pantry_items, get_pantry, use_item, suggest_recipes
  Resources  ui://pantry-rescue/dashboard.html  (MCP Apps UI)
             pantry://inventory, pantry://impact (JSON data)
  Prompt     rescue_meal_plan
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta
from typing import Annotated, Any, Literal

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from pantry.config import BASE_DIR, create_env_file, get_settings, load_dotenv
from pantry.db import ItemNotFound, PantryDB
from pantry.recipes import MealDB, RecipeServiceError, suggest_recipes as find_recipes
from pantry.security import (
    OWNER,
    ApiKeyMiddleware,
    KeyRing,
    extract_token,
    require_role,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")
log = logging.getLogger("pantry")

# ------------------------------------------------------------
# Setup
# ------------------------------------------------------------

# First run only: generate random API keys (skipped if keys come from the environment).
ENV_CREATED = False if os.environ.get("PANTRY_OWNER_KEY") else create_env_file()
load_dotenv()
settings = get_settings()

db = PantryDB(settings.db_path)
mealdb = MealDB(settings.mealdb_base_url)
keyring = KeyRing(settings.owner_key, settings.viewer_key)

UI_URI = "ui://pantry-rescue/dashboard.html"
UI_MIME = "text/html;profile=mcp-app"
UI_DIR = BASE_DIR / "ui"
# Links each tool to the UI. "ui/resourceUri" is the older spelling some hosts still read.
UI_LINK = {"ui": {"resourceUri": UI_URI}, "ui/resourceUri": UI_URI}

mcp = FastMCP(
    "Pantry Rescue",
    instructions=(
        "Pantry Rescue tracks the user's food and its expiry dates to reduce food waste. "
        "When the user says they bought or have food, call add_pantry_items. If they give a "
        "relative expiry ('good for 3 days') use expires_in_days; if they don't know, leave "
        "the expiry empty and the server estimates it. To see what is expiring, call get_pantry. "
        "For meal ideas, call suggest_recipes: it ranks recipes by how much soon-to-expire food "
        "they use. When food is eaten or thrown away, call use_item with 'used' or 'wasted'. "
        "Never suggest eating items whose freshness is 'expired'."
    ),
    host=settings.host,
    port=settings.port,
    streamable_http_path="/mcp",
)


def caller_role(ctx: Context) -> str | None:
    """Role of the API key that sent this request (owner/viewer)."""
    request = ctx.request_context.request
    if request is None:  # in-process call, no HTTP involved
        return OWNER
    return keyring.role_for(extract_token(request.headers))


def pantry_view(today: date) -> dict[str, Any]:
    """Current pantry + impact numbers; included in every tool result for the UI."""
    items = db.active_items(today)
    summary = {"total": len(items), "expired": 0, "use_today": 0, "expiring_soon": 0, "fresh": 0}
    for item in items:
        summary[item["freshness"]] += 1
    return {"today": today.isoformat(), "items": items, "summary": summary, "impact": db.impact()}


# ------------------------------------------------------------
# Input schemas (validated by pydantic before a tool runs)
# ------------------------------------------------------------

class NewItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60, description="Food item, e.g. 'spinach' or 'eggs'.")
    quantity: str = Field("", max_length=30, description="Optional amount, e.g. '500 g' or '6'.")
    expires_on: date | None = Field(
        None, description="Expiry date (YYYY-MM-DD) if known. Can be in the past for expired food."
    )
    expires_in_days: int | None = Field(
        None, ge=0, le=3650, description="Alternative to expires_on: days until it expires."
    )

    @field_validator("name", "quantity")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = " ".join(value.split())
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("name")
    @classmethod
    def real_name(cls, value: str) -> str:
        if not any(ch.isalpha() for ch in value):
            raise ValueError("must contain at least one letter")
        return value

    @model_validator(mode="after")
    def one_expiry(self) -> "NewItem":
        if self.expires_on is not None and self.expires_in_days is not None:
            raise ValueError("give either expires_on or expires_in_days, not both")
        if self.expires_on is not None:
            gap = (self.expires_on - date.today()).days
            if gap < -365 or gap > 3650:
                raise ValueError("expires_on must be within 1 year ago and 10 years ahead")
        return self


# ------------------------------------------------------------
# Tools
# ------------------------------------------------------------

@mcp.tool(
    title="Add pantry items",
    description=(
        "Add one or more food items to the pantry with optional quantity and expiry. "
        "If expiry is unknown, it is estimated from typical shelf life."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    meta=UI_LINK,
)
def add_pantry_items(
    items: Annotated[list[NewItem], Field(min_length=1, max_length=20)],
    ctx: Context,
) -> dict[str, Any]:
    require_role(caller_role(ctx), OWNER)
    today = date.today()
    rows = []
    for item in items:
        expires_on = item.expires_on
        if expires_on is None and item.expires_in_days is not None:
            expires_on = today + timedelta(days=item.expires_in_days)
        rows.append({"name": item.name, "quantity": item.quantity, "expires_on": expires_on})
    added = db.add_items(rows, today)
    names = ", ".join(row["name"] for row in added)
    return {"message": f"Added {len(added)} item(s): {names}.", "added": added, **pantry_view(today)}


@mcp.tool(
    title="View pantry",
    description=(
        "List the food in the pantry, soonest expiry first, with days left and freshness "
        "(expired, use_today, expiring_soon, fresh), plus food rescued vs wasted so far."
    ),
    annotations=ToolAnnotations(readOnlyHint=True),
    meta=UI_LINK,
)
def get_pantry(ctx: Context) -> dict[str, Any]:
    view = pantry_view(date.today())
    s = view["summary"]
    view["message"] = (
        f"{s['total']} item(s): {s['expired']} expired, {s['use_today']} to use today, "
        f"{s['expiring_soon']} expiring soon."
    )
    return view


@mcp.tool(
    title="Mark item used or wasted",
    description=(
        "Close a pantry item: outcome 'used' if it was eaten/cooked (food rescued) or "
        "'wasted' if it was thrown away. Updates the rescue statistics."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    meta=UI_LINK,
)
def use_item(
    item_id: Annotated[int, Field(ge=1, description="The id from get_pantry.")],
    outcome: Literal["used", "wasted"],
    ctx: Context,
) -> dict[str, Any]:
    require_role(caller_role(ctx), OWNER)
    today = date.today()
    try:
        item = db.close_item(item_id, outcome, today)
    except (ItemNotFound, ValueError) as exc:
        raise ToolError(str(exc)) from None
    message = (
        f"Marked {item['name']} as used. Food rescued!"
        if outcome == "used"
        else f"Marked {item['name']} as wasted."
    )
    return {"message": message, "item": item, **pantry_view(today)}


@mcp.tool(
    title="Suggest rescue recipes",
    description=(
        "Find real recipes (from TheMealDB) that use up the pantry food closest to expiry. "
        "Each recipe lists which pantry items it uses, missing ingredients and a rescue score."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    meta=UI_LINK,
)
async def suggest_recipes(
    ctx: Context,
    limit: Annotated[int, Field(ge=1, le=8, description="How many recipes to return.")] = 4,
) -> dict[str, Any]:
    today = date.today()
    view = pantry_view(today)
    try:
        recipes = await find_recipes(view["items"], mealdb, limit)
    except RecipeServiceError as exc:
        log.warning("Recipe lookup failed: %s", exc)
        raise ToolError(str(exc)) from None

    expired = [item["name"] for item in view["items"] if item["freshness"] == "expired"]
    if recipes:
        message = f"Found {len(recipes)} recipe(s) that use your soonest-expiring food."
    elif not view["items"]:
        message = "The pantry is empty. Add some food first."
    else:
        message = "No matching recipes found for the food in your pantry."
    if expired:
        message += f" Not used because they are past expiry: {', '.join(expired)}."
    return {"message": message, "recipes": recipes, **view}


# ------------------------------------------------------------
# Resources
# ------------------------------------------------------------

def build_widget_html() -> str:
    """Inline the MCP Apps client library into the UI page.

    Hosts sandbox the UI and block external scripts by default, so the
    library is embedded instead of loaded from a CDN.
    """
    page = (UI_DIR / "dashboard.html").read_text(encoding="utf-8")
    bundle = (UI_DIR / "vendor" / "ext-apps-2.0.4.js").read_text(encoding="utf-8")
    start = bundle.rfind("export{")
    end = bundle.rfind("}")
    if start == -1 or end < start:
        raise RuntimeError("Unexpected format of the ext-apps bundle.")
    names = []
    for part in bundle[start + len("export{"): end].split(","):
        local, _, public = part.strip().partition(" as ")
        names.append(f"{(public or local).strip()}:{local.strip()}")
    script = bundle[:start] + "globalThis.McpExtApps={" + ",".join(names) + "};"
    script = script.replace("</script", "<\\/script")
    return page.replace("<!-- EXT_APPS_BUNDLE -->", f'<script type="module">{script}</script>')


WIDGET_HTML = build_widget_html()


@mcp.resource(
    UI_URI,
    name="Pantry Rescue dashboard",
    description="Interactive pantry and recipe dashboard (MCP Apps UI).",
    mime_type=UI_MIME,
    meta={"ui": {"csp": {"resourceDomains": ["https://www.themealdb.com"]}, "prefersBorder": True}},
)
def dashboard() -> str:
    return WIDGET_HTML


@mcp.resource(
    "pantry://inventory",
    name="Pantry inventory",
    description="Current pantry items as JSON, soonest expiry first.",
    mime_type="application/json",
)
def inventory_resource() -> str:
    return json.dumps(pantry_view(date.today()), indent=2)


@mcp.resource(
    "pantry://impact",
    name="Food rescue impact",
    description="How many items were used (rescued) versus wasted.",
    mime_type="application/json",
)
def impact_resource() -> str:
    return json.dumps(db.impact(), indent=2)


# ------------------------------------------------------------
# Prompt
# ------------------------------------------------------------

@mcp.prompt(
    title="Plan meals to rescue food",
    description="Ask the assistant for a meal plan that uses up food before it expires.",
)
def rescue_meal_plan(days: str = "3") -> str:
    return (
        f"Plan my meals for the next {days} days so that as little food as possible is wasted. "
        "First call get_pantry to see what I have and what expires soonest, then call "
        "suggest_recipes. Prioritise items that must be used today or soon, never use expired "
        "items, and finish with a short shopping list of missing ingredients."
    )


# ------------------------------------------------------------
# HTTP app
# ------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    """Public liveness check (no data, no key needed)."""
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/api/whoami", methods=["GET"])
async def whoami(request: Request) -> JSONResponse:
    """Tells the website which role its key has (the middleware already checked the key)."""
    return JSONResponse({"role": keyring.role_for(extract_token(request.headers))})


# ---------- Website ----------
# Static files only. All pantry data flows through the MCP tools at /mcp:
# the website is an MCP client, just like VS Code.

WEB_DIR = BASE_DIR / "web"
WEB_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/mcp-client.js": ("mcp-client.js", "text/javascript; charset=utf-8"),
}
WEB_SECURITY_HEADERS = {
    # Only our own scripts/styles; images may also come from TheMealDB.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' https://www.themealdb.com; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def _web_route(filename: str, media_type: str):
    async def serve(request: Request) -> Response:
        return FileResponse(WEB_DIR / filename, media_type=media_type, headers=WEB_SECURITY_HEADERS)
    return serve


for _path, (_file, _type) in WEB_FILES.items():
    if not (WEB_DIR / _file).is_file():
        raise FileNotFoundError(f"Website file missing: {WEB_DIR / _file}")
    mcp.custom_route(_path, methods=["GET"])(_web_route(_file, _type))


def create_app():
    app = mcp.streamable_http_app()
    return ApiKeyMiddleware(app, keyring, rate_limit_per_minute=settings.rate_limit_per_minute)


if __name__ == "__main__":
    print()
    print("=" * 58)
    print(" PANTRY RESCUE - MCP SERVER")
    print("=" * 58)
    print(f" Website      : http://{settings.host}:{settings.port}/")
    print(f" MCP endpoint : {settings.mcp_url}")
    print(f" Database     : {settings.db_path.name}")
    print(" Auth         : API key required (see .env)")
    if ENV_CREATED:
        print(" First run    : created .env with new random API keys")
    print(" Stop with Ctrl+C")
    print("=" * 58)
    print()
    uvicorn.run(create_app(), host=settings.host, port=settings.port, log_level="info")
