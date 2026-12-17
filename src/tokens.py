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
NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
           "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def estimate_copies(text: str, quantity: int, token_name: str) -> int:
    """Practical reserve, not a maximum; X, loops and doublers are unbounded."""
    text = text.lower()
    name = token_name.lower().split(" // ")[0]
    clauses = [s for s in re.split(r"[.\n]", text) if "token" in s and "creat" in s]
    relevant = [s for s in clauses if name in s] or clauses
    amount = 1
    for clause in relevant:
        for word in re.findall(r"\bcreate\s+(a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d+|x)\b", clause):
            amount = max(amount, 6 if word == "x" else int(word) if word.isdigit() else NUMBERS[word])
        if re.search(r"for each|that many|twice|double|number of|\bx\b", clause):
            amount = max(amount, 6)
    if re.search(r"whenever|at the beginning|each time|\bcreate\b.*\bfor each\b|\{t\}:|\}:.*create", text):
        amount = max(4, amount * 2)
    return min(30, max(1, amount * quantity))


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

    Each estimate is reserved as a front; bonus reverse faces do not reduce
    the number of copies available simultaneously. Real double-faced tokens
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
    parts = defaultdict(int)
    fallback = defaultdict(int)
    doubler = False
    for card in data:
        key = (card.get("set", "").lower(), str(card.get("collector_number", "")).lower())
        quantity = quantities.get(key, quantities.get((card.get("name", "").casefold(),), 1))
        text = " ".join([card.get("oracle_text") or ""] +
                        [f.get("oracle_text") or "" for f in (card.get("card_faces") or [])])
        if re.search(r"twice that many tokens|double the number of tokens|twice as many tokens", text, re.I):
            doubler = True
        linked = [p for p in (card.get("all_parts") or []) if p.get("component") == "token" or
                  "emblem" in p.get("type_line", "").lower()]
        for part in linked:
            if part.get("id") and part["id"] != card.get("id"):
                parts[part["id"]] += estimate_copies(text, quantity, part.get("name", ""))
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
                fallback[name] += estimate_copies(text, quantity, name)
    tokens, missing_tokens = client.collection([{"id": identifier} for identifier in parts]) if parts else ([], [])
    for name, quantity in fallback.items():
        try:
            response = client.request("GET", "/cards/search", params={
                "q": f't:token !"{name}"', "unique": "prints", "order": "released", "dir": "desc"
            })
            token = next(c for c in response["data"] if c.get("set") and c.get("collector_number") is not None)
            if token["id"] not in parts:
                tokens.append(token)
            parts[token["id"]] += quantity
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
            unique[signature] = [card, 0]
        unique[signature][1] += parts[card["id"]] * (2 if doubler else 1)
    result = []
    singles = [(card, min(30, qty)) for card, qty in unique.values()
               if card.get("layout") != "double_faced_token"]
    for card, qty in unique.values():
        if card.get("layout") == "double_faced_token":
            # Official two-face print: Scryfall guarantees the actual reverse.
            result.append(DeckCard(name=_reference(card), quantity=min(30, qty),
                                   art=f"scryfall:{card['set']}:{card['collector_number']}", requires_back=True))
    for i, (card, qty) in enumerate(singles):
        other = singles[(i + 1) % len(singles)][0]
        result.append(DeckCard(name=_reference(card), quantity=qty,
                               back_name=_reference(other)))
    return result, list(dict.fromkeys(warnings))
