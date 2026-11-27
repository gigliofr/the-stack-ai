"""Parse pasted decklists (Archidekt, Moxfield, MTG Arena, plain text)."""

from __future__ import annotations

import re
from typing import Any

QTY = re.compile(r"^\s*(\d+)\s*x?\s+(.+)$", re.IGNORECASE)
SET_SUFFIX = re.compile(r"\s+\([A-Za-z0-9]{2,6}\)(\s+[\w★\-]+)?.*$")
TAGS = re.compile(r"\s*[\[{].*$")
FOIL = re.compile(r"\s+\*[A-Z]+\*\s*$")

COMMANDER_HEADERS = {"commander", "comandante", "comandanti", "commanders"}
MAIN_HEADERS = {"deck", "mainboard", "main", "mazzo"}
SKIP_HEADERS = {"sideboard", "maybeboard", "considering", "tokens", "token", "companion"}


def _clean_name(raw: str) -> str:
    name = TAGS.sub("", raw)
    name = SET_SUFFIX.sub("", name)
    name = FOIL.sub("", name)
    return " ".join(name.split()).strip()


def parse_decklist(text: str) -> dict[str, Any]:
    """Return {"deck": [{"name", "count"}], "commanders": [...], "skipped_lines": [...]}."""
    deck: dict[str, int] = {}
    commanders: list[str] = []
    skipped: list[str] = []
    section = "main"

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("//", "#")):
            continue
        header = line.rstrip(":").strip().lower()
        header = re.sub(r"\s*\(\d+\)$", "", header)  # "Commander (1)"
        if header in COMMANDER_HEADERS:
            section = "commander"
            continue
        if header in MAIN_HEADERS:
            section = "main"
            continue
        if header in SKIP_HEADERS:
            section = "skip"
            continue
        if section == "skip":
            continue

        match = QTY.match(line)
        count, rest = (int(match.group(1)), match.group(2)) if match else (1, line)
        is_commander_tag = bool(re.search(r"\[[^\]]*commander", rest, re.IGNORECASE))
        name = _clean_name(rest)
        if not name:
            skipped.append(raw_line)
            continue

        if section == "commander" or is_commander_tag:
            if name not in commanders:
                commanders.append(name)
            continue
        deck[name] = deck.get(name, 0) + count

    return {
        "deck": [{"name": n, "count": c} for n, c in deck.items()],
        "commanders": commanders,
        "skipped_lines": skipped,
    }
