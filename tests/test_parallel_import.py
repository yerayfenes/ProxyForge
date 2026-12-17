"""Parallel import and actual duplex layout regression checks, entirely offline."""
from threading import Lock, Barrier
from pathlib import Path
from PIL import Image, ImageDraw
import pytest

from mocks import FakeStrategy, FakeSession, FakeResponse, CARD_PNG
from src.soriano import Soriano
from src.strategies.mtg import MTGStrategy
from src.projects import combine_projects
from src.exporter import _mm_to_pt


class ParallelStrategy(FakeStrategy):
    def __init__(self):
        super().__init__()
        self.lock = Lock()
        self.barrier = Barrier(2, timeout=5)
        self.active = self.peak = 0

    def fetch_card_image(self, card_name, output_path, art=None):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            self.barrier.wait()
            return super().fetch_card_image(card_name, output_path, art)
        finally:
            with self.lock:
                self.active -= 1


def test_import_downloads_unique_names_concurrently(tmp_path, monkeypatch):
    monkeypatch.setenv("PROXYFORGE_WORKERS", "4")
    strategy = ParallelStrategy()
    app = Soriano(tmp_path, strategy)
    p = app.add(text="2 Bolt (m21) 1\n3 Bolt (m10) 2\n4 Island", tokens=False)
    assert strategy.peak == 2  # barrier proves real overlap, not timing guesswork
    assert len(strategy.calls) == 2
    assert p.card_count() == 9
    assert p.resolved[0].front_path == p.resolved[1].front_path
    assert p.resolved[0].front_path.name == "Bolt.png"
    q = app.add(text="5 Bolt (cmm) 3\n6 Island", tokens=False)
    assert len(strategy.calls) == 2
    assert q.card_count() == 11


def test_art_catalog_scan_overlaps_and_persists(tmp_path, monkeypatch):
    from src.models import ArtOption
    class Gallery(FakeStrategy):
        def __init__(self):
            super().__init__()
            self.barrier = Barrier(2, timeout=5)
            self.searches = []
        def list_art_options(self, name):
            self.barrier.wait()
            self.searches.append(name)
            return [ArtOption(value="m21:1", label="Scryfall · 300 DPI",
                              image_url="https://example.com/image.png")]
    monkeypatch.setenv("PROXYFORGE_WORKERS", "4")
    strategy = Gallery()
    app = Soriano(tmp_path, strategy)
    p = app.add(text="1 Bolt\n1 Island", tokens=False)
    assert app.scan_batch(p, [0,1]) == {"scanned": 2, "errors": []}
    assert sorted(strategy.searches) == ["Bolt","Island"]
    app.scan_batch(p,[0,1])
    assert len(strategy.searches) == 2
    assert app.art_options(p,0)["total"] == 1


def mtg_fixture(monkeypatch, fail_reverse=False):
    """Use actual MTG DFC verification and download routing with fake HTTP."""
    dfc = {"name":"Ojer Taq, Deepest Foundation // Temple of Civilization",
           "set":"lci", "collector_number":"26", "layout":"transform",
           "card_faces":[
               {"name":"Ojer Taq, Deepest Foundation", "image_uris":{"png":"https://example.com/front.png"}},
               {"name":"Temple of Civilization", "image_uris":{"png":"https://example.com/reverse.png"}}]}
    plain = {"name":"Plains","set":"lci","collector_number":"291","layout":"normal",
             "image_uris":{"png":"https://example.com/plains.png"}}
    strategy = MTGStrategy(min_request_interval=0, mpc_min_request_interval=0)
    strategy._session = FakeSession({"cards/collection":FakeResponse(json_data={"data":[dfc,plain]})})
    monkeypatch.setattr(strategy, "prefetch", lambda cards: None)
    monkeypatch.setattr(strategy, "_mpc_same_printing", lambda *args: None)
    calls = []
    def download(url, output_path):
        calls.append(url)
        if fail_reverse and url.endswith("reverse.png"):
            return False
        # Different face colors and padding profiles; no third-party art needed.
        color = "orange" if url.endswith("front.png") else "blue" if url.endswith("reverse.png") else "green"
        im = Image.new("RGB",(630,880),"black")
        inset = 55 if color == "orange" else 22
        ImageDraw.Draw(im).rectangle((inset,inset,629-inset,879-inset),fill=color)
        im.save(output_path)
        return True
    monkeypatch.setattr(strategy,"_download_image",download)
    return strategy,calls


