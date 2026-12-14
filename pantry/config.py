"""Settings, loaded from environment variables (and an optional .env file).

Secrets (the API keys) never live in the source code. On the very first run
a .env file is created with freshly generated random keys.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"


def load_dotenv(path: Path = ENV_FILE) -> None:
    """Read KEY=VALUE lines into os.environ (existing variables win)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def create_env_file(path: Path = ENV_FILE) -> bool:
    """Create .env with new random API keys if it does not exist yet."""
    if path.exists():
        return False
    path.write_text(
        "# Pantry Rescue secrets. Never commit this file.\n"
        f"PANTRY_OWNER_KEY={secrets.token_urlsafe(24)}\n"
        f"PANTRY_VIEWER_KEY={secrets.token_urlsafe(24)}\n",
        encoding="utf-8",
    )
    return True


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: Path
    owner_key: str
    viewer_key: str
    mealdb_base_url: str
    rate_limit_per_minute: int

    @property
    def mcp_url(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"


def get_settings() -> Settings:
    owner_key = os.environ.get("PANTRY_OWNER_KEY", "").strip()
    viewer_key = os.environ.get("PANTRY_VIEWER_KEY", "").strip()
    if len(owner_key) < 16:
        raise RuntimeError(
            "PANTRY_OWNER_KEY is missing or shorter than 16 characters. "
            "Delete .env and start the server again to generate new keys."
        )
    if viewer_key and len(viewer_key) < 16:
        raise RuntimeError("PANTRY_VIEWER_KEY must be at least 16 characters.")
    if viewer_key and viewer_key == owner_key:
        raise RuntimeError("PANTRY_VIEWER_KEY must be different from PANTRY_OWNER_KEY.")

    return Settings(
        host=os.environ.get("PANTRY_HOST", "127.0.0.1"),
        port=int(os.environ.get("PANTRY_PORT", "8790")),
        db_path=Path(os.environ.get("PANTRY_DB", str(BASE_DIR / "pantry.db"))),
        owner_key=owner_key,
        viewer_key=viewer_key,
        mealdb_base_url=os.environ.get(
            "MEALDB_BASE_URL", "https://www.themealdb.com/api/json/v1/1"
        ).rstrip("/"),
        rate_limit_per_minute=int(os.environ.get("PANTRY_RATE_LIMIT", "120")),
    )
