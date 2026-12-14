"""Unit tests for recipe matching and ranking, using a fake TheMealDB API."""

import asyncio

import httpx
import pytest

from pantry.recipes import (
    MealDB,
    RecipeServiceError,
    ingredient_matches,
    search_term,
    suggest_recipes,
    urgency_weight,
)


@pytest.mark.parametrize("name,expected", [
    ("Tomatoes", "tomato"),
    ("eggs", "egg"),
    ("Chicken Breasts", "chicken_breast"),
    ("berries", "berry"),
    ("glass", "glass"),
    ("123", None),
])
def test_search_term(name, expected):
    assert search_term(name) == expected


@pytest.mark.parametrize("item,ingredient,expected", [
    ("egg", "Eggs", True),
    ("chicken", "Chicken Breasts", True),
    ("tomatoes", "Tomato", True),
    ("rice", "Price", False),
    ("milk", "Butter", False),
    ("red onion", "Onion", True),
    ("chicken breast", "Chicken", True),
    ("", "Salt", False),
])
def test_ingredient_matches(item, ingredient, expected):
    assert ingredient_matches(item, ingredient) is expected


def test_urgency_weight_prefers_food_expiring_sooner():
    assert urgency_weight(0) > urgency_weight(1) > urgency_weight(5) > urgency_weight(30) > 1


# A tiny fake TheMealDB: two meals.
MEALS = {
    "1": {"idMeal": "1", "strMeal": "Spinach Omelette", "strCategory": "Breakfast", "strArea": "French",
          "strMealThumb": "https://www.themealdb.com/images/1.jpg",
          "strIngredient1": "Eggs", "strIngredient2": "Spinach", "strIngredient3": "Salt"},
    "2": {"idMeal": "2", "strMeal": "Rice Pudding", "strCategory": "Dessert", "strArea": "British",
          "strMealThumb": "https://www.themealdb.com/images/2.jpg",
          "strIngredient1": "Rice", "strIngredient2": "Milk", "strIngredient3": "Sugar"},
}
BY_INGREDIENT = {"egg": ["1"], "spinach": ["1"], "rice": ["2"], "milk": ["2"]}


def fake_api(calls=None) -> MealDB:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        query = request.url.params.get("i")
        if request.url.path.endswith("filter.php"):
            ids = BY_INGREDIENT.get(query, [])
            return httpx.Response(200, json={"meals": [{"idMeal": i, "strMeal": MEALS[i]["strMeal"]} for i in ids] or None})
        if request.url.path.endswith("lookup.php"):
            return httpx.Response(200, json={"meals": [MEALS[query]] if query in MEALS else None})
        return httpx.Response(404)
    return MealDB("https://fake.test/api", transport=httpx.MockTransport(handler))


def pantry_item(item_id, name, days_left):
    return {"id": item_id, "name": name, "days_left": days_left}


def test_recipe_using_food_expiring_today_ranks_first():
    pantry = [pantry_item(1, "spinach", 0), pantry_item(2, "eggs", 1), pantry_item(3, "rice", 40)]
    recipes = asyncio.run(suggest_recipes(pantry, fake_api(), limit=4))
    assert [r["name"] for r in recipes] == ["Spinach Omelette", "Rice Pudding"]
    omelette = recipes[0]
    assert {u["name"] for u in omelette["uses"]} == {"spinach", "eggs"}
    assert omelette["missing_ingredients"] == ["Salt"]
    assert omelette["url"] == "https://www.themealdb.com/meal/1"


def test_expired_food_is_never_used():
    pantry = [pantry_item(1, "spinach", -2), pantry_item(2, "rice", 5)]
    recipes = asyncio.run(suggest_recipes(pantry, fake_api(), limit=4))
    assert [r["name"] for r in recipes] == ["Rice Pudding"]
    assert all(u["name"] != "spinach" for r in recipes for u in r["uses"])


def test_empty_or_all_expired_pantry_makes_no_api_calls():
    calls = []
    assert asyncio.run(suggest_recipes([pantry_item(1, "milk", -1)], fake_api(calls))) == []
    assert calls == []


def test_results_are_cached():
    calls = []
    api = fake_api(calls)
    pantry = [pantry_item(1, "rice", 3)]
    asyncio.run(suggest_recipes(pantry, api))
    first = len(calls)
    asyncio.run(suggest_recipes(pantry, api))
    assert len(calls) == first  # second run served from cache


@pytest.mark.parametrize("handler", [
    lambda request: httpx.Response(500),
    lambda request: httpx.Response(200, text="not json"),
])
def test_api_errors_become_recipe_service_error(handler):
    api = MealDB("https://fake.test/api", transport=httpx.MockTransport(handler))
    with pytest.raises(RecipeServiceError):
        asyncio.run(suggest_recipes([pantry_item(1, "rice", 3)], api))


def test_slow_detail_lookups_still_return_basic_recipes():
    def handler(request):
        if request.url.path.endswith("lookup.php"):
            raise httpx.ReadTimeout("slow", request=request)
        ids = BY_INGREDIENT.get(request.url.params.get("i"), [])
        return httpx.Response(200, json={"meals": [{"idMeal": i, "strMeal": MEALS[i]["strMeal"]} for i in ids] or None})
    api = MealDB("https://fake.test/api", transport=httpx.MockTransport(handler))
    recipes = asyncio.run(suggest_recipes([pantry_item(1, "spinach", 0)], api))
    assert [r["name"] for r in recipes] == ["Spinach Omelette"]
    assert recipes[0]["missing_count"] is None  # unknown, but still useful
    assert recipes[0]["uses"][0]["name"] == "spinach"


def test_network_failure_becomes_recipe_service_error():
    def handler(request):
        raise httpx.ConnectError("no network", request=request)
    api = MealDB("https://fake.test/api", transport=httpx.MockTransport(handler))
    with pytest.raises(RecipeServiceError, match="Could not reach"):
        asyncio.run(suggest_recipes([pantry_item(1, "rice", 3)], api))
