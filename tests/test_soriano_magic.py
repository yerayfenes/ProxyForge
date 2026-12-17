"""Offline coverage for the dedicated Magic/Soriano workflow."""
import pytest
from PIL import Image, ImageDraw

from src.models import DeckCard
from src.moxfield import moxfield_id, parse_moxfield
from src.pdf import _square_alpha_corners, _square_white_corners
from src.tokens import discover_tokens, estimate_copies


def test_moxfield_v2_v3():
    entry = {"quantity": 2, "card": {"name": "Island", "set": "m21", "cn": "265"}}
    leader = {"quantity": 1, "card": {"name": "Commander", "set": "cmm", "collectorNumber": "123"}}
    data = {"mainboard": {"a": entry}, "commanders": {"b": leader},
            "sideboard": {"a": entry}}
    expected = ("Example", "1 Commander (cmm) 123\n2 Island (m21) 265")
    assert parse_moxfield({"name": "Example", **data}) == expected
    assert parse_moxfield({"name": "Example", "boards": {
        k: {"cards": v} for k, v in data.items()}}) == expected
    assert moxfield_id("https://moxfield.com/decks/abc-DEF_123?x=1") == "abc-DEF_123"
    with pytest.raises(ValueError):
        moxfield_id("https://moxfield.com.evil.example/decks/abc")


def test_square_alpha_corners_preserve_art():
    image = Image.new("RGBA", (100, 140), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 99, 139), 8, fill=(20, 30, 40, 255))
    draw.rectangle((20, 20, 80, 80), fill=(123, 45, 67, 255))
    corrected = _square_alpha_corners(image)
    assert corrected.size == image.size
    assert corrected.mode == "RGB"
    assert corrected.getpixel((0, 0)) == (20, 30, 40)
    assert corrected.getpixel((50, 50)) == (123, 45, 67)


def test_square_white_corners():
    image = Image.new("RGB", (200, 280), "white")
    ImageDraw.Draw(image).rounded_rectangle((0, 0, 199, 279), 9, fill="#202020")
    corrected = _square_white_corners(image)
    assert corrected is not None
    assert corrected.getpixel((0, 0)) == (32, 32, 32)
    assert _square_white_corners(Image.new("RGB", image.size, "white")) is None


def test_quantity_estimate():
    assert estimate_copies("Create three Treasure tokens.", 2, "Treasure") == 6
    assert estimate_copies("Whenever you attack, create a Rabbit token.", 1, "Rabbit") >= 4
    assert estimate_copies("Create a Rabbit token for each other Rabbit.", 20, "Rabbit") == 30


class FakeScryfall:
    def collection(self, identifiers):
        if "id" not in identifiers[0]:
            return ([{"id": "producer", "name": "Maker", "set": "cmm",
                      "collector_number": "1", "oracle_text": "Create two Rabbit tokens and a Food token.",
                      "all_parts": [{"id": "rabbit", "name": "Rabbit", "component": "token"},
                                    {"id": "food", "name": "Food", "component": "token"}]}], [])
        return ([{"id": "rabbit", "name": "Rabbit", "set": "tblb",
                  "collector_number": "1", "layout": "token", "type_line": "Token Creature — Rabbit"},
                 {"id": "food", "name": "Food", "set": "tblb",
                  "collector_number": "2", "layout": "token", "type_line": "Token Artifact — Food"}], [])


def test_token_reserves_have_two_faces():
    tokens, warnings = discover_tokens([DeckCard(name="Maker (cmm) 1", quantity=2)], FakeScryfall())
    assert len(tokens) == 2
    assert tokens[0].name == "Rabbit (tblb) 1"
    assert tokens[0].back_name == "Food (tblb) 2"
    assert tokens[0].quantity == 4
    assert tokens[1].back_name == "Rabbit (tblb) 1"
