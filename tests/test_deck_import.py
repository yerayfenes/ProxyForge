"""Text export formats and direct custom-token upload."""
import base64

import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.deck_import import parse_import_text
from src.multiuser import UserLibrary
from src.soriano import Soriano
from src.models import DeckCard


def test_manabox_moxfield_arena_headings_and_printings():
    cards, tokens = parse_import_text(
        "\ufeff// Commander\n1 Atraxa, Praetors' Voice (C16) 28 *CMDR*\n"
        "Deck\n2 Sol Ring (CMM) 396 *F*\n1 Fire // Ice (MH2) 290\n"
        "Island\nSideboard\n1 Negate\n// Considering\n1 Lightning Bolt\n"
        "Tokens\n2 Treasure (TLCI) 14\n")
    assert [c.name for c in cards] == [
        "Atraxa, Praetors' Voice (C16) 28", "Sol Ring (CMM) 396",
        "Fire // Ice (MH2) 290", "Island"]
    assert sum(c.quantity for c in cards) == 5
    assert [(c.name,c.quantity) for c in tokens] == [("Treasure (TLCI) 14",2)]


def test_archidekt_categories_tags_and_optional_sideboard():
    text = ("1x Sol Ring (cmm) 396 [Ramp]\n2x Island (dmr) 278 [Land]\n"
            "1x Negate (m21) 59 [Counters,Maybeboard{noDeck}]\n"
            "1x Bolt [Sideboard]\n1x Food (tst) 1 [Tokens & Extras{noDeck}]\n"
            "1 Command Tower (cmm) 389 #Ramp\n"
            "1 Lightning Bolt [mpc:abcdefghijk]")
    cards, tokens = parse_import_text(text)
    assert [c.name for c in cards] == ["Sol Ring (cmm) 396","Island (dmr) 278",
                                     "Command Tower (cmm) 389","Lightning Bolt"]
    assert cards[-1].art == "mpc:abcdefghijk"
    assert tokens[0].name == "Food (tst) 1"
    assert len(parse_import_text(text, include_sideboard=True)[0]) == 5
    with pytest.raises(ValueError):
        parse_import_text("0 Bolt")


def test_explicit_tokens_even_when_auto_disabled(tmp_path, monkeypatch):
    app = Soriano(tmp_path, FakeStrategy())
    text = "Deck\n1 Bolt\nTokens\n3 Food (tst) 1"
    monkeypatch.setattr("src.soriano.discover_tokens", lambda cards: (
        [DeckCard(name="Food (tst) 1", quantity=5)], []))
    a = app.add(text=text, tokens=True)
    b = app.add(text=text, tokens=False)
    assert a.card_count() == b.card_count() == 1
    assert a.token_count() == b.token_count() == 3


def test_custom_token_upload_directly_into_deck(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice","bob"):
        lib.accounts.set_password(name, "long password " + name)
    alice, bob = lib.get("alice"), lib.get("bob")
    p = alice.add(text="1 Bolt", tokens=False)
    p = alice.add_custom_token(p, {"name":"Rabbit","quantity":4,
        "front":base64.b64encode(CARD_PNG.read_bytes()).decode(),
        "back_mode":"custom","back":base64.b64encode(CARD_BACK_PNG.read_bytes()).decode()})
    assert p.card_count() == 1 and p.token_count() == 4
    token = p.resolved[-1]
    assert token.card.name == "custom: Rabbit"
    assert token.front_path != token.back_path
    assert bob.token_bank_options()[0]["scope"] == "shared"
    p = alice.change_card(p, 1, {"back_mode":"common"})
    assert p.resolved[1].back_path is None
    assert p.resolved[1].card.back_name is None
    assert p.token_count() == 4
