"""Unit tests for the SQLite storage layer."""

from datetime import date, timedelta

import pytest

from pantry.db import ItemNotFound, PantryDB, estimate_shelf_life, freshness

TODAY = date(2026, 12, 11)


@pytest.fixture
def db(tmp_path):
    return PantryDB(tmp_path / "test.db")


def test_add_item_with_expiry_date(db):
    [item] = db.add_items([{"name": "milk", "quantity": "1 L", "expires_on": TODAY + timedelta(days=2)}], TODAY)
    assert item["name"] == "milk"
    assert item["quantity"] == "1 L"
    assert item["days_left"] == 2
    assert item["freshness"] == "expiring_soon"
    assert item["expiry_estimated"] is False
    assert item["status"] == "active"


def test_unknown_expiry_is_estimated_from_shelf_life(db):
    [spinach, mystery] = db.add_items(
        [{"name": "Baby Spinach", "expires_on": None}, {"name": "jackfruit", "expires_on": None}], TODAY
    )
    assert spinach["expiry_estimated"] is True
    assert spinach["days_left"] == estimate_shelf_life("spinach") == 4
    assert mystery["days_left"] == 7  # default


@pytest.mark.parametrize("days,label", [(-1, "expired"), (0, "use_today"), (3, "expiring_soon"), (4, "fresh")])
def test_freshness_labels(days, label):
    assert freshness(days) == label


def test_active_items_sorted_by_expiry(db):
    db.add_items([
        {"name": "rice", "expires_on": TODAY + timedelta(days=300)},
        {"name": "chicken", "expires_on": TODAY + timedelta(days=1)},
        {"name": "yogurt", "expires_on": TODAY - timedelta(days=1)},
    ], TODAY)
    assert [i["name"] for i in db.active_items(TODAY)] == ["yogurt", "chicken", "rice"]


def test_close_item_updates_impact(db):
    a, b, c = db.add_items([{"name": n, "expires_on": TODAY} for n in ("egg", "bread", "milk")], TODAY)
    db.close_item(a["id"], "used", TODAY)
    db.close_item(b["id"], "used", TODAY)
    db.close_item(c["id"], "wasted", TODAY)
    assert db.impact() == {"active": 0, "used": 2, "wasted": 1, "rescue_rate": 67}
    assert db.active_items(TODAY) == []


def test_impact_with_nothing_finished(db):
    assert db.impact()["rescue_rate"] is None


def test_close_item_twice_is_rejected(db):
    [item] = db.add_items([{"name": "egg", "expires_on": TODAY}], TODAY)
    db.close_item(item["id"], "used", TODAY)
    with pytest.raises(ValueError, match="already marked as used"):
        db.close_item(item["id"], "wasted", TODAY)


def test_close_missing_item(db):
    with pytest.raises(ItemNotFound):
        db.close_item(999, "used", TODAY)


def test_close_item_invalid_outcome(db):
    [item] = db.add_items([{"name": "egg", "expires_on": TODAY}], TODAY)
    with pytest.raises(ValueError):
        db.close_item(item["id"], "eaten", TODAY)


def test_sql_injection_is_stored_as_plain_text(db):
    evil = "x'); DROP TABLE items; --"
    [item] = db.add_items([{"name": evil, "expires_on": TODAY}], TODAY)
    assert db.get_item(item["id"], TODAY)["name"] == evil
    assert len(db.active_items(TODAY)) == 1  # table still exists
