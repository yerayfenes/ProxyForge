"""Offline regression tests for Archidekt imports and Soriano duplex PDFs."""
import re

import pytest

from mocks import CARD_BACK_PNG, CARD_PNG, FakeStrategy
from src.archidekt import deck_id, parse_archidekt
from src.exporter import Exporter, _mm_to_pt
from src.models import DeckCard, ResolvedCard
from src.parser import parse_deck_text
from src.pdf import PdfWriter


def test_archidekt_url():
    assert deck_id("https://archidekt.com/decks/29377381/manaburn?x=1") == "29377381"
    assert deck_id("29377381") == "29377381"
    with pytest.raises(ValueError):
        deck_id("https://example.com/decks/29377381")
    with pytest.raises(ValueError):
        deck_id("https://archidekt.com.evil.example/decks/29377381")


def test_archidekt_keeps_printings_and_excludes_non_deck_categories():
    def entry(name, category, quantity, number, modifier="Normal"):
        return {
            "quantity": quantity, "categories": [category], "modifier": modifier,
            "card": {"oracleCard": {"name": name}, "edition": {"editioncode": "m21"},
                     "collectorNumber": number},
        }
    payload = {
        "name": "Deck",
        "categories": [{"name": "Maybe", "includedInDeck": False},
                       {"name": "Commander", "includedInDeck": True}],
        "cards": [entry("Commander", "Commander", 1, "123"),
                  entry("Island", "Land", 99, "265", "Foil"),
                  entry("Bolt", "Maybe", 1, "1"),
                  entry("Shock", "Sideboard", 1, "2")],
    }
    name, text = parse_archidekt(payload)
    assert name == "Deck"
    assert text == "1 Commander (m21) 123\n99 Island (m21) 265"
    assert sum(c.quantity for c in parse_deck_text(text)) == 100
    assert "99 Island (m21) 265 *F*" in parse_archidekt(payload, True)[1]


def test_soriano_geometry_and_duplex_order(tmp_path, monkeypatch):
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True,
                        default_back=CARD_BACK_PNG)
    geo = exporter._page_geometry()
    assert (geo.cols, geo.rows) == (3, 3)
    assert geo.bleed == pytest.approx(_mm_to_pt(2))
    assert geo.gap == pytest.approx(_mm_to_pt(5))
    assert geo.start_x >= _mm_to_pt(5)
    assert geo.start_y >= _mm_to_pt(5)
    placed = []
    original = exporter._card_ops

    def track(writer, geometry, image, col, row, tone, image_geometry=None):
        placed.append((image, col, row))
        return original(writer, geometry, image, col, row, tone, image_geometry)

    monkeypatch.setattr(exporter, "_card_ops", track)
    item = ResolvedCard(card=DeckCard(quantity=10, name="Bolt"), front_path=CARD_PNG)
    paths = exporter.render_pdfs("deck", [item])
    assert len(paths) == 1
    assert paths[0].name == "soriano_deck.pdf"
    assert len(re.findall(rb"/Type\s*/Page(?!s)", paths[0].read_bytes())) == 4
    assert placed[0] == (CARD_PNG, 0, 0)
    assert placed[9] == (CARD_BACK_PNG, 2, 0)
    assert placed[18:] == [(CARD_PNG, 0, 0), (CARD_BACK_PNG, 2, 0)]


def test_soriano_refuses_missing_back(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True)
    item = ResolvedCard(card=DeckCard(quantity=1, name="Bolt"), front_path=CARD_PNG)
    with pytest.raises(ValueError, match="Missing back"):
        exporter.render_pdfs("deck", [item])


def test_soriano_refuses_missing_front(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True,
                        default_back=CARD_BACK_PNG)
    item = ResolvedCard(card=DeckCard(quantity=1, name="Bolt"))
    with pytest.raises(ValueError, match="Missing front"):
        exporter.render_pdfs("deck", [item])
