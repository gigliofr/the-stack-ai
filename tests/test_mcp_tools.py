"""Offline tests for the MCP tools (Scryfall is mocked)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

import src.mcp_server as server
from src.decklist import parse_decklist
from src.rules_index import get_index
from src.scryfall import ScryfallClient


def card(name, type_line, ci, oracle="", cmc=1, legal=("commander", "legacy", "vintage"),
         banned=(), lang="en", printed_name=None, faces=None):
    formats = ["standard", "modern", "legacy", "vintage", "commander", "pauper", "brawl"]
    legalities = {f: ("banned" if f in banned else "legal" if f in legal else "not_legal") for f in formats}
    data = {
        "id": f"id-{name}", "oracle_id": f"o-{name}", "name": name, "lang": lang, "layout": "normal",
        "type_line": type_line, "oracle_text": oracle, "color_identity": list(ci), "colors": list(ci),
        "cmc": cmc, "keywords": [], "legalities": legalities, "set": "tst", "rarity": "rare",
        "mana_cost": "{1}", "prices": {"eur": "1.00"}, "scryfall_uri": f"https://scryfall.com/{name}",
    }
    if printed_name:
        data["printed_name"] = printed_name
    if faces:
        data["card_faces"] = faces
        data.pop("oracle_text")
    return data


CARDS = {
    "Sisay, Weatherlight Captain": card("Sisay, Weatherlight Captain", "Legendary Creature — Human Soldier", "WUBRG",
                                        "Sisay gets +1/+1 for each color among other legendary permanents you control."),
    "Sol Ring": card("Sol Ring", "Artifact", "", "{T}: Add {C}{C}.", banned=("legacy",)),
    "Lightning Bolt": card("Lightning Bolt", "Instant", "R", "Lightning Bolt deals 3 damage to any target."),
    "Forest": card("Forest", "Basic Land — Forest", "G"),
    "Delver of Secrets // Insectile Aberration": card(
        "Delver of Secrets // Insectile Aberration", "Creature — Human Wizard // Creature — Human Insect", "U",
        faces=[{"name": "Delver of Secrets", "oracle_text": "At the beginning of your upkeep, look at the top card."},
               {"name": "Insectile Aberration", "oracle_text": "Flying"}]),
}
ITALIAN = {"Fulmine": "Lightning Bolt"}


def handler(request: httpx.Request) -> httpx.Response:
    url = urlparse(str(request.url))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    if url.path == "/cards/named":
        name = q.get("exact") or q.get("fuzzy")
        hit = next((c for n, c in CARDS.items() if n.lower().startswith(name.lower())), None)
        return httpx.Response(200, json=hit) if hit else httpx.Response(404, json={"details": "not found"})
    if url.path == "/cards/collection":
        body = json.loads(request.content)
        data, missing = [], []
        for ident in body["identifiers"]:
            hit = CARDS.get(ident["name"])
            (data.append(hit) if hit else missing.append(ident))
        return httpx.Response(200, json={"data": data, "not_found": missing})
    if url.path == "/cards/search":
        query = q["q"]
        if query.startswith("oracleid:"):
            hit = next((c for c in CARDS.values() if c["oracle_id"] == query.split(":", 1)[1]), None)
            return httpx.Response(200, json={"data": [hit], "total_cards": 1}) if hit else httpx.Response(404, json={})
        if query == '!"Lightning Bolt" lang:it':
            flavor = dict(CARDS["Lightning Bolt"], lang="it", printed_name="Emerita del Conflitto", flavor_name="X")
            plain = dict(CARDS["Lightning Bolt"], lang="it", printed_name="Fulmine")
            return httpx.Response(200, json={"data": [flavor, plain, plain], "total_cards": 3})
        for it_name, en_name in ITALIAN.items():
            if f'"{it_name}"' in query or f'!"{en_name}" lang:it' in query:
                printing = dict(CARDS[en_name], lang="it", printed_name=it_name)
                return httpx.Response(200, json={"data": [printing], "total_cards": 1})
        if "lang:" in query or '"' in query:
            return httpx.Response(404, json={"details": "no italian"})
        hits = [c for c in CARDS.values() if "t:land" not in query or "Land" in c["type_line"]]
        return httpx.Response(200, json={"data": hits, "total_cards": len(hits)})
    if url.path.endswith("/rulings"):
        return httpx.Response(200, json={"data": [{"published_at": "2020-01-01", "source": "wotc", "comment": "A ruling."}]})
    return httpx.Response(404, json={"details": "unknown"})


@pytest.fixture(autouse=True)
def mock_scryfall(monkeypatch):
    client = ScryfallClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "_scryfall", client)
    monkeypatch.setattr("src.scryfall.MIN_INTERVAL", 0)
    yield client


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- rules
def test_rules_lookup_by_number_includes_subrules():
    result = server.get_rule("702.19")
    assert result["found"] and result["title"] == "Trample"
    assert "702.19b" in result["text"] and "702.19d" in result["text"]
    assert "702.190" not in result["text"]


def test_rules_glossary_fallback_and_search():
    assert server.get_rule("Color Identity")["term"] == "Color Identity"
    refs = [r["ref"] for r in server.search_rules("trample blocked no creatures")["results"]]
    assert "702.19d" in refs[:3]
    assert get_index().effective_date


# ------------------------------------------------------------ decklists
def test_parse_archidekt_and_arena_formats():
    text = """Commander
