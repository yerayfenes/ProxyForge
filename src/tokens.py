"""Estimate playable token supplies using Scryfall's related-card data."""
from __future__ import annotations

import re
import time
from collections import defaultdict

import requests

from .models import DeckCard
from .strategies.mtg import _printing_target

STANDARD_TOKENS = ("Treasure", "Food", "Clue", "Blood", "Map", "Powerstone",
                   "Gold", "Incubator", "Junk", "Copy")
def reserve_for_sources(count: int) -> int:
    """Small physical reserve: count generator copies, not potential triggers."""
    if count <= 2:
        return 1
    if count <= 4:
        return 3
    if count <= 7:
        return 4
    return 5


def estimate_copies(text: str, quantity: int, token_name: str) -> int:
    """Compatibility helper for a single source; effects never multiply stock."""
    return reserve_for_sources(quantity)


class ScryfallTokens:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "ProxyForge/1.0", "Accept": "application/json"})
        self.last = 0.0

    def request(self, method, path, **kwargs):
        delay = 0.12 - (time.monotonic() - self.last)
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()
        response = self.session.request(method, "https://api.scryfall.com" + path, timeout=30, **kwargs)
        response.raise_for_status()
        return response.json()

    def collection(self, identifiers):
        result = []
        missing = []
        for start in range(0, len(identifiers), 75):
            response = self.request("POST", "/cards/collection",
                                    json={"identifiers": identifiers[start:start+75]})
            result.extend(response.get("data", []))
            missing.extend(response.get("not_found", []))
        return result, missing


def _signature(card):
    def face(c):
        return (c.get("name"), c.get("type_line"), c.get("oracle_text"),
                c.get("power"), c.get("toughness"), tuple(c.get("colors") or []))
    return tuple(face(c) for c in card.get("card_faces") or [card])


def _reference(card):
    return f"{card['name']} ({card['set']}) {card['collector_number']}"