def test_dfc_actual_strategy_import_and_multi_sheet_mirroring(tmp_path, monkeypatch):
    strategy,calls = mtg_fixture(monkeypatch)
    app = Soriano(tmp_path,strategy)
    p = app.add(text="1 Ojer Taq, Deepest Foundation (lci) 26\n9 Plains (lci) 291",tokens=False)
    front = p.resolved[0]
    assert front.card.requires_back
    assert front.card.art == "scryfall:lci:26"
    assert front.back_path != p.common_back and front.back_path.is_file()
    assert sorted(calls) == ["https://example.com/front.png","https://example.com/plains.png","https://example.com/reverse.png"]
    assert sum("cards/collection" in s for s in strategy._session.calls) == 1
    assert all("cards/lci/" not in s for s in strategy._session.calls)
    # Reuse the official pair from the shared bank, including front-name alias.
    q = app.add(text="1 Ojer Taq, Deepest Foundation (lci) 26",tokens=False)
    assert q.resolved[0].front_path == front.front_path
    assert q.resolved[0].back_path == front.back_path
    assert len(calls) == 3
    combined = combine_projects([p,q])
    seen = []
    original = app.exporter._card_ops
    def track(writer, geo, image, col, row, tone, image_geometry=None):
        seen.append((image,col,row))
        return original(writer,geo,image,col,row,tone,image_geometry)
    monkeypatch.setattr(app.exporter,"_card_ops",track)
    pdf = app.exporter.render_pdfs("dfc_test",combined)[0]
    assert pdf.read_bytes().startswith(b"%PDF")
    # First DFC: top-left front, top-right back. Second DFC: page 3
    # column 1, page 4 mirrored column 1; regular Plains uses common back.
    assert seen[0] == (front.front_path,0,0)
    assert seen[9] == (front.back_path,2,0)
    assert seen[10][0] == p.common_back
    assert seen[19] == (front.front_path,1,0)
    assert seen[21] == (front.back_path,1,0)
    geo = app.exporter._page_geometry()
    assert geo.bleed == pytest.approx(_mm_to_pt(2))
    assert geo.card_w == pytest.approx(_mm_to_pt(63))


def test_dfc_download_failure_blocks_export_even_with_common_back(tmp_path, monkeypatch):
    strategy,calls = mtg_fixture(monkeypatch,fail_reverse=True)
    app = Soriano(tmp_path,strategy)
    p = app.add(text="1 Ojer Taq, Deepest Foundation (lci) 26\n1 Plains (lci) 291",tokens=False)
    assert p.resolved[0].card.requires_back
    assert p.resolved[0].back_path is None
    with pytest.raises(ValueError,match="reverso propio"):
        app.order([p.id])


@pytest.mark.parametrize("layout", ["modal_dfc", "double_faced_token", "reversible_card"])
def test_other_physical_double_face_layouts(monkeypatch, layout):
    from src.models import DeckCard
    strategy = MTGStrategy()
    data = {"name":"Front // Back","set":"mid","collector_number":"42","layout":layout,
            "card_faces":[{"name":"Front","image_uris":{"png":"https://example.com/front.png"}},
                          {"name":"Back","image_uris":{"png":"https://example.com/back.png"}}]}
    monkeypatch.setattr(strategy,"_resolve_card",lambda *args:data)
    verified = strategy.soriano_faces(DeckCard(name="Front (mid) 42",quantity=1))
    assert verified.requires_back
    assert verified.art == "scryfall:mid:42"
    assert verified.back_name is None


def test_parallel_dpi_upgrade_falls_back_and_keeps_manual_choices(tmp_path):
    from src.models import ArtOption
    class Upgrade(FakeStrategy):
        def list_art_options(self,name):
            return [ArtOption(value="mpc:highest",label="MPC · 1200 DPI",image_url="https://example.com/a"),
                    ArtOption(value="mpc:second",label="MPC · 800 DPI",image_url="https://example.com/b")]
        def fetch_card_image(self,name,path,art=None):
            if art == "mpc:highest":
                return False
            if art == "mpc:second":
                Image.new("RGB",(1890,2640),"orange").save(path)
                return True
            return super().fetch_card_image(name,path,art)
    app = Soriano(tmp_path,Upgrade())
    p = app.add(text="1 Bolt\n1 Plains",tokens=False)
    app.selections["plains"]["manual"] = True
    previous = p.resolved[1].card.art
    # Automatic fallback is now permitted only for a genuinely missing image.
    p.resolved[0].front_path.unlink()
    app.scan_batch(p,[0,1],best=True)
    p = app.get(p.id)
    assert p.resolved[0].card.art == "mpc:second"
    assert p.resolved[1].card.art == previous
    assert app.selections["plains"]["manual"]
