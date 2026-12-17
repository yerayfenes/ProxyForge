"""Offline application/cache/HTTP regression tests (no browser or Streamlit)."""
from http.server import HTTPServer
from threading import Thread
from urllib.request import Request, urlopen
import json

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.exporter import Exporter
from src.models import DeckCard, ResolvedCard
from src.projects import Project, ProjectStore
from src.server import handler_for
from src.soriano import Soriano


def test_cache_across_projects_and_restart(tmp_path):
    strategy = FakeStrategy()
    app = Soriano(tmp_path, strategy)
    first = app.add(text="2 Bolt", name="first", tokens=False)
    second = app.add(text="3 Bolt", name="second", tokens=False)
    assert strategy.calls == ["Bolt"]
    assert first.resolved[0].front_path == second.resolved[0].front_path
    assert first.resolved[0].front_path.parent == tmp_path / "output" / "images"
    assert first.card_count() == 2 and second.card_count() == 3
    another = FakeStrategy()
    reopened = Soriano(tmp_path, another)
    third = reopened.add(text="1 Bolt", name="third", tokens=False)
    assert another.calls == []
    assert third.resolved[0].front_path == first.resolved[0].front_path


def test_cache_distinguishes_printings_and_faces(tmp_path):
    ex = Exporter(FakeStrategy(), str(tmp_path), shared_images_dir=tmp_path / "images")
    assert ex.cache_key(None, "Bolt", "mpc:abcdefgh") != ex.cache_key(None, "Bolt", "mpc:ijklmnop")
    assert ex.cache_key(None, "Bolt (m21) 1", "mpc:abcdefgh") == ex.cache_key(None, "Bolt", "mpc:abcdefgh")
    assert ex.cache_key(None, "Bolt", None) != ex.cache_key(None, "Bolt", None, automatic_back=True)
    assert ex.cache_key(None, "Bolt (m21) 1", None) != ex.cache_key(None, "Bolt (m10) 1", None)


def test_migration_reuses_existing_files(tmp_path):
    old = tmp_path / "output" / "mtg" / "legacy" / "images"
    old.mkdir(parents=True)
    front = old / "Bolt.png"
    front.write_bytes(CARD_PNG.read_bytes())
    store = ProjectStore(tmp_path / "output" / "projects")
    p = Project(name="Old", resolved=[ResolvedCard(card=DeckCard(name="Bolt", quantity=1),
                front_path=front)], token_start=1, common_back=CARD_BACK_PNG)
    store.save(p)
    strategy = FakeStrategy()
    app = Soriano(tmp_path, strategy)
    restored = app.get(p.id)
    assert restored.resolved[0].front_path.parent == app.cache
    assert not front.is_file()
    new = app.add(text="1 Bolt", name="New", tokens=False)
    assert new.resolved[0].front_path == restored.resolved[0].front_path
    assert strategy.calls == []


def test_http_smoke(tmp_path):
    app = Soriano(tmp_path, FakeStrategy())
    server = HTTPServer(("127.0.0.1", 0), handler_for(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    def request(path, data=None):
        req = Request(base + path, data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json"} if data is not None else {})
        with urlopen(req, timeout=15) as result:
            return result.read()
    try:
        assert b"Magic" in request("/")
        assert b"function" in request("/app.js")
        result = json.loads(request("/api/import", {"text":"2 Bolt", "name":"Test", "tokens":False}))
        pid = result["projects"][0]["id"]
        assert not result["errors"]
        assert result["projects"][0]["new_indexes"] == [0]
        cached = json.loads(request("/api/import", {"text":"3 Bolt (m21) 1", "tokens":False}))
        assert not cached["errors"]
        assert cached["projects"][0]["new_indexes"] == []
        assert cached["projects"][0]["reused_entries"] == 1
        assert cached["projects"][0]["unique_missing_faces"] == 0
        assert app.strategy.calls == ["Bolt"]
        assert json.loads(request("/api/projects/" + pid))["cards"] == 2
        assert request("/api/projects/" + pid + "/image/0/front").startswith(b"\xff\xd8")
        result = json.loads(request("/api/order", {"ids":[pid]}))
        assert request(result["url"]).startswith(b"%PDF")
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
