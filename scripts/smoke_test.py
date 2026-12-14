"""Connect to the running server as an MCP client and check it works.

Usage (server must be running):  python scripts/smoke_test.py
Read-only: it does not change the pantry.
"""

import asyncio
import os
import sys
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pantry.config import load_dotenv  # noqa: E402

load_dotenv()
URL = f"http://{os.environ.get('PANTRY_HOST', '127.0.0.1')}:{os.environ.get('PANTRY_PORT', '8790')}/mcp"


async def connect_and_check(key: str, label: str) -> None:
    headers = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(headers=headers, timeout=30) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print(f"[{label}] connected to {init.serverInfo.name} (protocol {init.protocolVersion})")

                tools = (await session.list_tools()).tools
                print(f"[{label}] tools: {', '.join(t.name for t in tools)}")
                resources = (await session.list_resources()).resources
                print(f"[{label}] resources: {', '.join(str(r.uri) for r in resources)}")
                prompts = (await session.list_prompts()).prompts
                print(f"[{label}] prompts: {', '.join(p.name for p in prompts)}")

                result = await session.call_tool("get_pantry", {})
                print(f"[{label}] get_pantry -> {result.structuredContent['message']}")

                if label == "viewer":
                    denied = await session.call_tool(
                        "add_pantry_items", {"items": [{"name": "test"}]}
                    )
                    assert denied.isError, "viewer key must not be able to add items"
                    print(f"[{label}] add_pantry_items correctly refused: {denied.content[0].text}")


async def main() -> None:
    print(f"Server: {URL}")
    async with httpx.AsyncClient() as http:
        response = await http.post(URL, json={})
        assert response.status_code == 401, "requests without a key must be rejected"
        print("[no key] rejected with 401 as expected")

    await connect_and_check(os.environ["PANTRY_OWNER_KEY"], "owner")
    if os.environ.get("PANTRY_VIEWER_KEY"):
        await connect_and_check(os.environ["PANTRY_VIEWER_KEY"], "viewer")
    print("\nSmoke test passed.")


if __name__ == "__main__":
    asyncio.run(main())
