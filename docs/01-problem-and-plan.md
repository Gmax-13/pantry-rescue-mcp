# 1. Problem Statement, Objectives and Plan

## Problem statement

Households throw away a large share of the food they buy, mostly because people
**forget what they have and when it expires**. Food sits at the back of the
fridge until it spoils, while new food gets bought. The UNEP *Food Waste Index
Report 2024* estimates that over a billion tonnes of food were wasted in 2022,
with households responsible for the largest share.

Existing to-do or note apps don't help: they don't know expiry dates, don't
warn early enough, and can't answer the real question at dinner time:
**"What can I cook right now with the food that's about to go bad?"**

## Proposed solution: Pantry Rescue

An MCP server that an AI assistant (in VS Code) can use to:

1. **Track food and expiry dates** from plain-language messages
   ("I bought spinach, 6 eggs and milk"). If the expiry date is unknown, the
   server estimates it from typical shelf life.
2. **Warn about food expiring soon**, sorted by urgency.
3. **Suggest real recipes** (from TheMealDB) ranked by a **rescue score**,
   which prefers recipes that use the most food closest to expiry. Expired
   food is never suggested.
4. **Measure impact**: every item ends as *used* (rescued) or *wasted*, giving
   a rescue rate the user can improve.

All of this is shown in an interactive dashboard (an MCP Apps `ui://`
resource) right inside the chat.

## Objectives

| # | Objective | Measured by |
|---|-----------|-------------|
| O1 | Add food in natural language through an LLM, including bulk adds | `add_pantry_items` called correctly from a chat prompt |
| O2 | Always show the most urgent food first | `get_pantry` sorted by expiry, freshness labels |
| O3 | Suggest real recipes that use soon-to-expire food | `suggest_recipes` returns live TheMealDB recipes, ranked by rescue score |
| O4 | Track impact (food rescued vs wasted) | `use_item` updates rescue rate |
| O5 | Interactive UI inside the host | `ui://pantry-rescue/dashboard.html` renders and calls tools |
| O6 | Secure by default | API key auth, read-only role, validation, rate limit, tests |

## Relevance

* **Real-world:** saves money, reduces waste, and is useful daily for students
  in hostels and shared flats as well as families.
* **Why MCP:** the assistant already understands natural language; MCP gives
  it safe, structured access to the user's real pantry data and a real recipe
  API, plus a UI, without building a separate chatbot.

---

## Plan

### Tools

| Tool | Purpose | Input schema | Permission |
|------|---------|--------------|------------|
| `add_pantry_items` | Add 1–20 food items | `items[]`: `name` (1–60 chars), `quantity` (≤30), `expires_on` (date) **or** `expires_in_days` (0–3650) | owner |
| `get_pantry` | List active items, soonest expiry first, plus impact stats | none | owner, viewer |
| `use_item` | Close an item as `used` (rescued) or `wasted` | `item_id` (≥1), `outcome` (`used`/`wasted`) | owner |
| `suggest_recipes` | Real recipes ranked by rescue score | `limit` (1–8, default 4) | owner, viewer |

### Resources and prompt

| URI / name | Type | Content |
|------------|------|---------|
| `ui://pantry-rescue/dashboard.html` | MCP Apps UI (`text/html;profile=mcp-app`) | Interactive dashboard linked to all four tools |
| `pantry://inventory` | JSON | Current pantry and summary |
| `pantry://impact` | JSON | Used / wasted / rescue rate |
| `rescue_meal_plan` | Prompt | "Plan my meals for N days without wasting food" |

### Data sources

| Source | Kind | Used for |
|--------|------|----------|
| **SQLite** (`pantry.db`) | Database | Pantry items, expiry dates, used/wasted history |
| **TheMealDB API** (`themealdb.com/api/json/v1/1`) | External REST API (free, no key) | Recipe search by ingredient, recipe details, photos |

### Technology

Python 3.12 · official MCP Python SDK 1.30 (FastMCP) · Streamable HTTP
transport · SQLite · httpx · MCP Apps (`@modelcontextprotocol/ext-apps` 2.0.4) ·
pytest · MCP Inspector · VS Code (host).

### Team roles

Each member owns one part and must be able to explain it in the viva.
Fill in the names:

| Member | Role | Owns |
|--------|------|------|
| _Name 1_ | Server & tools lead | `server.py`, tool design, input schemas, prompt |
| _Name 2_ | Data & external API | `pantry/db.py`, `pantry/recipes.py`, rescue score |
| _Name 3_ | UI & host integration | `ui/dashboard.html`, VS Code setup, live demo |
| _Name 4_ | Security & testing | `pantry/security.py`, `tests/`, test record |

### Milestones (the 11 project steps)

| Step | Output | Where |
|------|--------|-------|
| 1 Problem | Problem statement, objectives | this file |
| 2 Plan | Tools, data sources, roles | this file |
| 3 Architecture | Host-Client-Server diagram, transport | [02-architecture.md](02-architecture.md) |
| 4 Setup | Python, MCP SDK, Inspector, Git repo | [README](../README.md#setup) |
| 5 Server | Running server with tools, resources, DB + API | `server.py`, `pantry/` |
| 6 Test server alone | Every tool verified in MCP Inspector | [04-test-record.md](04-test-record.md) |
| 7 UI | `ui://` resource linked to tools | `ui/dashboard.html` |
| 8 Host | VS Code end-to-end workflow | [README](../README.md#connect-to-vs-code-host) |
| 9 Security | Auth, permissions, env secrets, error handling | [03-security.md](03-security.md) |
| 10 Testing | Test record, bugs and fixes | [04-test-record.md](04-test-record.md) |
| 11 Presentation | Slides, demo script, viva prep | [05-demo-and-viva.md](05-demo-and-viva.md), `presentation/` |
