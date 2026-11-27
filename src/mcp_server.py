#!/usr/bin/env python3
"""The Stack MTG - MCP server exposing Magic: The Gathering tools to an LLM.

Tools:
  - search_cards / get_card : live Scryfall data, Italian names supported
  - get_rule / search_rules : Comprehensive Rules by number or keyword
  - validate_deck           : legality, Commander checks, composition, power level

Run locally:   python -m src.mcp_server
Environment:   HOST (0.0.0.0), PORT (8080), MCP_PATH (/mcp),
               ALLOWED_HOSTS (comma-separated public hostnames, e.g. mtg.example.com),
               MCP_API_KEY (required secret: 'Authorization: Bearer <key>' or 'X-API-Key')
"""

from __future__ import annotations

import hmac
import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from src.decklist import parse_decklist
from src.game_engine import FORMAT_RULES, validate_deck as engine_validate_deck
from src.rules_index import get_index, start_auto_update
from src.scryfall import ScryfallClient, ScryfallError, summarize, to_engine_card

INSTRUCTIONS = """\
Strumenti per Magic: The Gathering. Regole d'uso:
- Non citare mai una carta senza averla verificata con search_cards o get_card: \
se uno strumento non la trova, dillo invece di inventarla.
- Con l'utente usa i nomi italiani delle carte (campo printed_name o name_it), \
indicando il nome inglese tra parentesi quando serve chiarezza.
- Per domande di regole cita il numero della regola (es. 702.19b) ottenuto da \
get_rule o search_rules; search_rules vuole parole chiave in inglese.
- Per legalità, color identity e conteggi di un mazzo usa validate_deck invece di \
calcolarli a mente.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

mcp = MCPServer(name="the-stack-mtg", title="The Stack MTG", instructions=INSTRUCTIONS, version="0.2.0")
_scryfall: ScryfallClient | None = None


def scryfall() -> ScryfallClient:
    global _scryfall
    if _scryfall is None:
        _scryfall = ScryfallClient()
    return _scryfall


def _error(message: str) -> dict[str, Any]:
    return {"error": message}


@mcp.tool(annotations=READ_ONLY)
async def search_cards(query: str, lingua: str = "it", limit: int = 10) -> dict[str, Any]:
    """Cerca carte su Scryfall con la sintassi completa di Scryfall.

    Esempi di query: 'o:"draw a card" c:u t:creature', 'id<=bg t:land',
    'f:commander otag:ramp cmc<=2', 'set:blb t:legendary'. La query si scrive in
    inglese (parole chiave del testo oracle); con lingua="it" i risultati
    privilegiano le stampe italiane e includono printed_name/printed_text.
    limit: massimo 25 risultati.
    """
    try:
        return await scryfall().search(query, lang=lingua or None, limit=min(max(limit, 1), 25))
    except ScryfallError as exc:
        return _error(str(exc))


@mcp.tool(annotations=READ_ONLY)
async def get_card(name: str, include_rulings: bool = False) -> dict[str, Any]:
    """Dettagli di una carta dato il nome inglese o italiano (ricerca tollerante).

    Restituisce testo oracle, legalità per formato, color identity, prezzo EUR
    se disponibile, il nome italiano (name_it) e opzionalmente i ruling ufficiali.
    """
    try:
        card = await scryfall().named(name)
        if card is None:
            return _error(f"Nessuna carta trovata per '{name}'.")
        result = summarize(card)
        result["name_it"] = await scryfall().italian_name(card["name"])
        if include_rulings and card.get("id"):
            result["rulings"] = await scryfall().rulings(card["id"])
        return result
    except ScryfallError as exc:
        return _error(str(exc))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_rule(number: str) -> dict[str, Any]:
    """Testo di una regola delle Comprehensive Rules dato il numero.

    Esempi: '702.19' (Trample con tutte le sottoregole), '702.19b', '903' (Commander).
    Accetta anche un termine del glossario (es. 'Color Identity').
    """
    index = get_index()
    result = index.get_rule(number)
    if result["found"]:
        return result
    glossary = index.get_glossary(number)
    if glossary["found"]:
        return glossary
    return _error(f"Regola o termine '{number}' non trovato. Prova search_rules.")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_rules(query: str, limit: int = 8) -> dict[str, Any]:
    """Cerca nelle Comprehensive Rules e nel glossario per parole chiave in inglese.

    Esempio: 'trample deathtouch lethal damage'. Restituisce numeri di regola e
    testo; usa poi get_rule per leggere una regola completa.
    """
    index = get_index()
    return {
        "rules_effective_date": index.effective_date,
        "results": index.search(query, limit=min(max(limit, 1), 20)),
    }


@mcp.tool(annotations=READ_ONLY)
async def validate_deck(decklist: str, format: str = "commander", commander: str = "") -> dict[str, Any]:
    """Valida un mazzo: legalità, copie, dimensione, color identity e comandanti.

    decklist: lista incollata (export di Archidekt, Moxfield, MTG Arena o righe
    '1 Sol Ring'); il comandante viene riconosciuto dalla sezione 'Commander' o
    dal tag [Commander]. commander: opzionale, nomi separati da '/' se partner.
    Per i formati Commander aggiunge composizione (terre, ramp, pescate,
    rimozioni, wipe) e una stima del power level.
    """
    fmt = format.strip().lower().replace(" ", "")
    if fmt not in FORMAT_RULES:
        return _error(f"Formato non supportato: {format}. Supportati: {', '.join(sorted(FORMAT_RULES))}.")

    parsed = parse_decklist(decklist)
    commanders = [c.strip() for c in commander.split("/") if c.strip()] or parsed["commanders"]
    names = [row["name"] for row in parsed["deck"]] + commanders
    if not names:
        return _error("Nessuna carta riconosciuta nella lista.")

    try:
        found, missing = await scryfall().collection(names)
    except ScryfallError as exc:
        return _error(str(exc))

    resolved = {name: to_engine_card(card) for name, card in found.items()}
    result = engine_validate_deck(
        parsed["deck"],
        fmt=fmt,
        commander=" / ".join(commanders) or None,
        resolver=lambda name: resolved.get(name) or None,
    )
    result["parsed"] = {
        "cards": len(parsed["deck"]),
        "commanders": commanders,
        "not_found": missing,
        "skipped_lines": parsed["skipped_lines"][:10],
    }
    return result


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):  # noqa: ANN001 - Starlette request
    from starlette.responses import JSONResponse

    index = get_index()
    return JSONResponse({"status": "ok", "rules_effective_date": index.effective_date,
                         "rules_source": index.source})


class ApiKeyMiddleware:
    """Require a shared secret on every MCP request (health check stays open).

    Accepted as ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``.
    Disabled when MCP_API_KEY is empty, so local runs stay simple.
    """

    def __init__(self, app, api_key: str, protected_prefix: str) -> None:  # noqa: ANN001
        self.app = app
        self.api_key = api_key.encode()
        self.prefix = protected_prefix

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope["type"] == "http" and self.api_key and scope.get("path", "").startswith(self.prefix):
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            supplied = headers.get("x-api-key", "")
            auth = headers.get("authorization", "")
            if not supplied and auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
            if not hmac.compare_digest(supplied.encode(), self.api_key):
                from starlette.responses import JSONResponse

                response = JSONResponse({"error": "unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app():  # noqa: ANN201 - Starlette/ASGI app
    host = os.environ.get("HOST", "0.0.0.0")
    path = os.environ.get("MCP_PATH", "/mcp")
    allowed = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed + ["127.0.0.1:*", "localhost:*", "127.0.0.1", "localhost"],
        allowed_origins=["https://claude.ai", "https://claude.com"] + [f"https://{h}" for h in allowed],
    )
    app = mcp.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        json_response=True,
        transport_security=security,
        host=host,
    )
    return ApiKeyMiddleware(app, os.environ.get("MCP_API_KEY", ""), path)


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    if os.environ.get("RULES_AUTO_UPDATE", "1") != "0":
        start_auto_update()
    if not os.environ.get("MCP_API_KEY"):
        print("WARNING: MCP_API_KEY non impostata: l'endpoint MCP non richiede autenticazione.")
    uvicorn.run(build_app(), host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
