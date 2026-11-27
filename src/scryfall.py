"""Small async Scryfall client used by the MCP server.

Follows Scryfall's API etiquette: identifying User-Agent, JSON Accept header,
at most ~10 requests per second, and an in-memory TTL cache so repeated
lookups during one conversation don't hit the API again.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import Counter
from typing import Any

import httpx

from src.clean_data import extract_card

API_BASE = "https://api.scryfall.com"
USER_AGENT = os.environ.get("SCRYFALL_USER_AGENT", "TheStackMTG/0.2 (github.com/gigliofr/the-stack-ai)")
MIN_INTERVAL = 0.1  # seconds between requests (Scryfall asks for 50-100 ms)
CACHE_TTL = 6 * 3600  # card data changes rarely; legalities update a few times a year
COLLECTION_CHUNK = 75  # Scryfall /cards/collection limit

KEY_FORMATS = (
    "standard", "pioneer", "modern", "legacy", "vintage", "pauper",
    "commander", "duel", "paupercommander", "brawl", "standardbrawl",
    "historic", "timeless", "alchemy", "explorer", "premodern", "oldschool",
)


class ScryfallError(Exception):
    pass


class ScryfallClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            base_url=API_BASE,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=20.0,
            transport=transport,
        )
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._cache: dict[str, tuple[float, Any]] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---------------------------------------------------------------- core
    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                       json: Any = None) -> dict[str, Any] | None:
        """Return the decoded JSON, or None on 404. Raises ScryfallError otherwise."""
        cache_key = f"{method} {path} {sorted((params or {}).items())} {json}"
        cached = self._cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < CACHE_TTL:
            return cached[1]

        async with self._lock:
            wait = MIN_INTERVAL - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                response = await self._client.request(method, path, params=params, json=json)
            finally:
                self._last_request = time.monotonic()

        if response.status_code == 404:
            data = None
        elif response.status_code >= 400:
            detail = ""
            try:
                detail = response.json().get("details", "")
            except ValueError:
                pass
            raise ScryfallError(f"Scryfall {response.status_code}: {detail or response.text[:200]}")
        else:
            data = response.json()

        if len(self._cache) > 5000:
            self._cache.clear()
        self._cache[cache_key] = (time.monotonic(), data)
        return data

    # ------------------------------------------------------------- queries
    async def search(self, query: str, *, lang: str | None = None, limit: int = 10,
                     order: str = "edhrec") -> dict[str, Any]:
        """Full Scryfall search syntax. With lang='it', prefer Italian printings."""
        attempts = []
        if lang and lang != "en":
            attempts.append((f"({query}) lang:{lang}", "cards"))
        attempts.append((query, "cards"))

        for q, unique in attempts:
            data = await self._request("GET", "/cards/search",
                                       params={"q": q, "unique": unique, "order": order})
            if data and data.get("data"):
                cards = data["data"][: max(1, limit)]
                return {
                    "query_used": q,
                    "total_cards": data.get("total_cards", len(cards)),
                    "cards": [summarize(card) for card in cards],
                }
        return {"query_used": attempts[-1][0], "total_cards": 0, "cards": []}

    async def named(self, name: str) -> dict[str, Any] | None:
        """Resolve a card by English (fuzzy) or Italian printed name. Returns the English card."""
        card = await self._request("GET", "/cards/named", params={"fuzzy": name})
        if card:
            return card
        # Not an English name: look for an Italian (or other language) printing.
        for q in (f'"{name}" lang:it', f'"{name}" lang:any'):
            data = await self._request("GET", "/cards/search",
                                       params={"q": q, "unique": "prints",
                                               "include_multilingual": "true"})
            if data and data.get("data"):
                printing = data["data"][0]
                oracle_id = printing.get("oracle_id")
                if oracle_id:
                    # Canonical English card for oracle text and legalities.
                    english = await self._request("GET", "/cards/search",
                                                  params={"q": f"oracleid:{oracle_id}", "unique": "cards"})
                    if english and english.get("data"):
                        return english["data"][0]
                return printing
        return None

    async def italian_name(self, english_name: str) -> str | None:
        """Most common Italian printed name (ignores Universes Beyond flavor-name printings)."""
        data = await self._request("GET", "/cards/search",
                                   params={"q": f'!"{english_name}" lang:it', "unique": "prints"})
        if not data or not data.get("data"):
            return None
        names: Counter[str] = Counter()
        for printing in data["data"]:
            if printing.get("flavor_name"):
                continue
            printed = printing.get("printed_name") or _faces_join(printing, "printed_name")
            if printed:
                names[printed] += 1
        return names.most_common(1)[0][0] if names else None

    async def rulings(self, card_id: str) -> list[dict[str, str]]:
        data = await self._request("GET", f"/cards/{card_id}/rulings")
        return [
            {"date": r.get("published_at", ""), "source": r.get("source", ""), "text": r.get("comment", "")}
            for r in (data or {}).get("data", [])
        ]

    async def collection(self, names: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Resolve many names at once. Returns ({requested_name: raw_card}, not_found)."""
        unique_names = list(dict.fromkeys(n for n in names if n))
        found: dict[str, dict[str, Any]] = {}
        missing: list[str] = []

        for start in range(0, len(unique_names), COLLECTION_CHUNK):
            chunk = unique_names[start:start + COLLECTION_CHUNK]
            data = await self._request("POST", "/cards/collection",
                                       json={"identifiers": [{"name": n} for n in chunk]})
            by_name: dict[str, dict[str, Any]] = {}
            for card in (data or {}).get("data", []):
                by_name[_key(card.get("name", ""))] = card
                for face in card.get("card_faces") or []:
                    by_name.setdefault(_key(face.get("name", "")), card)
            for name in chunk:
                card = by_name.get(_key(name))
                if card:
                    found[name] = card
                else:
                    missing.append(name)

        # Second chance for split/DFC spellings and Italian names.
        still_missing: list[str] = []
        for name in missing:
            card = await self.named(name)
            if card:
                found[name] = card
            else:
                still_missing.append(name)
        return found, still_missing


