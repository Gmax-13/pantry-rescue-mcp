"""Shared fixtures: starts a real server on a test port with a temporary database."""

import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_PORT = 8799
TEST_URL = f"http://127.0.0.1:{TEST_PORT}/mcp"
OWNER_KEY = "test-owner-key-0123456789"
VIEWER_KEY = "test-viewer-key-0123456789"


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """Run server.py as a separate process, exactly like in production."""
    data_dir = tmp_path_factory.mktemp("data")
    db_path = data_dir / "pantry-test.db"
    log_file = open(data_dir / "server.log", "w+b")  # a file, so a full pipe can't block the server
    env = {
        **os.environ,
        "PANTRY_OWNER_KEY": OWNER_KEY,
        "PANTRY_VIEWER_KEY": VIEWER_KEY,
        "PANTRY_PORT": str(TEST_PORT),
        "PANTRY_DB": str(db_path),
        "PANTRY_RATE_LIMIT": "10000",
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")],
        cwd=ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 20
    while time.time() < deadline:
        if proc.poll() is not None:
            log_file.seek(0)
            raise RuntimeError("Server exited:\n" + log_file.read().decode(errors="replace"))
        try:
            if httpx.get(f"http://127.0.0.1:{TEST_PORT}/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.3)
    else:
        proc.kill()
        raise RuntimeError("Server did not start in time.")
    yield TEST_URL
    proc.terminate()
    proc.wait(timeout=10)
    log_file.close()


@asynccontextmanager
async def mcp_session(key: str):
    """An initialized MCP client session that authenticates with `key`."""
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30) as http:
        async with streamable_http_client(TEST_URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
