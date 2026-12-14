"""SQLite storage for pantry items.

Every query uses ? placeholders, never string formatting, so user input
can't change the SQL (no SQL injection).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL,
    quantity   TEXT    NOT NULL DEFAULT '',
    expires_on TEXT    NOT NULL,              -- YYYY-MM-DD
    estimated  INTEGER NOT NULL DEFAULT 0,    -- 1 if expiry was guessed
    added_on   TEXT    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'active'
               CHECK (status IN ('active', 'used', 'wasted')),
    closed_on  TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items (status, expires_on);
"""

# Typical fridge/pantry shelf life in days, used when the user
# doesn't know the expiry date. Matched on words in the item name.
SHELF_LIFE_DAYS = {
    "chicken": 2, "fish": 2, "mince": 2, "prawn": 2, "meat": 3,
    "spinach": 4, "lettuce": 5, "coriander": 5, "mint": 5, "herb": 5,
    "berries": 4, "strawberr": 4, "banana": 5, "tomato": 7, "mushroom": 5,
    "bread": 5, "milk": 6, "paneer": 5, "curd": 7, "yogurt": 10, "yoghurt": 10,
    "cream": 7, "tofu": 7, "cheese": 21, "butter": 30, "egg": 21,
    "apple": 30, "orange": 21, "carrot": 21, "cabbage": 14, "cauliflower": 7,
    "capsicum": 10, "pepper": 10, "cucumber": 7, "potato": 30, "onion": 30,
    "garlic": 60, "ginger": 21, "lemon": 21, "rice": 365, "pasta": 365,
    "flour": 180, "lentil": 365, "dal": 365, "bean": 365, "oats": 180,
}
DEFAULT_SHELF_LIFE_DAYS = 7
EXPIRING_SOON_DAYS = 3


def estimate_shelf_life(name: str) -> int:
    lowered = name.lower()
    for word, days in SHELF_LIFE_DAYS.items():
        if word in lowered:
            return days
    return DEFAULT_SHELF_LIFE_DAYS


def freshness(days_left: int) -> str:
    if days_left < 0:
        return "expired"
    if days_left == 0:
        return "use_today"
    if days_left <= EXPIRING_SOON_DAYS:
        return "expiring_soon"
    return "fresh"


class ItemNotFound(LookupError):
    pass


class PantryDB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        with closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------- writes ----------

    def add_items(self, items: list[dict[str, Any]], today: date | None = None) -> list[dict]:
        """items: dicts with name, quantity, and expires_on (date) or None to estimate."""
        today = today or date.today()
        new_ids = []
        with closing(self._connect()) as conn, conn:
            for item in items:
                expires_on = item.get("expires_on")
                estimated = expires_on is None
                if estimated:
                    expires_on = today + timedelta(days=estimate_shelf_life(item["name"]))
                cur = conn.execute(
                    "INSERT INTO items (name, quantity, expires_on, estimated, added_on) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        item["name"],
                        item.get("quantity", ""),
                        expires_on.isoformat(),
                        int(estimated),
                        today.isoformat(),
                    ),
                )
                new_ids.append(cur.lastrowid)
        return [self.get_item(item_id, today) for item_id in new_ids]

    def close_item(self, item_id: int, outcome: str, today: date | None = None) -> dict:
        """Mark an active item as 'used' (rescued) or 'wasted' (thrown away)."""
        if outcome not in ("used", "wasted"):
            raise ValueError("outcome must be 'used' or 'wasted'.")
        today = today or date.today()
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT status FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise ItemNotFound(f"No pantry item with id {item_id}.")
            if row["status"] != "active":
                raise ValueError(f"Item {item_id} is already marked as {row['status']}.")
            conn.execute(
                "UPDATE items SET status = ?, closed_on = ? WHERE id = ?",
                (outcome, today.isoformat(), item_id),
            )
        return self.get_item(item_id, today)

    # ---------- reads ----------

    def get_item(self, item_id: int, today: date | None = None) -> dict:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise ItemNotFound(f"No pantry item with id {item_id}.")
        return self._to_dict(row, today or date.today())

    def active_items(self, today: date | None = None) -> list[dict]:
        """Active items, soonest expiry first."""
        today = today or date.today()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM items WHERE status = 'active' ORDER BY expires_on, id"
            ).fetchall()
        return [self._to_dict(row, today) for row in rows]

    def impact(self) -> dict:
        """How much food was rescued (used) versus wasted."""
        with closing(self._connect()) as conn:
            counts = dict(
                conn.execute("SELECT status, COUNT(*) FROM items GROUP BY status").fetchall()
            )
        used, wasted = counts.get("used", 0), counts.get("wasted", 0)
        finished = used + wasted
        return {
            "active": counts.get("active", 0),
            "used": used,
            "wasted": wasted,
            "rescue_rate": round(100 * used / finished) if finished else None,
        }

    @staticmethod
    def _to_dict(row: sqlite3.Row, today: date) -> dict:
        days_left = (date.fromisoformat(row["expires_on"]) - today).days
        return {
            "id": row["id"],
            "name": row["name"],
            "quantity": row["quantity"],
            "expires_on": row["expires_on"],
            "expiry_estimated": bool(row["estimated"]),
            "days_left": days_left,
            "freshness": freshness(days_left),
            "status": row["status"],
            "added_on": row["added_on"],
        }
