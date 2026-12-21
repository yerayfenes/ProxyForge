"""Manual token lists: cache preservation, pairing and variant safety."""
import base64

import pytest
from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.models import DeckCard, ResolvedCard
from src.projects import combine_projects
from src.soriano import Soriano
from src.strategies.mtg import MTGStrategy
from src.tokens import parse_token_list, pair_token_entries


def test_manual_list_replaces_only_tokens_and_keeps_removed_art(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="2 Bolt", tokens=False)
    p = app.add_token(p, "Rabbit (tblb) 1", "Food", 3)
    p = app.add_token(p, "Treasure", "Food", 1)
    old_deck = p.resolved[0].model_copy(deep=True)
    old_rabbit = p.resolved[1].front_path
    old_food = p.resolved[1].back_path
    old_treasure = p.resolved[2].front_path
    app.strategy.calls.clear()
    p = app.replace_token_list(p, "3 Rabbit (tblb) 1\n2 Food\n1 Clue")
    assert p.resolved[0] == old_deck
    assert p.token_count() == 6 and p.card_count() == 2
    assert [(i.card.name, i.card.back_name, i.card.quantity) for i in p.resolved[1:]] == [
        ("Rabbit (tblb) 1", "Food", 3), ("Food", "Clue", 2),
        ("Clue", "Rabbit (tblb) 1", 1)]
    assert p.resolved[1].front_path == old_rabbit
    assert p.resolved[1].back_path == old_food
    assert app.strategy.calls == ["Clue"]
    assert old_treasure.is_file()
    assert len(combine_projects([p])) == 4
    p = app.replace_token_list(p, "")
    assert p.token_count() == 0 and p.resolved == [old_deck]
    app = Soriano(tmp_path, FakeStrategy())
    p = app.replace_token_list(app.get(p.id), "Treasure")
    assert p.resolved[1].front_path == old_treasure
    assert p.resolved[1].back_path == old_treasure
    assert app.strategy.calls == []


def test_custom_token_variants_upload_and_repair_without_network(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="1 Bolt", tokens=False)
    app.strategy.calls.clear()
    p = app.replace_token_list(p, "2 custom: Rat 1/1\ncustom: Rat 1/1 — can't block")
    assert p.token_count() == 3
    assert not p.resolved[1].front_path and not p.resolved[2].front_path
    assert app.strategy.calls == []
    p = app.change_card(p, 1, {"image":base64.b64encode(CARD_PNG.read_bytes()).decode()})
    p = app.change_card(p, 2, {"image":base64.b64encode(CARD_BACK_PNG.read_bytes()).decode()})
    assert p.resolved[1].front_path == p.resolved[2].back_path
    assert p.resolved[2].front_path == p.resolved[1].back_path
    assert p.resolved[1].front_path != p.resolved[2].front_path
    assert app.art_options(p, 1)["total"] == 0
    assert app.strategy.calls == []
    before = p.resolved[1].front_path
    p = app.replace_token_list(p, "5 custom: Rat 1/1")
    assert p.resolved[1].front_path == p.resolved[1].back_path == before
    assert p.token_count() == 5
    assert app.strategy.calls == []


def test_physical_pair_never_recombined_and_missing_faces_block_export(tmp_path):
    pair = ResolvedCard(card=DeckCard(name="The Ring // The Ring Tempts You (tltr) 1",
        quantity=1, requires_back=True), front_path=CARD_PNG, back_path=CARD_BACK_PNG)
    normal = ResolvedCard(card=DeckCard(name="Food", quantity=3), front_path=CARD_PNG)
    missing = ResolvedCard(card=DeckCard(name="Clue", quantity=1))
    result = pair_token_entries([normal, pair, missing])
    assert result[0] == pair
    assert result[1].card.back_name == "Clue" and result[1].back_path is None
    assert result[2].card.back_name == "Food" and result[2].back_path == CARD_PNG
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="1 Bolt", tokens=False)
    p = app.replace_token_list(p, "custom: Missing")
    with pytest.raises(ValueError, match="anverso"):
        combine_projects([p])


def test_manual_reference_ambiguity_and_regular_card_rejection(monkeypatch):
    strategy = MTGStrategy()
    def data(number, text, layout="token"):
        return dict(name="Rat", set="tst", collector_number=number, layout=layout,
                    type_line="Token Creature — Rat" if layout=="token" else "Creature — Rat",
                    oracle_text=text, power="1", toughness="1")
    a,b = data("1",""),data("2","This token can't block.")
    regular = data("3","","normal")
    monkeypatch.setattr(strategy, "_search_all_prints", lambda query: [a,b,regular])
    with pytest.raises(ValueError,match="ambigua"):
        strategy.manual_token_reference("Rat")
    monkeypatch.setattr(strategy, "_resolve_card",lambda name,art:b if art=="tst:2" else regular)
    assert strategy.manual_token_reference("Rat (tst) 2").art == "scryfall:tst:2"
    with pytest.raises(ValueError,match="No se encontró"):
        strategy.manual_token_reference("Rat (tst) 3")


def test_ambiguous_bank_name_and_invalid_list_do_not_change_project(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="1 Bolt", tokens=False)
    p = app.replace_token_list(p, "Rat (tst) 1\nRat (tst) 2")
    old = p.model_dump()
    with pytest.raises(ValueError,match="ambigua"):
        app.replace_token_list(p,"Rat")
    with pytest.raises(ValueError):
        app.replace_token_list(p,"0 Food")
    assert app.get(p.id).model_dump() == old
    assert parse_token_list("custom: Rat 1/1\n2 Food") == [("custom: Rat 1/1",1),("Food",2)]
