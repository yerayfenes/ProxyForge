"""Artwork discovery, manual repair and cross-project synchronization."""
import base64

from PIL import Image

from mocks import CARD_PNG, FakeStrategy
from src.models import ArtOption, DeckCard, ResolvedCard
from src.projects import Project, ProjectStore
from src.soriano import Soriano


class ArtStrategy(FakeStrategy):
    def __init__(self):
        super().__init__()
        self.searches = 0
        self.resets = 0

    def list_art_options(self, name):
        self.searches += 1
        return [
            ArtOption(value="m21:1", label="Scryfall · 300 DPI", image_url="https://example.com/1"),
            ArtOption(value="mpc:abcdefgh", label="MPC · 1200 DPI", image_url="https://example.com/2"),
        ]

    def reset_art_search(self):
        self.resets += 1


def test_catalog_is_sorted_reused_and_refreshable(tmp_path):
    strategy = ArtStrategy()
    app = Soriano(tmp_path, strategy)
    p = app.add(text="1 Bolt", tokens=False)
    assert app.art_options(p, 0)["options"][0]["dpi"] == 1200
    assert app.art_options(p, 0, "Scryfall")["total"] == 1
    assert strategy.searches == 1
    app.scan_card(p, 0, fresh=True)
    assert strategy.searches == 2 and strategy.resets == 1
    reopened = Soriano(tmp_path, ArtStrategy())
    assert reopened.art_options(reopened.get(p.id), 0)["total"] == 2
    assert reopened.strategy.searches == 0


def test_manual_upload_repairs_missing_and_syncs_same_printing(tmp_path):
    app = Soriano(tmp_path, FakeStrategy(known=set()))
    a = app.add(text="2 Bolt (m21) 1", tokens=False)
    b = app.add(text="3 Bolt (m21) 1", tokens=False)
    c = app.add(text="1 Bolt (m10) 2", tokens=False)
    assert not a.resolved[0].front_path
    data = base64.b64encode(CARD_PNG.read_bytes()).decode()
    a = app.change_card(a, 0, {"image": data})
    b = app.get(b.id)
    c = app.get(c.id)
    assert a.resolved[0].front_path.is_file()
    assert a.resolved[0].front_path == b.resolved[0].front_path
    assert a.card_count() == 2 and b.card_count() == 3
    assert c.resolved[0].front_path == a.resolved[0].front_path
    d = app.add(text="4 Bolt (m21) 1", tokens=False)
    assert d.resolved[0].front_path == a.resolved[0].front_path


def test_manual_reverse_without_overwriting_front(tmp_path):
    app = Soriano(tmp_path, FakeStrategy(known={"Rabbit"}))
    p = app.add(text="1 Rabbit / Food", tokens=False)
    assert p.resolved[0].front_path is not None
    assert p.resolved[0].back_path is None
    original = p.resolved[0].front_path
    p = app.change_card(p, 0, {"image": base64.b64encode(CARD_PNG.read_bytes()).decode(), "face": "back"})
    assert p.resolved[0].front_path == original
    assert p.resolved[0].back_path.is_file()


def test_initial_migration_keeps_highest_dpi_and_backup(tmp_path):
    store = ProjectStore(tmp_path / "output" / "projects")
    paths = [tmp_path / "low.png", tmp_path / "high.png"]
    for path, size in zip(paths, [(630, 880), (1260, 1760)]):
        Image.new("RGB", size, "black").save(path)
    for i, path in enumerate(paths):
        store.save(Project(name=str(i), common_back=CARD_PNG, token_start=1,
                           resolved=[ResolvedCard(card=DeckCard(name="Bolt (m21) 1", quantity=i+1,
                                                               art=f"mpc:art0000{i}"), front_path=path)]))
    app = Soriano(tmp_path, FakeStrategy())
    projects = app.store.list()
    assert projects[0].resolved[0].front_path == projects[1].resolved[0].front_path
    assert projects[0].resolved[0].card.art == "mpc:art00001"
    assert len(list((tmp_path / "output" / "project-backups-v2").glob("*.json"))) == 2
    assert app.strategy.calls == []


class AliasStrategy(ArtStrategy):
    def __init__(self):
        super().__init__()
        self.known = {"Lightning Bolt", "Food"}
        self.lookup_names = []

    def list_art_options(self, name):
        self.lookup_names.append(name)
        return super().list_art_options(name) if name in self.known else []


def test_search_alias_discovers_and_downloads_preserving_reference(tmp_path):
    strategy = AliasStrategy()
    app = Soriano(tmp_path, strategy)
    original = "Bolt (m21) 1"
    a = app.add(text=f"2 {original}", tokens=False)
    b = app.add(text=f"3 {original}", tokens=False)
    assert app.art_options(a, 0)["total"] == 0
    a = app.change_card(a, 0, {"search_name": "Lightning Bolt"})
    assert app.detail(a)["entries"][0]["search_name"] == "Lightning Bolt"
    assert app.art_options(a, 0, fresh=True)["total"] == 2
    assert strategy.lookup_names[-1] == "Lightning Bolt"
    a = app.change_card(a, 0, {"art": "mpc:abcdefgh"})
    b = app.get(b.id)
    assert a.resolved[0].card.name == original
    assert a.resolved[0].card.quantity == 2
    assert b.resolved[0].card.name == original
    assert b.resolved[0].card.quantity == 3
    assert b.resolved[0].front_path == a.resolved[0].front_path
    assert b.resolved[0].card.search_name == "Lightning Bolt"
    reopened = Soriano(tmp_path, AliasStrategy())
    assert reopened.get(a.id).resolved[0].card.search_name == "Lightning Bolt"
    a = reopened.change_card(reopened.get(a.id), 0, {"search_name": None})
    assert a.resolved[0].card.search_name is None
    assert a.resolved[0].front_path.is_file()


def test_retry_with_alias_preserves_original_and_repairs_reverse(tmp_path):
    app = Soriano(tmp_path, AliasStrategy())
    p = app.add(text="1 Bolt / Unknown food", tokens=False)
    p = app.change_card(p, 0, {"search_name": "Lightning Bolt", "back_search_name": "Food"})
    p = app.retry(p)
    item = p.resolved[0]
    assert item.front_path.is_file() and item.back_path.is_file()
    assert item.card.name == "Bolt"
    assert item.card.back_name == "Unknown food"
    assert app.art_options(p, 0, face="back")["total"] == 2


def test_alias_validation_and_legacy_default(tmp_path):
    import pytest
    app = Soriano(tmp_path, AliasStrategy())
    p = app.add(text="1 Bolt", tokens=False)
    assert p.resolved[0].card.search_name is None
    assert app.detail(p)["entries"][0]["clean_name"] == "Bolt"
    with pytest.raises(ValueError):
        app.change_card(p, 0, {"search_name": "bad\nname"})
    with pytest.raises(ValueError):
        app.change_card(p, 0, {"back_search_name": "Food"})
