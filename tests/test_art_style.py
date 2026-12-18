"""Preferred full-art imports and explicit-only replacement regression tests."""
from src.art_style import DEFAULT_STYLE, style_rank

LEGACY_STYLE = {"source": "Silvan", "frame": "full-art"}
from src.models import ArtOption, DeckCard
from src.soriano import Soriano
from src.strategies.mtg import MTGStrategy
from mocks import FakeStrategy


def option(value, label, source="", keywords=""):
    return ArtOption(value=value, label=label, source=source,
                     keywords=keywords, image_url="https://example.com/image.png")


def test_silvan_full_art_precedes_higher_dpi_standard_and_foreign():
    choices = [
        option("mpc:standard","MPC · 1600 DPI", "Other"),
        option("mpc:other","MPC · 1200 DPI", "Other", "Full Art"),
        option("mpc:silvan","MPC · 600 DPI", "SilvanMTG", "Full Art"),
        option("mpc:foreign","MPC · 1800 DPI", "SilvanMTG", "Full Art Japanese"),
        option("mpc:placeholder","MPC · 1800 DPI · Checklist", "SilvanMTG", "Full Art"),
    ]
    assert max(choices, key=lambda a: style_rank(a, LEGACY_STYLE)).value == "mpc:silvan"
    assert max(choices[:2], key=lambda a: style_rank(a, LEGACY_STYLE)).value == "mpc:other"


def test_real_strategy_ignores_imported_edition_after_verifying_faces(monkeypatch):
    strategy = MTGStrategy()
    def mpc(identifier, source, dpi, tags):
        return dict(identifier=identifier, name="Blood Artist", sourceName=source,
                    dpi=dpi, tags=tags, smallThumbnailUrl="https://example.com/preview.png",
                    downloadLink="https://example.com/full.png")
    monkeypatch.setattr(strategy, "soriano_faces", lambda card: card)
    monkeypatch.setattr(strategy, "_mpc_ranked_cards", lambda name: [
        mpc("regular", "Other", 1600, []),
        mpc("fullart", "SilvanMTG", 600, ["Full Art"])])
    monkeypatch.setattr(strategy, "_search_all_prints", lambda q: [])
    card = DeckCard(name="Blood Artist (avr) 86", quantity=2, art="avr:86")
    selected = strategy.preferred_new_card(card, LEGACY_STYLE)
    assert selected.art == "mpc:fullart"
    assert selected.name == card.name and selected.quantity == 2
    official = card.model_copy(update={"requires_back":True,"art":"scryfall:avr:86"})
    monkeypatch.setattr(strategy,"soriano_faces",lambda card: official)
    assert strategy.preferred_new_card(card, LEGACY_STYLE) == official


class StyledStrategy(FakeStrategy):
    def __init__(self):
        super().__init__()
        self.prefs = []
        self.downloads = []
    def list_art_options(self, name):
        return [
            option("mpc:silvan", "MPC · 600 DPI · Silvan", "Silvan", "Full Art"),
            option("mpc:other", "MPC · 1200 DPI · Other", "Other", "Full Art"),
        ]
    def preferred_new_card(self, card, preference):
        self.prefs.append((card.name, dict(preference)))
        choice = max(self.list_art_options(card.name), key=lambda a: style_rank(a, preference))
        return card.model_copy(update={"art":choice.value})
    def fetch_card_image(self, name, path, art=None):
        self.downloads.append((name,art))
        return super().fetch_card_image(name,path,art)


def test_style_choice_persists_and_only_new_art_is_downloaded(tmp_path):
    strategy = StyledStrategy()
    app = Soriano(tmp_path, strategy)
    assert app.art_style == DEFAULT_STYLE == {"source": "", "frame": "any"}
    app.set_style_preference(LEGACY_STYLE)
    p = app.add(text="1 Blood Artist (avr) 86", tokens=False)
    assert p.resolved[0].card.art == "mpc:silvan"
    path = p.resolved[0].front_path
    original = path.read_bytes()
    app.set_art_style(p,0,"mpc:other")
    app.scan_batch(p,[0],best=True)
    app.scan_card(p,0,best=True)
    assert path.read_bytes() == original
    assert len(strategy.downloads) == 1
    assert app.get(p.id).resolved[0].card.art == "mpc:silvan"
    strategy = StyledStrategy()
    app = Soriano(tmp_path,strategy)
    assert app.art_style == {"source":"Other","frame":"full-art"}
    q = app.add(text="1 Blood Artist (2x2) 69\n1 Island", tokens=False)
    assert q.resolved[0].front_path == path
    assert q.resolved[0].card.art == "mpc:silvan"
    assert q.resolved[1].card.art == "mpc:other"
    assert strategy.downloads == [("Island","mpc:other")]
    assert len(strategy.prefs) == 1
    assert app.art_options(q,0)["options"][0]["value"] == "mpc:other"
    app.change_card(q,0,{"art":"mpc:other"})
    assert app.get(p.id).resolved[0].card.art == "mpc:other"
