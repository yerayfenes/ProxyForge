import base64

import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.multiuser import UserLibrary


def test_private_and_shared_custom_tokens(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice", "bob"):
        lib.accounts.set_password(name, "long password " + name)
    alice, bob = lib.get("alice"), lib.get("bob")
    p = alice.create_token_project("Private project")
    p = alice.add_custom_token(p, {"name": "Rabbit", "quantity": 3,
        "front": base64.b64encode(CARD_PNG.read_bytes()).decode(),
        "back_mode": "custom", "back": base64.b64encode(CARD_BACK_PNG.read_bytes()).decode()})
    options = alice.token_bank_options()
    assert len(options) == 1 and options[0]["scope"] == "private"
    identifier = options[0]["id"]
    assert bob.token_bank_options() == []
    with pytest.raises(ValueError):
        bob.token_bank_image("private", identifier, "front")
    assert alice.token_bank_image("private", identifier, "front") == p.resolved[0].front_path
    alice.share_project_token(p, 0)
    assert bob.token_bank_options()[0]["scope"] == "shared"
    deck = bob.create_token_project("Destination")
    deck = bob.add_bank_token(deck, {"id": identifier, "scope": "shared", "quantity": 5})
    assert deck.resolved[0].card.quantity == 5
    assert deck.resolved[0].front_path == p.resolved[0].front_path
    assert deck.resolved[0].back_path == p.resolved[0].back_path
    assert p.resolved[0].card.quantity == 3
    normal = bob.add(text="1 Bolt", tokens=False)
    normal = bob.add_bank_token(normal, {"id": identifier, "scope": "shared", "quantity": 2})
    assert normal.resolved[-1].card.name == "custom: Rabbit"
    assert normal.token_count() == 2
    reopened = UserLibrary(tmp_path, FakeStrategy)
    assert any(o["scope"] == "shared" for o in reopened.get("bob").token_bank_options())
    alice.remove_project(p.id)
    assert alice.token_bank_image("private", identifier, "front").is_file()
