# Pantry Rescue (MCP App)

Pantry Rescue is an MCP server that helps reduce household food waste. An AI assistant can use it to
track food and expiry dates, warn about items that are about to expire, and suggest real recipes
(from [TheMealDB](https://www.themealdb.com)) that use those items first. An interactive dashboard
(an MCP Apps `ui://` resource) is rendered inside the host.

## Features

| Type | Name | Purpose |
|------|------|---------|
| Tool | `add_pantry_items` | Add 1–20 food items; expiry is estimated if not given |
| Tool | `get_pantry` | List active items, soonest expiry first, with rescue stats |
| Tool | `use_item` | Mark an item as `used` (rescued) or `wasted` |
| Tool | `suggest_recipes` | Recipes ranked by how much soon-to-expire food they use |
| Resource | `ui://pantry-rescue/dashboard.html` | Interactive dashboard (MCP App) |
| Resource | `pantry://inventory`, `pantry://impact` | Pantry and stats as JSON |
| Prompt | `rescue_meal_plan` | Meal plan that uses food before it expires |

**Tech stack:** Python 3.12, MCP Python SDK 1.30 (FastMCP), Streamable HTTP, SQLite, TheMealDB API.

## Setup

Requires Python 3.12.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python server.py
```

On Windows you can also just run `start_server.bat`.

On the first run the server creates a `.env` file with two random API keys (see `.env.example`):

- `PANTRY_OWNER_KEY`: full access
- `PANTRY_VIEWER_KEY`: read-only (view the pantry and get recipes)

The server runs at `http://127.0.0.1:8790`:

- MCP endpoint: `http://127.0.0.1:8790/mcp` (needs `Authorization: Bearer <key>`)
- Web client: `http://127.0.0.1:8790/` (sign in with a key)

## Connect to VS Code

The repo includes `.vscode/mcp.json`. Open the folder in VS Code and start the **pantry-rescue**
server from the MCP view. When prompted, paste the value of `PANTRY_OWNER_KEY` from `.env`.
Then use Copilot Chat in agent mode, for example: *"I bought spinach, 6 eggs and milk. What should I
cook first?"*

## MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

Choose transport **Streamable HTTP**, URL `http://127.0.0.1:8790/mcp`, and add the header
`Authorization: Bearer <PANTRY_OWNER_KEY>`.

## Tests

```bash
python -m pytest -q
```

With the server running, `python scripts/smoke_test.py` runs a quick read-only check against it.

## Project structure

```
server.py            MCP server: tools, resources, prompt
pantry/config.py     settings and .env loading
pantry/db.py         SQLite data access
pantry/recipes.py    TheMealDB client and recipe ranking
pantry/security.py   API keys, roles, rate limiting
ui/dashboard.html    ui:// dashboard (MCP App)
web/                 browser MCP client
tests/               pytest test suite
docs/                problem statement and plan
```

## Security

- API-key authentication with owner and viewer (read-only) roles
- Input validation with Pydantic; parameterised SQL queries
- Rate limiting per key
- Secrets kept in `.env`, which is excluded by `.gitignore`
