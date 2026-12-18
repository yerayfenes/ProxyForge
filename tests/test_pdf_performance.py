"""Streaming PDF regressions: preserve geometry/pixels while bounding memory."""
import re
from collections import Counter

import pytest
from PIL import Image

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.exporter import Exporter
from src.models import DeckCard, ResolvedCard
from src.pdf import PdfWriter, draw_image_ops, _png_idat
from src.soriano import Soriano


def test_streaming_writer_xref_and_atomic_output(tmp_path):
    target = tmp_path / "out.pdf"
    with PdfWriter(stream_path=target) as writer:
        name = writer.add_image(CARD_PNG)
        assert writer.add_image(CARD_PNG) == name
        writer.add_page(595, 842, draw_image_ops(name, (178, 0, 0, 249, 20, 20)))
        assert all(not obj for obj in writer._objects)
        assert not target.exists()
        writer.save(target)
    pdf = target.read_bytes()
    assert _png_idat(CARD_PNG.read_bytes()) in pdf
    assert pdf.count(b"/Subtype /Image") == 1
    xref = int(re.search(rb"startxref\n(\d+)", pdf)[1])
    assert pdf[xref:].startswith(b"xref")
    for number, offset in enumerate(re.findall(rb"(\d{10}) 00000 n", pdf[xref:]), 1):
        assert pdf[int(offset):].startswith(f"{number} 0 obj".encode())
    assert not list(tmp_path.glob(".pdf-*.tmp"))
    with pytest.raises(RuntimeError):
        with PdfWriter(stream_path=target) as writer:
            writer.add_image(CARD_BACK_PNG)
            raise RuntimeError("interrupted render")
    assert target.read_bytes() == pdf
    assert not list(tmp_path.glob(".pdf-*.tmp"))


def test_parallel_export_decodes_each_unique_source_once(tmp_path, monkeypatch):
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True)
    exporter.pdf_workers = 4
    entries = [ResolvedCard(card=DeckCard(name="DFC", quantity=10, requires_back=True),
                           front_path=CARD_PNG, back_path=CARD_BACK_PNG),
               ResolvedCard(card=DeckCard(name="Other", quantity=3),
                            front_path=CARD_BACK_PNG, back_path=CARD_PNG)]
    opened = []
    original = Image.open
    def track(path, *args, **kwargs):
        opened.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Image, "open", track)
    pdf = exporter.render_pdfs("parallel", entries)[0].read_bytes()
    assert Counter(opened) == {CARD_PNG: 1, CARD_BACK_PNG: 1}
    assert pdf.count(b"/Subtype /Image") == 2
    assert len(re.findall(rb"/Type /Page(?!s)", pdf)) == 4
    exporter.pdf_workers = 1
    assert exporter.render_pdfs("serial", entries)[0].read_bytes() == pdf


def test_unchanged_order_reuses_pdf_but_changed_art_and_truncated_pdf_do_not(tmp_path, monkeypatch):
    app = Soriano(tmp_path, FakeStrategy())
    project = app.add(text="2 Bolt", tokens=False)
    first = app.order([project.id])
    original = app.exporter.render_pdfs
    calls = []
    def track(*args):
        calls.append(args[0])
        return original(*args)
    monkeypatch.setattr(app.exporter, "render_pdfs", track)
    assert app.order([project.id]) == first
    assert calls == []
    first.write_bytes(b"%PDF-")
    assert app.order([project.id]) == first
    assert first.read_bytes().endswith(b"%%EOF\n")
    assert len(calls) == 1
    Image.new("RGB", (63, 88), "purple").save(project.resolved[0].front_path)
    second = app.order([project.id])
    assert second != first
    assert len(calls) == 2
    assert app.order([project.id]) == second
    assert len(calls) == 2
