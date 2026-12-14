"""Recipe suggestions from TheMealDB (https://www.themealdb.com), a free
public recipe API, ranked by how much soon-to-expire food they use up.

Ranking idea ("rescue score"): every pantry item a recipe uses earns points,
and items closer to expiry earn more points. Expired items are never
suggested, for food safety.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

USER_AGENT = "PantryRescue/1.0 (student MCP project)"
# TheMealDB answers roughly one request per second, so keep the number of calls small.
CANDIDATE_ITEMS = 3  # how many of the most urgent items to search recipes for
MAX_PARALLEL = 4
CACHE_SECONDS = 3600


class RecipeServiceError(RuntimeError):
    """The recipe API could not be reached or returned something unusable."""


# ------------------------------------------------------------
# Text matching helpers
# ------------------------------------------------------------

def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", text.lower()).split())


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("oes") or word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def search_term(name: str) -> str | None:
    """API search term for an item, in singular form.

    TheMealDB matches part of an ingredient name, so "tomato" also finds
    "Tomatoes": one singular search covers both forms.
    """
    words = normalize(name).split()
    if not words:
        return None
    return "_".join(words[:-1] + [singular(words[-1])])


def ingredient_matches(pantry_name: str, recipe_ingredient: str) -> bool:
    """True if one name's words all appear in the other.

    "egg" matches "Eggs"; "chicken" matches "Chicken Breasts";
    "red onion" matches "Onion"; "rice" does not match "Price".
    """
    item_words = {singular(w) for w in normalize(pantry_name).split()}
    ingredient_words = {singular(w) for w in normalize(recipe_ingredient).split()}
    if not item_words or not ingredient_words:
        return False
    return item_words <= ingredient_words or ingredient_words <= item_words


def urgency_weight(days_left: int) -> float:
    """Points for using an item: 4 if it expires today, ~1 if it keeps for weeks."""
    return 1 + 3 / (days_left + 1)


# ------------------------------------------------------------
# API client
# ------------------------------------------------------------

class MealDB:
    def __init__(self, base_url: str, timeout: float = 10.0, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.transport = transport  # tests pass a fake transport
        self._cache: dict[str, tuple[float, Any]] = {}

    async def _get(self, client: httpx.AsyncClient, path: str, params: dict[str, str]) -> Any:
        key = f"{path}?{sorted(params.items())}"
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        try:
            response = await client.get(f"{self.base_url}/{path}", params=params)
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise RecipeServiceError("The recipe service (TheMealDB) timed out. Try again.") from exc
        except httpx.HTTPStatusError as exc:
            raise RecipeServiceError(
                f"The recipe service returned HTTP {exc.response.status_code}."
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise RecipeServiceError(
                "Could not reach the recipe service (TheMealDB). Check the internet connection."
            ) from exc
        self._cache[key] = (time.monotonic(), data)
        return data

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=MAX_PARALLEL),
            transport=self.transport,
        )

    async def meals_with_ingredient(self, client: httpx.AsyncClient, term: str) -> list[dict]:
        data = await self._get(client, "filter.php", {"i": term})
        meals = data.get("meals") if isinstance(data, dict) else None
        return meals if isinstance(meals, list) else []

    async def meal_details(self, client: httpx.AsyncClient, meal_id: str) -> dict | None:
        data = await self._get(client, "lookup.php", {"i": meal_id})
        meals = data.get("meals") if isinstance(data, dict) else None
        return meals[0] if isinstance(meals, list) and meals else None


def recipe_ingredients(meal: dict) -> list[str]:
    names = []
    for i in range(1, 21):
        value = (meal.get(f"strIngredient{i}") or "").strip()
        if value:
            names.append(value)
    return names


# ------------------------------------------------------------
# Suggestion logic
# ------------------------------------------------------------

async def suggest_recipes(pantry: list[dict], api: MealDB, limit: int = 4) -> list[dict]:
    """pantry: active items from PantryDB.active_items(). Returns ranked recipes."""
    usable = [item for item in pantry if item["days_left"] >= 0]
    if not usable:
        return []
    urgent = sorted(usable, key=lambda item: item["days_left"])[:CANDIDATE_ITEMS]

    async with api.client() as client:
        # 1. Find candidate meals for the most urgent items.
        # The API is sometimes slow: failed calls are skipped and the rest is used.
        searches = [(item, term) for item in urgent if (term := search_term(item["name"]))]
        results = await asyncio.gather(
            *(api.meals_with_ingredient(client, term) for _, term in searches),
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, Exception)]
        if searches and len(errors) == len(searches):
            raise errors[0]  # every search failed: report the problem

        candidates: dict[str, float] = {}
        summaries: dict[str, dict] = {}  # basic info from the search, in case details fail
        for (item, _), meals in zip(searches, results):
            if isinstance(meals, Exception):
                continue
            for meal in meals:
                meal_id = str(meal.get("idMeal", ""))
                if meal_id:
                    candidates[meal_id] = candidates.get(meal_id, 0) + urgency_weight(item["days_left"])
                    summary = summaries.setdefault(meal_id, {**meal, "_hits": []})
                    summary["_hits"].append(item)

        # 2. Look up full details (ingredients) for the best candidates only.
        best_ids = sorted(candidates, key=candidates.get, reverse=True)[: limit + 1]
        details = await asyncio.gather(
            *(api.meal_details(client, mid) for mid in best_ids), return_exceptions=True
        )

    # 3. Score each recipe against the whole pantry.
    recipes = []
    for meal_id, meal in zip(best_ids, details):
        if isinstance(meal, Exception) or meal is None:
            recipes.append(_basic_recipe(summaries[meal_id]))  # details unavailable
            continue
        ingredients = recipe_ingredients(meal)
        uses = [
            item for item in usable
            if any(ingredient_matches(item["name"], ing) for ing in ingredients)
        ]
        if not uses:
            continue
        missing = [
            ing for ing in ingredients
            if not any(ingredient_matches(item["name"], ing) for item in usable)
        ]
        meal_id = str(meal["idMeal"])
        recipes.append({
            "id": meal_id,
            "name": meal.get("strMeal", "Recipe"),
            "category": meal.get("strCategory") or "",
            "area": meal.get("strArea") or meal.get("strCountry") or "",
            "thumbnail": meal.get("strMealThumb") or "",
            "url": f"https://www.themealdb.com/meal/{meal_id}",
            "youtube": meal.get("strYoutube") or "",
            "uses": [
                {"id": i["id"], "name": i["name"], "days_left": i["days_left"]} for i in uses
            ],
            "missing_ingredients": missing[:10],
            "missing_count": len(missing),
            "rescue_score": round(sum(urgency_weight(i["days_left"]) for i in uses), 1),
        })

    recipes.sort(key=lambda r: (-r["rescue_score"], r["missing_count"] if r["missing_count"] is not None else 99))
    return recipes[:limit]


def _basic_recipe(summary: dict) -> dict:
    """Recipe built from search results only (ingredient details unknown)."""
    meal_id = str(summary["idMeal"])
    uses = summary["_hits"]
    return {
        "id": meal_id,
        "name": summary.get("strMeal", "Recipe"),
        "category": "",
        "area": "",
        "thumbnail": summary.get("strMealThumb") or "",
        "url": f"https://www.themealdb.com/meal/{meal_id}",
        "youtube": "",
        "uses": [{"id": i["id"], "name": i["name"], "days_left": i["days_left"]} for i in uses],
        "missing_ingredients": [],
        "missing_count": None,  # unknown: details could not be loaded
        "rescue_score": round(sum(urgency_weight(i["days_left"]) for i in uses), 1),
    }