1x Sisay, Weatherlight Captain (mh1) 29 [Commander{top}]
Deck
1x Sol Ring (c21) 263 [Ramp]
4 Lightning Bolt (2X2) 117 *F*
10 Forest
Sideboard
1 Counterspell
"""
    parsed = parse_decklist(text)
    assert parsed["commanders"] == ["Sisay, Weatherlight Captain"]
    assert {"name": "Sol Ring", "count": 1} in parsed["deck"]
    assert {"name": "Lightning Bolt", "count": 4} in parsed["deck"]
    assert all(row["name"] != "Counterspell" for row in parsed["deck"])


# -------------------------------------------------------------- scryfall
def test_get_card_by_italian_name_returns_english_oracle_and_name_it():
    result = run(server.get_card("Fulmine", include_rulings=True))
    assert result["name"] == "Lightning Bolt"
    assert result.get("lang", "en") == "en"  # canonical English card, not the Italian printing
    assert result["name_it"] == "Fulmine"  # flavor-name printings ignored
    assert result["rulings"][0]["text"] == "A ruling."


def test_search_falls_back_to_english_when_no_italian_printing():
    result = run(server.search_cards("t:land", lingua="it"))
    assert result["cards"] and result["query_used"] == "t:land"


def test_validate_commander_deck_catches_color_identity_and_size():
    deck = "Commander\n1 Sisay, Weatherlight Captain\nDeck\n1 Sol Ring\n1 Lightning Bolt\n1 Fulmine\n1 Delver of Secrets\n"
    result = run(server.validate_deck(deck, "commander"))
    assert result["valid"] is False
    assert result["stats"]["commanders"] == ["Sisay, Weatherlight Captain"]
    assert any("esattamente 100" in e for e in result["errors"])
    assert result["parsed"]["not_found"] == []
    # Fulmine and Lightning Bolt resolve to the same card -> singleton violation
    assert any("Lightning Bolt" in e and "copie" in e for e in result["errors"])


def test_validate_flags_banned_and_off_identity():
    deck = "1 Sol Ring\n1 Lightning Bolt\n"
    result = run(server.validate_deck(deck, "legacy"))
    assert any("Sol Ring" in e and "banlist" in e for e in result["errors"])
    result = run(server.validate_deck("1 Forest\n", "commander", commander="Delver of Secrets"))
    assert any("color identity" in e for e in result["errors"])


def test_unknown_format_and_missing_cards():
    assert "error" in run(server.validate_deck("1 Sol Ring", "nonexistent"))
    result = run(server.validate_deck("1 Carta Inventata\n", "modern"))
    assert result["parsed"]["not_found"] == ["Carta Inventata"]


# ------------------------------------------------------------- api key
def test_api_key_required_on_mcp_path_but_not_health(monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setenv("MCP_PATH", "/mcp-secret")
    monkeypatch.setenv("MCP_API_KEY", "s3cret")
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}}
    headers = {"Accept": "application/json, text/event-stream", "Host": "localhost"}
    with TestClient(server.build_app(), base_url="http://localhost") as client:
        assert client.get("/health").status_code == 200
        assert client.post("/mcp-secret", json=init, headers=headers).status_code == 401
        bad = dict(headers, Authorization="Bearer nope")
        assert client.post("/mcp-secret", json=init, headers=bad).status_code == 401
        ok = dict(headers, Authorization="Bearer s3cret")
        assert client.post("/mcp-secret", json=init, headers=ok).status_code == 200
        ok2 = dict(headers, **{"X-API-Key": "s3cret"})
        assert client.post("/mcp-secret", json=init, headers=ok2).status_code == 200


# ---------------------------------------------------------- rules update
def _rules_transport(text: str | None, link: str = "https://media.wizards.com/2026/downloads/MagicCompRules 20261114.txt"):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "magic.wizards.com":
            body = f'<a href="{link}">TXT</a>' if text is not None else "<html>no link</html>"
            return httpx.Response(200, text=body)
        if "MagicCompRules" in str(request.url):
            return httpx.Response(200, content=text.encode("cp1252", errors="replace"))
        return httpx.Response(404)
    return httpx.MockTransport(handle)


def test_rules_refresh_swaps_in_newer_version(monkeypatch):
    import src.rules_index as ri

    monkeypatch.setattr(ri, "_current", None)
    bundled = ri.DEFAULT_RULES_PATH.read_text(encoding="utf-8")
    newer = bundled.replace("effective as of February 27, 2026", "effective as of November 14, 2026")
    status = ri.refresh_rules(transport=_rules_transport(newer))
    assert "February 27, 2026 -> November 14, 2026" in status
    assert ri.get_index().effective_date == "November 14, 2026"
    assert ri.get_index().source == "downloaded"
    assert ri.get_index().get_rule("702.19")["found"]
    # same version again: no swap
    assert "up to date" in ri.refresh_rules(transport=_rules_transport(newer))


def test_rules_refresh_keeps_bundled_on_bad_download(monkeypatch):
    import src.rules_index as ri

    monkeypatch.setattr(ri, "_current", None)
    assert "no TXT link" in ri.refresh_rules(transport=_rules_transport(None))
    assert "incomplete" in ri.refresh_rules(transport=_rules_transport("garbage effective as of December 1, 2026"))
    assert ri.get_index().source == "bundled"
