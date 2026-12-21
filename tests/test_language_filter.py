"""English-only selection, including provider metadata and saved bank versions."""
import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.art_style import language_status, option_language, style_rank
from src.models import ArtOption, DeckCard
from src.multiuser import UserLibrary
from src.soriano import Soriano
from src.strategies.mtg import MTGStrategy, _mpc_art_option


def opt(marker, lang="", label="MPC · 1200 DPI", keywords="", source="Artist"):
    return ArtOption(value=marker, language=lang, label=label, keywords=keywords,
                     source=source, image_url="https://example.com/image.png")


@pytest.mark.parametrize("language,text,status", [
    ("JA", "", "foreign"), ("zh-Hans", "", "foreign"), ("DE", "", "foreign"),
    ("", "{FR} Bolt", "foreign"), ("", "Bolt [JP]", "foreign"),
    ("", "Bolt (Spanish)", "foreign"), ("en", "Bolt non-English", "foreign"),
    ("", "Bolt (日本語)", "foreign"), ("en", "Bolt textless", "textless"),
    ("EN", "Japanese Mystical Archive", "english"),
    ("en", "Phyrexian Arena", "english"), ("", "Bolt [M21] {123}", "unknown"),
])
def test_language_clues(language, text, status):
    assert language_status(language, text) == status


def test_foreign_dpi_and_style_never_win():
    pref = {"frame": "full-art", "source": "Artist"}
    foreign = opt("mpc:bad", "ja", "MPC · 1600 DPI", "Full Art")
    english = opt("scryfall:m21:1", "en", "Scryfall · 300 DPI")
    assert style_rank(english, pref) > style_rank(foreign, pref)
    assert option_language(opt("mpc:en", "en", "MPC · 900 DPI · 山田", source="山田")) == "english"


def test_mpc_requests_english_and_blocks_foreign_pinned_download(monkeypatch, tmp_path):
    strategy = MTGStrategy()
    monkeypatch.setattr(strategy, "_mpc_source_settings", lambda: [[1, True]])
    seen = []
    monkeypatch.setattr(strategy, "_mpc_post", lambda endpoint, payload: seen.append(payload))
    monkeypatch.setattr(strategy, "_mpc_json", lambda response: {"results": {}})
    strategy._mpc_editor_search(["Bolt"])
    assert seen[0]["searchSettings"]["filterSettings"]["languages"] == ["en"]
    foreign = {"identifier": "bad", "name": "Bolt", "language": "JA", "dpi": 1500,
               "downloadLink": "https://example.com/bad", "smallThumbnailUrl": "https://example.com/thumb"}
    english = dict(foreign, identifier="good", language="EN", dpi=600)
    monkeypatch.setattr(strategy, "_mpc_search_identifiers", lambda name: ["bad", "good"])
    monkeypatch.setattr(strategy, "_mpc_cards", lambda ids: [foreign, english])
    assert strategy._mpc_ranked_cards("Bolt") == [english]
    monkeypatch.setattr(strategy, "_mpc_card", lambda identifier: foreign)
    monkeypatch.setattr(strategy, "_download_image", lambda *args: pytest.fail("foreign download"))
    assert not strategy.fetch_card_image("Bolt", str(tmp_path / "bad.png"), "mpc:bad")
    assert not strategy.allow_english_art("Bolt", "mpc:bad")
    assert not strategy.has_exact_art("mpc:bad")
    assert option_language(_mpc_art_option(foreign)) == "foreign"


def test_official_foreign_print_never_downloads_either_face(monkeypatch, tmp_path):
    strategy = MTGStrategy()
    data = {"name":"Front // Back","lang":"ja","set":"mid","collector_number":"42",
            "layout":"transform","card_faces":[{"name":"Front"},{"name":"Back"}]}
    monkeypatch.setattr(strategy, "_lookup_scryfall_card", lambda *args: data)
    monkeypatch.setattr(strategy, "_api_get", lambda *args: None)
    monkeypatch.setattr(strategy, "_download_image", lambda *args: pytest.fail("foreign download"))
    assert not strategy.fetch_card_image("Front (mid) 42", str(tmp_path/"front.png"), "scryfall:mid:42")
    assert not strategy.fetch_card_back_image("Front (mid) 42", str(tmp_path/"back.png"), "scryfall:mid:42")
    assert not strategy.allow_english_art("Front (mid) 42", "scryfall:mid:42")
    # Same exact English printing can be used without breaking the pair.
    monkeypatch.setattr(strategy, "_api_get", lambda *args: dict(data, lang="en"))
    assert strategy.allow_english_art("Front (mid) 42", "scryfall:mid:42")
    assert strategy.soriano_faces(DeckCard(name="Front (mid) 42", quantity=1)).art == "scryfall:mid:42"


def test_old_gallery_and_language_review_preserve_selected_pixels(tmp_path):
    class Gallery(FakeStrategy):
        def list_art_options(self, name):
            return [opt("mpc:bad", "ja"), opt("mpc:good", "en")]
        def review_art_languages(self, refs):
            return {r:"foreign" for r in refs}
    app = Soriano(tmp_path, Gallery())
    p = app.add(text="1 Bolt", tokens=False)
    original = p.resolved[0].front_path.read_bytes()
    item = p.resolved[0]
    p.resolved[0] = item.model_copy(update={"card":item.card.model_copy(update={"art":"mpc:bad"})})
    app.store.save(p)
    app.catalog["Bolt"] = [opt("mpc:bad", label="MPC · 1600 DPI · Bolt (Japanese)").model_dump(),
                           opt("mpc:good","en").model_dump()]
    assert [o["value"] for o in app.art_options(p,0)["options"]] == ["mpc:good"]
    with pytest.raises(ValueError,match="inglés"):
        app.change_card(p,0,{"art":"mpc:bad"})
    app.review_languages(p,[0])
    assert app.detail(p)["entries"][0]["language_status"] == "foreign"
    assert app.get(p.id).resolved[0].front_path.read_bytes() == original
    assert app.get(p.id).resolved[0].card.art == "mpc:bad"


def test_shared_bad_variant_is_not_selected_or_offered(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    lib.accounts.set_password("alice","a long password")
    app = lib.get("alice")
    bad = lib.bank.add("Bolt", False, "mpc:bad", CARD_PNG,
                       option=opt("mpc:bad","ja"))
    good = lib.bank.add("Bolt", False, "mpc:good", CARD_BACK_PNG,
                        option=opt("mpc:good","en"))
    p = app.add(text="1 Bolt", tokens=False)
    assert str(p.resolved[0].front_path) == good["path"]
    assert [o["id"] for o in app.public_options(p,0)] == [good["id"]]
    with pytest.raises(ValueError):
        app.select_shared(p,0,"front",bad["id"])
    assert bad["id"] in lib.bank.records
