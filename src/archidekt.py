"""Import public Archidekt decks without losing the selected printing."""
from __future__ import annotations

import re
from urllib.parse import urlparse

import requests


def deck_id(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        return value
    url = urlparse(value if "://" in value else "https://" + value)
    if url.scheme not in ("http", "https") or url.netloc.lower() not in (
        "archidekt.com", "www.archidekt.com"
    ):
        raise ValueError("Enter a public Archidekt deck URL or numeric ID.")
    match = re.fullmatch(r"/(?:api/)?decks/([0-9]+)(?:/[^/]*)?/?", url.path)
    if not match:
        raise ValueError("Invalid Archidekt deck URL.")
    return match.group(1)


def parse_archidekt(payload: dict, preserve_foil: bool = False) -> tuple[str, str]:
    """Return deck name and ProxyForge text, with exact edition annotations."""
    included = {
        c["name"]: c.get("includedInDeck", True)
        for c in payload.get("categories", [])
    }
    lines = []
    for entry in payload["cards"]:
        categories = entry.get("categories") or []
        if categories and not any(
            included.get(c, True) and c.casefold() not in ("sideboard", "maybeboard")
            for c in categories
        ):
            continue
        quantity = int(entry["quantity"])
        if quantity <= 0:
            continue
        card = entry["card"]
        name = card["oracleCard"]["name"]
        edition = card["edition"]["editioncode"]
        number = str(card["collectorNumber"])
        if not name or not edition or not number:
            raise ValueError("An Archidekt entry is missing its printing information.")
        suffix = " *F*" if preserve_foil and entry.get("modifier", "").lower() == "foil" else ""
        lines.append(f"{quantity} {name} ({edition}) {number}{suffix}")
    if not lines:
        raise ValueError("The Archidekt deck has no included cards.")
    return payload.get("name") or "archidekt", "\n".join(lines)


def import_archidekt(value: str, preserve_foil: bool = False) -> tuple[str, str]:
    identifier = deck_id(value)
    try:
        response = requests.get(
            f"https://archidekt.com/api/decks/{identifier}/",
            headers={"Accept": "application/json", "User-Agent": "ProxyForge/1.0"},
            timeout=30,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError(f"Archidekt returned HTTP {response.status_code}; check that the deck is public.")
        return parse_archidekt(response.json(), preserve_foil)
    except (requests.RequestException, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Could not import Archidekt deck: {exc}") from exc
