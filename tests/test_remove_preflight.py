"""Project removal and Soriano printer preflight regression tests."""
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.server import HTTPServer
from threading import Thread

import pytest
from mocks import CARD_PNG, FakeStrategy
from src.soriano import Soriano
from src.server import handler_for
from src.exporter import Exporter, _mm_to_pt


def test_removing_project_keeps_shared_images(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    first = app.add(text="2 Bolt", name="First", tokens=False)
    second = app.add(text="3 Bolt", name="Second", tokens=False)
    path = first.resolved[0].front_path
    assert path == second.resolved[0].front_path
    app.remove_project(first.id)
    assert [p.id for p in app.store.list()] == [second.id]
    assert (app.output / "deleted-projects" / (first.id + ".json")).is_file()
    assert path.is_file()
    reopened = Soriano(tmp_path, FakeStrategy())
    assert reopened.get(second.id).resolved[0].front_path.is_file()
    reopened.remove_project(second.id)
    third = reopened.add(text="1 Bolt", name="Third", tokens=False)
    assert third.resolved[0].front_path == path
    assert reopened.strategy.calls == []


def test_remove_requires_confirmation(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    p = app.create_token_project("Custom")
    server = HTTPServer(("127.0.0.1", 0), handler_for(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def request(confirm):
        return urlopen(Request(f"http://127.0.0.1:{server.server_port}/api/projects/{p.id}/remove",
                               data=json.dumps({"confirm": confirm}).encode(),
                               headers={"Content-Type": "application/json"}), timeout=5)
    try:
        with pytest.raises(HTTPError) as error:
            request(False)
        assert error.value.code == 400
        assert app.get(p.id).name == "Custom"
        with request(True) as response:
            assert json.load(response)["removed"]
        assert app.store.list() == []
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_soriano_preflight_rejects_reduced_bleed_and_clipped_marks(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), soriano=True)
    geo = exporter._page_geometry()
    exporter._validate_soriano_geometry(geo)
    assert geo.gap - 2*geo.bleed == pytest.approx(_mm_to_pt(1))
    with pytest.raises(ValueError, match="2 mm"):
        exporter._validate_soriano_geometry(geo._replace(bleed=_mm_to_pt(1.5)))
    with pytest.raises(ValueError, match="non-overlapping"):
        exporter._validate_soriano_geometry(geo._replace(gap=_mm_to_pt(3)))
    with pytest.raises(ValueError, match="crop marks"):
        exporter._validate_soriano_geometry(geo._replace(start_x=_mm_to_pt(4)))
