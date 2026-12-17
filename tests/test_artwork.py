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
    assert c.resolved[0].front_path is None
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
