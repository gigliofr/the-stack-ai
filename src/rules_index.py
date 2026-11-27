"""Comprehensive Rules lookup without embeddings.

Parses docs/rules.txt into numbered rules (e.g. 702.19b) and glossary entries,
then serves exact lookups by rule number and keyword search (BM25). Uses only
the standard library, so it costs a few MB of RAM instead of a model.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "docs" / "rules.txt"

RULE_LINE = re.compile(r"^(\d{3}(?:\.\d+[a-z]?)?)\.?\s+(.+)$")
CHAPTER_LINE = re.compile(r"^(\d)\.\s+(.+)$")
TOKEN = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
    "has", "have", "if", "in", "is", "it", "its", "of", "on", "or", "that", "the", "this",
    "to", "was", "what", "when", "which", "who", "with", "you", "your", "how", "i", "my",
}


@dataclass
class Entry:
    key: str            # rule number ("702.19b") or glossary term
    kind: str           # "rule" | "glossary"
    text: str
    tokens: Counter = field(default_factory=Counter)
    length: int = 0


def _tokenize(text: str) -> list[str]:
    words = TOKEN.findall(text.lower().replace("’", "'"))
    return [w for w in words if w not in STOPWORDS and len(w) > 1]


class RulesIndex:
    def __init__(self, path: Path = DEFAULT_RULES_PATH) -> None:
        raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        self.effective_date = ""
        match = re.search(r"effective as of ([A-Z][a-z]+ \d{1,2}, \d{4})", raw)
        if match:
            self.effective_date = match.group(1)

        lines = raw.split("\n")
        glossary_starts = [i for i, line in enumerate(lines) if line.strip() == "Glossary"]
        credits_starts = [i for i, line in enumerate(lines) if line.strip() == "Credits"]
        # First "Glossary"/"Credits" belong to the table of contents.
        body_start = credits_starts[0] + 1 if credits_starts else 0
        glossary_start = glossary_starts[-1] if len(glossary_starts) > 1 else len(lines)
        glossary_end = credits_starts[-1] if len(credits_starts) > 1 else len(lines)

        self.rules: dict[str, Entry] = {}
        self.order: list[str] = []
        self.chapters: dict[str, str] = {}
        self._parse_rules(lines[body_start:glossary_start])
        self.glossary: dict[str, Entry] = {}
        self._parse_glossary(lines[glossary_start + 1:glossary_end])

        self._entries = list(self.rules.values()) + list(self.glossary.values())
        for entry in self._entries:
            entry.tokens = Counter(_tokenize(f"{entry.key} {entry.text}"))
            entry.length = sum(entry.tokens.values())
        self._avg_len = sum(e.length for e in self._entries) / max(1, len(self._entries))
        df: Counter = Counter()
        for entry in self._entries:
            df.update(entry.tokens.keys())
        n = len(self._entries)
        self._idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    # ------------------------------------------------------------ parsing
    def _parse_rules(self, lines: list[str]) -> None:
        current: Entry | None = None
        for line in lines:
            line = line.strip()
            if not line:
                continue
            match = RULE_LINE.match(line)
            if match:
                number, text = match.groups()
                current = Entry(number, "rule", text)
                if number not in self.rules:
                    self.order.append(number)
                self.rules[number] = current
                continue
            chapter = CHAPTER_LINE.match(line)
            if chapter:
                self.chapters[chapter.group(1)] = chapter.group(2)
                current = None
                continue
            if current is not None:  # "Example:" lines and continuations
                current.text += "\n" + line

    def _parse_glossary(self, lines: list[str]) -> None:
        block: list[str] = []
        for line in lines + [""]:
            if line.strip():
                block.append(line.strip())
                continue
            if len(block) >= 2:
                term = block[0]
                self.glossary[term.lower()] = Entry(term, "glossary", "\n".join(block[1:]))
            block = []

    # ------------------------------------------------------------ queries
    def get_rule(self, number: str, max_chars: int = 8000) -> dict:
        number = number.strip().rstrip(".")
        if number not in self.rules:
            return {"found": False, "number": number}
        title = self.rules[number].text if re.fullmatch(r"\d{3}(\.\d+)?", number) else None
        parts = []
        for key in self.order:
            if key == number or key.startswith(number + ".") or (
                re.fullmatch(r"\d{3}\.\d+", number) and re.fullmatch(re.escape(number) + r"[a-z]", key)
            ):
                parts.append(f"{key} {self.rules[key].text}")
        text = "\n\n".join(parts)
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars].rsplit("\n\n", 1)[0]
        return {
            "found": True,
            "number": number,
            "title": title,
            "text": text,
            "truncated": truncated,
            "rules_effective_date": self.effective_date,
        }

    def get_glossary(self, term: str) -> dict:
        entry = self.glossary.get(term.strip().lower())
        if not entry:
            return {"found": False, "term": term}
        return {"found": True, "term": entry.key, "text": entry.text}

    def search(self, query: str, limit: int = 8) -> list[dict]:
        terms = _tokenize(query)
        if not terms:
            return []
        k1, b = 1.5, 0.75
        scored = []
        for entry in self._entries:
            score = 0.0
            for term in terms:
                tf = entry.tokens.get(term)
                if not tf:
                    continue
                norm = tf * (k1 + 1) / (tf + k1 * (1 - b + b * entry.length / self._avg_len))
                score += self._idf.get(term, 0.0) * norm
            if score:
                if entry.kind == "glossary" and entry.key.lower() in query.lower():
                    score *= 1.5
                scored.append((score, entry))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "kind": entry.kind,
                "ref": entry.key,
                "score": round(score, 2),
                "text": entry.text if len(entry.text) <= 900 else entry.text[:900] + "…",
            }
            for score, entry in scored[: max(1, limit)]
        ]


@lru_cache(maxsize=1)
def get_index(path: str = str(DEFAULT_RULES_PATH)) -> RulesIndex:
    return RulesIndex(Path(path))
