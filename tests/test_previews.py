"""UI previews must not repeatedly decode high-resolution print assets."""
from PIL import Image
from src.previews import PreviewCache
from src.padding import analyze_padding
from src.exporter import estimate_print_dpi, _source_bleed_mm
from src.soriano import Soriano
from mocks import FakeStrategy


def test_preview_cache_reuses_analysis_across_restart_and_invalidates(tmp_path, monkeypatch):
    source = tmp_path / "card.png"
    Image.new("RGB", (630, 880), "navy").save(source)
    original = source.read_bytes()
    cache = PreviewCache(tmp_path / "cache")
    info = cache.info(source)
    assert info["dpi"] == estimate_print_dpi(source)
    padding = analyze_padding(source, _source_bleed_mm(source))
    assert info["padding"]["zoom"] == round(padding.zoom, 4)
    first = cache.jpeg(source, True)
    assert first.startswith(b"\xff\xd8")
    assert source.read_bytes() == original
    reopened = PreviewCache(tmp_path / "cache")
    import src.previews as previews
    original_open = previews.Image.open
    calls = []
    def track(*args, **kwargs):
        calls.append(args[0])
        return original_open(*args, **kwargs)
    monkeypatch.setattr(previews.Image, "open", track)
    assert reopened.info(source) == info
    assert reopened.jpeg(source, True) == first
    assert reopened.jpeg(source, False).startswith(b"\xff\xd8")
    assert calls == []
    Image.new("RGB", (1260, 1760), "orange").save(source)
    assert reopened.info(source)["dpi"] == 2 * info["dpi"]
    assert len(calls) == 1
    assert reopened.jpeg(source, True) != first
    assert len(calls) == 1
    assert len(list((tmp_path / "cache").glob("*.jpg"))) == 2


def test_project_details_and_thumbnails_share_cache(tmp_path, monkeypatch):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.add(text="2 Bolt", tokens=False)
    first = app.detail(p)
    import src.previews as previews
    def forbidden(*args, **kwargs):
        raise AssertionError("Warm UI cache must not decode original")
    monkeypatch.setattr(previews.Image, "open", forbidden)
    assert app.detail(p) == first
    assert app.previews.jpeg(p.resolved[0].front_path, True).startswith(b"\xff\xd8")
