"""Custom token projects are local, isolated and printable."""
import base64
import re
from PIL import Image
from mocks import CARD_PNG, FakeStrategy
from src.soriano import Soriano

def encoded(path):
    return base64.b64encode(path.read_bytes()).decode()

def test_custom_token_project_local_and_combined(tmp_path):
    strategy = FakeStrategy()
    app = Soriano(tmp_path, strategy)
    deck = app.add(text="1 Bolt", tokens=False)
    calls = list(strategy.calls)
    p = app.create_token_project("Custom tokens")
    p = app.add_custom_token(p, {"name":"Rabbit","quantity":8,"front":encoded(CARD_PNG)})
    assert p.card_count() == 0 and p.token_count() == 8
    assert p.resolved[0].front_path == p.resolved[0].back_path
    assert app.art_options(p, 0)["total"] == 0
    assert strategy.calls == calls
    assert app.order([deck.id,p.id]).read_bytes().startswith(b"%PDF")
    reopened = Soriano(tmp_path, FakeStrategy())
    assert reopened.get(p.id).token_count() == 8

def test_custom_reverse_modes_and_isolation(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.create_token_project("Custom")
    other = tmp_path / "other.png"
    Image.new("RGB",(630,880),"red").save(other)
    p = app.add_custom_token(p, {"name":"Bolt","quantity":2,"front":encoded(CARD_PNG),"back_mode":"custom","back":encoded(other)})
    front = p.resolved[0].front_path
    assert p.resolved[0].back_path != front
    p = app.change_card(p,0,{"back_mode":"same"})
    assert p.resolved[0].back_path == front
    p = app.change_card(p,0,{"back_mode":"common"})
    assert p.resolved[0].back_path is None
    assert p.resolved[0].card.back_name is None
    assert app.selections == {}
    p = app.change_card(p,0,{"quantity":0})
    assert p.token_count() == 0
