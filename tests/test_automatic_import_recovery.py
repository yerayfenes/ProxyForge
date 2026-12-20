"""Import automatically tries alternatives only for genuinely missing art."""
import pytest
from mocks import FakeStrategy
from src.models import ArtOption
from src.multiuser import UserLibrary
from src.soriano import Soriano


class Recovery(FakeStrategy):
    supports_art = True
    def __init__(self):
        super().__init__()
        self.searches = []
        self.downloads = []
    def list_art_options(self, name):
        self.searches.append(name)
        return [
            ArtOption(value="mpc:foreign", label="MPC · 2000 DPI", language="ja", image_url="https://example.com/foreign"),
            ArtOption(value="mpc:broken", label="MPC · 1200 DPI", language="en", image_url="https://example.com/broken"),
            ArtOption(value="mpc:working", label="MPC · 800 DPI", language="en", image_url="https://example.com/working"),
        ]
    def fetch_card_image(self, name, path, art=None):
        self.downloads.append((name, art))
        if name == "Island" and art != "mpc:working":
            return False
        return super().fetch_card_image(name, path, art)


@pytest.mark.parametrize("multiuser", [False, True])
def test_automatic_recovery_is_cache_first(tmp_path, multiuser):
    strategy = Recovery()
    if multiuser:
        lib = UserLibrary(tmp_path, lambda: strategy)
        lib.accounts.set_password("alice", "long password alice")
        app = lib.get("alice")
    else:
        app = Soriano(tmp_path, strategy)
    first = app.add(text="1 Bolt", tokens=False)
    original = first.resolved[0].front_path
    pixels = original.read_bytes()
    strategy.downloads.clear()
    events = []
    p = app.add(text="2 Bolt\n3 Island", tokens=False, progress=lambda *args: events.append(args))
    assert strategy.searches == ["Island"]
    assert ("Island", "mpc:foreign") not in strategy.downloads
    assert ("Island", "mpc:broken") in strategy.downloads
    assert ("Island", "mpc:working") in strategy.downloads
    assert not any(name == "Bolt" for name, art in strategy.downloads)
    assert app.missing_indexes(p) == []
    assert p.resolved[1].card.art == "mpc:working"
    assert p.resolved[0].front_path == original
    assert original.read_bytes() == pixels
    assert app.get(p.id).resolved == p.resolved
    assert ("Buscando alternativas para imágenes faltantes", 1, 1) in events
    strategy.downloads.clear()
    strategy.searches.clear()
    again = app.add(text="1 Island", tokens=False)
    assert app.missing_indexes(again) == []
    assert strategy.downloads == [] and strategy.searches == []


def test_recovery_failure_preserves_imported_project(tmp_path):
    class Broken(Recovery):
        def list_art_options(self, name):
            raise RuntimeError("Provider unavailable")
    app = Soriano(tmp_path, Broken())
    p = app.add(text="1 Bolt\n1 Island", tokens=False)
    assert app.missing_indexes(p) == [1]
    assert app.get(p.id).resolved[0].front_path.is_file()
    assert len(app.store.list()) == 1


@pytest.mark.parametrize("multiuser", [False, True])
def test_opt_out_of_automatic_recovery(tmp_path, multiuser):
    strategy = Recovery()
    if multiuser:
        lib = UserLibrary(tmp_path, lambda: strategy)
        lib.accounts.set_password("alice", "long password alice")
        app = lib.get("alice")
    else:
        app = Soriano(tmp_path, strategy)
    app.set_preferences({"auto_recover_missing": False, "auto_add_tokens": False})
    p = app.add(text="1 Island")
    assert app.missing_indexes(p) == [0]
    assert strategy.searches == []
    app.scan_batch(p, [0], best=True)
    assert app.missing_indexes(p) == []
