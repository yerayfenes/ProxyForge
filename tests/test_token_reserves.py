"""Compact token stock regression tests."""
import pytest
from mocks import FakeStrategy
from src.models import DeckCard
from src.soriano import Soriano
from src.tokens import discover_tokens, reserve_for_sources


@pytest.mark.parametrize("sources,expected", [(1,1),(2,1),(3,3),(4,3),(5,4),(7,4),(8,5),(100,5)])
def test_reserve_thresholds(sources, expected):
    assert reserve_for_sources(sources) == expected


class Client:
    def __init__(self, sources):
        self.sources = sources
    def collection(self, identifiers):
        if not identifiers:
            return [], []
        if "id" not in identifiers[0]:
            return self.sources, []
        return [dict(id=k["id"], name="Rabbit", set="tblb",
                     collector_number="1" if k["id"]=="r1" else "2", layout="token",
                     type_line="Token Creature — Rabbit", power="1", toughness="1")
                for k in identifiers], []


def maker(i, links=("r1","r2"), text="Whenever you attack, create X Rabbit tokens."):
    return {"id":f"source{i}", "name":f"Maker {i}", "set":"cmm",
            "collector_number":str(i), "oracle_text":text,
            "all_parts":[{"id":k,"name":"Rabbit","component":"token"} for k in links]}


def test_equivalent_prints_count_each_generator_once_and_doublers_do_not_inflate():
    sources = [maker(1), maker(2), maker(3, (), "If you would create tokens, create twice that many tokens instead.")]
    cards = [DeckCard(name=f"Maker {i} (cmm) {i}",quantity=1) for i in range(1,4)]
    tokens, _ = discover_tokens(cards, Client(sources))
    assert len(tokens)==1
    assert tokens[0].quantity==1
    assert tokens[0].back_name==tokens[0].name


def test_many_generators_cap_at_five():
    sources = [maker(i) for i in range(1,11)]
    cards = [DeckCard(name=f"Maker {i} (cmm) {i}",quantity=1) for i in range(1,11)]
    tokens, _ = discover_tokens(cards, Client(sources))
    assert len(tokens)==1 and tokens[0].quantity==5


def test_reduce_existing_deck_preserves_images_and_exclusions(tmp_path, monkeypatch):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="1 Bolt", tokens=False)
    p = app.add_token(p,"Rabbit (tblb) 1","Food",20)
    p = app.add_token(p,"Cat (tblb) 2","Rabbit",10)
    p = app.add_token(p,"Custom Token","Food",12)
    p = app.change_card(p,2,{"quantity":0})
    before = p.resolved[1]
    calls = len(app.strategy.calls)
    monkeypatch.setattr("src.soriano.discover_tokens", lambda cards: ([
        DeckCard(name="Rabbit (tblb) 1",quantity=3),
        DeckCard(name="Cat (tblb) 2",quantity=1)], []))
    p = app.reduce_token_reserves(p)
    assert p.resolved[1].card.quantity==3
    assert p.resolved[1].front_path==before.front_path
    assert p.resolved[1].back_path==before.back_path
    assert p.resolved[3].card.quantity==12
    assert 2 in p.excluded_tokens
    assert len(app.strategy.calls)==calls
    assert app.get(p.id).token_count()==15