def discover_tokens(cards, client=None):
    """Return recommended double-sided token entries plus review warnings.

    Each small reserve is counted as a front; bonus reverse faces do not reduce
    the number of copies available simultaneously. Count each generator once
    per rules-equivalent token type, even if it links several printings. Real double-faced tokens
    use their own reverse. Different token types with the same name are
    distinguished by their rules and stats.
    """
    client = client or ScryfallTokens()
    quantities = defaultdict(int)
    identifiers = {}
    warnings = []
    for card in cards:
        name, edition, number = _printing_target(card.name, card.art)
        key = (edition.lower(), str(number).lower()) if edition and number else (name.casefold(),)
        identifiers[key] = {"set": edition.lower(), "collector_number": str(number)} if edition and number else {"name": name}
        quantities[key] += card.quantity
    data, missing = client.collection(list(identifiers.values()))
    if missing:
        warnings.append(f"Scryfall no encontró {len(missing)} cartas para analizar tokens.")
    parts = defaultdict(set)
    fallback = defaultdict(set)
    source_counts = {}
    for card in data:
        key = (card.get("set", "").lower(), str(card.get("collector_number", "")).lower())
        quantity = quantities.get(key, quantities.get((card.get("name", "").casefold(),), 1))
        text = " ".join([card.get("oracle_text") or ""] +
                        [f.get("oracle_text") or "" for f in (card.get("card_faces") or [])])
        source = card.get("id") or key
        source_counts[source] = quantity
        linked = [p for p in (card.get("all_parts") or []) if p.get("component") == "token" or
                  "emblem" in p.get("type_line", "").lower()]
        for part in linked:
            if part.get("id") and part["id"] != card.get("id"):
                parts[part["id"]].add(source)
        if re.search(r"create.*(?:copy|copies) .*token|create.*token.*cop(?:y|ies)", text, re.I):
            warnings.append(f"{card.get('name')}: fichas de copia variables; revisa si necesitas comodines.")
        if not linked and re.search(r"creat[^.\n]*token", text, re.I):
            warnings.append(f"{card.get('name')}: crea fichas sin relación identificada; revisa manualmente.")
        # Fallback for common named tokens when the related-card metadata is incomplete.
        linked_names = " ".join(p.get("name", "") for p in linked).lower()
        for name in STANDARD_TOKENS:
            if name.lower() in linked_names:
                continue
            if re.search(r"creat[^.\n]*\b" + name + r"\b[^.\n]*token", text, re.I) or (
                name == "Copy" and re.search(r"creat[^.\n]*token[^.\n]*cop(?:y|ies)", text, re.I)
            ):
                fallback[name].add(source)
    tokens, missing_tokens = client.collection([{"id": identifier} for identifier in parts]) if parts else ([], [])
    for name, sources in fallback.items():
        try:
            response = client.request("GET", "/cards/search", params={
                "q": f't:token !"{name}"', "unique": "prints", "order": "released", "dir": "desc"
            })
            token = next(c for c in response["data"] if c.get("set") and c.get("collector_number") is not None)
            if token["id"] not in parts:
                tokens.append(token)
            parts[token["id"]].update(sources)
        except (requests.RequestException, KeyError, StopIteration, AttributeError):
            warnings.append(f"No se encontró una ficha oficial de {name}; añade una manualmente.")
    if not tokens:
        return [], list(dict.fromkeys(warnings))
    if missing_tokens:
        warnings.append(f"No se encontraron {len(missing_tokens)} fichas relacionadas.")
    unique = {}
    for card in tokens:
        if not card.get("set") or card.get("collector_number") is None:
            continue
        signature = _signature(card)
        if signature not in unique:
            unique[signature] = [card, set()]
        unique[signature][1].update(parts[card["id"]])
    def reserve(card, sources):
        # Reference aids and emblems need only one physical copy by default.
        kind = (card.get("type_line") or "").casefold()
        if "emblem" in kind or kind.strip() in ("card", "dungeon") or card.get("name", "").split(" // ")[0] == "The Ring":
            return 1
        return reserve_for_sources(sum(source_counts[source] for source in sources))

    result = []
    singles = [(card, reserve(card, sources)) for card, sources in unique.values()
               if card.get("layout") != "double_faced_token"]
    for card, sources in unique.values():
        if card.get("layout") == "double_faced_token":
            # Official two-face print: Scryfall guarantees the actual reverse.
            result.append(DeckCard(name=_reference(card), quantity=reserve(card, sources),
                                   art=f"scryfall:{card['set']}:{card['collector_number']}", requires_back=True))
    for i, (card, qty) in enumerate(singles):
        other = singles[(i + 1) % len(singles)][0]
        result.append(DeckCard(name=_reference(card), quantity=qty,
                               back_name=_reference(other)))
    return result, list(dict.fromkeys(warnings))


def custom_token_name(name):
    """Explicit local-only token identity, including rules/stats in its label."""
    return bool(name and name.casefold().startswith("custom:"))


def parse_token_list(text):
    """One reference per line; optional positive quantity; slashes are literal."""
    if not isinstance(text, str) or len(text) > 40000:
        raise ValueError("Lista de fichas no válida.")
    result = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.fullmatch(r"(\d+)\s+(.+)", line)
        quantity, name = (int(match[1]), match[2].strip()) if match else (1, line)
        if not 1 <= quantity <= 999 or len(name) > 250 or any(ord(c) < 32 for c in name):
            raise ValueError(f"Ficha o cantidad no válida: {line}")
        if custom_token_name(name):
            label = name.split(":", 1)[1].strip()
            if not label:
                raise ValueError("Escribe un nombre después de custom:.")
            name = "custom: " + label
        result.append((name, quantity))
    if len(result) > 200 or sum(q for _, q in result) > 3000:
        raise ValueError("Máximo 200 líneas y 3000 fichas.")
    return result


def pair_token_entries(entries):
    """Preserve every requested front; use only other requested single faces.

    True physical two-face tokens are atomic. Pair after resolving independent
    faces, so a failed image never silently becomes a common reverse.
    """
    singles = [item for item in entries if not item.card.requires_back]
    result = []
    for i, item in enumerate(singles):
        other = singles[(i + 1) % len(singles)]
        card = item.card.model_copy(update={
            "back_name": other.card.name, "back_art": other.card.art,
            "back_search_name": other.card.search_name, "front_only": False})
        result.append(item.model_copy(update={"card": card, "back_path": other.front_path}))
    return [item for item in entries if item.card.requires_back] + result
