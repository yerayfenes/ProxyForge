"""Public Moxfield deck import, preserving edition and collector number."""
from __future__ import annotations

import re
from urllib.parse import urlparse

import requests


def moxfield_id(value: str) -> str:
    url = urlparse(value.strip() if "://" in value else "https://" + value.strip())
    if url.scheme not in ("http", "https") or url.netloc.lower() not in ("moxfield.com", "www.moxfield.com"):
        raise ValueError("Introduce una URL pública de Moxfield.")
    match = re.fullmatch(r"/decks/([A-Za-z0-9_-]+)/?", url.path)
    if not match:
        raise ValueError("URL de Moxfield no válida.")
    return match.group(1)


def parse_moxfield(payload: dict) -> tuple[str, str]:
    boards = payload.get("boards") or payload
    lines = []
    for board_name in ("commanders", "mainboard", "companions"):
        board = boards.get(board_name) or {}
        entries = board.get("cards", board)
        for entry in entries.values():
            card = entry["card"]
            name = card["name"]
            edition = card.get("set") or card.get("setCode")
            number = card.get("cn") or card.get("collector_number") or card.get("collectorNumber")
            quantity = int(entry["quantity"])
            if not edition or number is None:
                raise ValueError(f"Falta la edición de {name} en Moxfield.")
            if quantity > 0:
                lines.append(f"{quantity} {name} ({edition}) {number}")
    if not lines:
        raise ValueError("El mazo de Moxfield no contiene cartas.")
    return payload.get("name") or "moxfield", "\n".join(lines)


def import_moxfield(value: str) -> tuple[str, str]:
    identifier = moxfield_id(value)
    errors = []
    for version in ("v3", "v2"):
        try:
            response = requests.get(
                f"https://api2.moxfield.com/{version}/decks/all/{identifier}",
                headers={"Accept": "application/json", "User-Agent": "ProxyForge/1.0"},
                timeout=30, allow_redirects=False,
            )
            if response.status_code == 200:
                return parse_moxfield(response.json())
            errors.append(str(response.status_code))
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(str(exc))
    raise ValueError("No se pudo importar Moxfield (mazo privado o API no disponible). "
                     "Puedes pegar su exportación de texto. " + "; ".join(errors))


def import_deck_url(value: str) -> tuple[str, str]:
    from .archidekt import import_archidekt
    url = urlparse(value.strip() if "://" in value else "https://" + value.strip())
    if url.netloc.lower() in ("moxfield.com", "www.moxfield.com"):
        return import_moxfield(value)
    return import_archidekt(value)