# -------------------------------------------------------------- helpers
def _key(name: str) -> str:
    return " ".join(name.lower().split())


def _faces_join(card: dict[str, Any], field: str) -> str | None:
    values = [f.get(field) for f in card.get("card_faces") or [] if f.get(field)]
    return " // ".join(values) if values else None


def to_engine_card(card: dict[str, Any]) -> dict[str, Any]:
    """Convert a raw Scryfall card to the dict shape used by game_engine."""
    lang = str(card.get("lang") or "en").lower()
    row = extract_card(card, {lang}) or {}
    return row


def summarize(card: dict[str, Any]) -> dict[str, Any]:
    """Compact card view for the model: enough to reason, small enough to list."""
    legalities = card.get("legalities") or {}
    lang = card.get("lang", "en")
    summary: dict[str, Any] = {
        "name": card.get("name"),
        "mana_cost": card.get("mana_cost") or _faces_join(card, "mana_cost"),
        "cmc": card.get("cmc"),
        "type_line": card.get("type_line") or _faces_join(card, "type_line"),
        "oracle_text": card.get("oracle_text") or _faces_join(card, "oracle_text"),
        "color_identity": card.get("color_identity") or [],
        "legal_in": [f for f in KEY_FORMATS if legalities.get(f) == "legal"],
        "banned_in": [f for f in KEY_FORMATS if legalities.get(f) == "banned"],
        "restricted_in": [f for f in KEY_FORMATS if legalities.get(f) == "restricted"],
        "set": card.get("set"),
        "rarity": card.get("rarity"),
        "scryfall_uri": card.get("scryfall_uri"),
    }
    for field in ("power", "toughness", "loyalty", "defense"):
        if card.get(field) is not None:
            summary[field] = card[field]
    if lang != "en":
        summary["lang"] = lang
        summary["printed_name"] = card.get("printed_name") or _faces_join(card, "printed_name")
        summary["printed_type_line"] = card.get("printed_type_line") or _faces_join(card, "printed_type_line")
        summary["printed_text"] = card.get("printed_text") or _faces_join(card, "printed_text")
    prices = card.get("prices") or {}
    if prices.get("eur"):
        summary["price_eur"] = prices["eur"]
    return {k: v for k, v in summary.items() if v not in (None, "", [])}
