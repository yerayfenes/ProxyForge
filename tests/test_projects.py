"""Regression tests for persistent projects, combined orders and genuine DFCs."""
from pathlib import Path
import re

import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.exporter import Exporter
from src.models import DeckCard, ResolvedCard
from src.projects import Project, ProjectStore, combine_projects
from src.strategies.mtg import MTGStrategy


def entry(name, count=1, back=None, required=False, back_name=None):
    return ResolvedCard(card=DeckCard(name=name, quantity=count, requires_back=required,
                                    back_name=back_name),
                        front_path=CARD_PNG, back_path=back)


def project(name, entries, back=CARD_BACK_PNG, token_start=None, excluded=()):
    return Project(name=name, resolved=entries, common_back=back,
                   token_start=len(entries) if token_start is None else token_start,
                   excluded_tokens=set(excluded))


def test_projects_survive_reopen_and_same_name(tmp_path):
    store = ProjectStore(tmp_path)
    a = project("Same name", [entry("Bolt", 3), entry("Food", 2, CARD_BACK_PNG)], token_start=1, excluded=(1,))
    b = project("Same name", [entry("Island", 4)])
    store.save(a)
    store.save(b)
    loaded = {p.id: p for p in ProjectStore(tmp_path).list()}
    assert len(loaded) == 2
    assert loaded[a.id] == a
    assert loaded[a.id].card_count() == 3
    assert loaded[a.id].token_count() == 0
    assert loaded[b.id].card_count() == 4


def test_combined_job_keeps_individual_backs_and_quantities(tmp_path):
    a = project("A", [entry("Normal A", 5), entry("DFC", 1, CARD_BACK_PNG, True)],
                back=CARD_PNG)
    b = project("B", [entry("Normal B", 4), entry("Food", 2, CARD_PNG, back_name="Treasure")],
                token_start=1)
    combined = combine_projects([a, b])
    assert [r.card.quantity for r in combined] == [5, 1, 4, 2]
    assert [r.back_path for r in combined] == [CARD_PNG, CARD_BACK_PNG, CARD_BACK_PNG, CARD_PNG]
    assert a.resolved[0].back_path is None
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True)
    paths = exporter.render_pdfs("order", combined)
    assert len(paths) == 1
    assert len(re.findall(rb"/Type\s*/Page(?!s)", paths[0].read_bytes())) == 4


def test_missing_dfc_reverse_never_uses_default(tmp_path):
    broken = entry("DFC", required=True)
    a = project("A", [broken])
    with pytest.raises(ValueError, match="reverso propio"):
        combine_projects([a])
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True, default_back=CARD_BACK_PNG)
    assert exporter._back_of(broken) is None
    with pytest.raises(ValueError, match="Missing required reverse"):
        exporter.render_pdfs("order", [broken])


def test_soriano_verifies_real_dfc(monkeypatch):
    strategy = MTGStrategy()
    data = {"name": "Front // Back", "set": "mid", "collector_number": "42",
            "layout": "transform", "card_faces": [{"name": "Front"}, {"name": "Back"}]}
    monkeypatch.setattr(strategy, "_resolve_card", lambda *args: data)
    card = DeckCard(name="Front (mid) 42", quantity=2, back_name="Wrong", front_only=True)
    checked = strategy.soriano_faces(card)
    assert checked.requires_back is True
    assert checked.name == "Front // Back (mid) 42"
    assert checked.art == "scryfall:mid:42"
    assert checked.back_name is None
    assert not checked.front_only


def test_split_card_is_not_physical_dfc(monkeypatch):
    strategy = MTGStrategy()
    monkeypatch.setattr(strategy, "_resolve_card", lambda *args: {
        "name": "Fire // Ice", "layout": "split", "card_faces": [{"name": "Fire"}, {"name": "Ice"}],
    })
    assert not strategy.soriano_faces(DeckCard(name="Fire // Ice", quantity=1)).requires_back
    monkeypatch.setattr(strategy, "_resolve_card", lambda *args: None)
    assert strategy.soriano_faces(DeckCard(name="Unknown", quantity=1)) is None
