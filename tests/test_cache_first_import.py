"""Cache-first import, including the optional gallery and DPI pass."""
import json
from PIL import Image
from mocks import FakeStrategy
from src.models import ArtOption
from src.soriano import Soriano


class Gallery(FakeStrategy):
    def __init__(self):
        super().__init__()
        self.searches = []
        self.downloads = []
    def list_art_options(self, name):
        self.searches.append(name)
        return [ArtOption(value="mpc:highest", label="MPC · 1200 DPI",
                          image_url="https://example.com/high.png")]
    def fetch_card_image(self, name, path, art=None):
        self.downloads.append((name, art))
        if art == "mpc:highest":
            Image.new("RGB", (1890,2640), "orange").save(path)
            return True
        return super().fetch_card_image(name, path, art)


def test_second_import_skips_existing_art_even_with_highest_dpi_option(tmp_path):
    strategy = Gallery()
    app = Soriano(tmp_path, strategy)
    first = app.add(text="2 Bolt (m21) 1", tokens=False)
    path = first.resolved[0].front_path
    original = path.read_bytes()
    strategy.downloads.clear()
    report = {}
    second = app.add(text="3 Bolt (m10) 2\n4 Island", tokens=False, report=report)
    assert report == {"new_indexes":[1], "reused_entries":1, "unique_missing_faces":1}
    assert strategy.downloads == [("Island", None)]
    # The browser uses exactly this scope for its optional import scan.
    app.scan_batch(second, report["new_indexes"], best=True)
    assert strategy.searches == ["Island"]
    assert all(name == "Island" for name, art in strategy.downloads)
    assert path.read_bytes() == original
    assert app.get(second.id).resolved[0].front_path == path
    assert app.get(first.id).resolved[0].card.quantity == 2
    assert app.get(second.id).resolved[0].card.quantity == 3
    # Even bulk DPI requests must not replace an image. Only an explicit pick does.
    app.scan_batch(second, [0], best=True)
    assert not any("Bolt" in name for name, art in strategy.downloads)
    assert path.read_bytes() == original
    app.change_card(second, 0, {"art": "mpc:highest"})
    assert any("Bolt" in name for name, art in strategy.downloads)
    assert path.read_bytes() != original


def test_all_cached_import_report_survives_restart(tmp_path):
    app = Soriano(tmp_path, Gallery())
    app.add(text="1 Bolt\n1 Island", tokens=False)
    strategy = Gallery()
    app = Soriano(tmp_path, strategy)
    report = {}
    app.add(text="1 Bolt (m21) 1\n2 Island (m10) 2", tokens=False, report=report)
    assert report == {"new_indexes":[], "reused_entries":2, "unique_missing_faces":0}
    assert strategy.downloads == [] and strategy.searches == []


def test_recover_missing_index_from_existing_project_without_downloading(tmp_path):
    app = Soriano(tmp_path, Gallery())
    first = app.add(text="1 Bolt", tokens=False)
    original = first.resolved[0].front_path
    app.selection_path.write_text("{}", encoding="utf-8")
    strategy = Gallery()
    app = Soriano(tmp_path, strategy)
    report = {}
    second = app.add(text="2 Bolt (m21) 1", tokens=False, report=report)
    assert second.resolved[0].front_path == original
    assert report["new_indexes"] == []
    assert strategy.downloads == []
    assert "bolt" in json.loads(app.selection_path.read_text(encoding="utf-8"))


def test_missing_file_is_not_a_cache_hit(tmp_path):
    app = Soriano(tmp_path, Gallery())
    first = app.add(text="1 Bolt", tokens=False)
    first.resolved[0].front_path.unlink()
    report = {}
    second = app.add(text="1 Bolt (m21) 1", tokens=False, report=report)
    assert report["new_indexes"] == [0]
    assert report["unique_missing_faces"] == 1
    assert second.resolved[0].front_path.is_file()
