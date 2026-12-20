"""Import strategy and real progress counters, with owner-isolated polling."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from threading import Event, Thread
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

from mocks import FakeStrategy
from src.models import DeckCard
from src.multiuser import UserLibrary
from src.progress import ProgressRegistry
from src.server import handler_for
from src.soriano import Soriano
from src.strategies.mtg import MTGStrategy


def test_progress_registry_is_owner_scoped():
    registry = ProgressRegistry()
    identifier = "a"*32
    update = registry.begin("alice", identifier, "Import")
    assert registry.get("bob", identifier) is None
    update("Images", 2, 5)
    assert registry.get("alice", identifier)["done"] == 2
    with pytest.raises(ValueError):
        registry.begin("alice", identifier, "Other")
    registry.finish("alice", identifier)
    assert registry.get("alice", identifier)["finished"]
    assert registry.get("alice", identifier)["total"] == 5


def test_exact_official_printing_is_preferred_without_changing_pair(monkeypatch):
    strategy = MTGStrategy()
    data = {"name":"Bolt","lang":"en","set":"m21","collector_number":"42",
            "image_uris":{"png":"https://example.com/bolt.png"}}
    monkeypatch.setattr(strategy, "_resolve_card", lambda *args: data)
    card = DeckCard(name="Bolt (m21) 42", quantity=2)
    result = strategy.preferred_import_printing(card)
    assert result.art == "scryfall:m21:42"
    assert result.quantity == 2
    data["lang"] = "ja"
    assert strategy.preferred_import_printing(card) is None
    data["lang"] = "en"
    data["collector_number"] = "43"
    assert strategy.preferred_import_printing(card) is None
    data.update(name="Front // Back", layout="transform", collector_number="42")
    result = strategy.preferred_import_printing(DeckCard(name="Front (m21) 42",quantity=1))
    assert result.requires_back and result.art=="scryfall:m21:42"


class PrintingStrategy(FakeStrategy):
    supports_art = True
    def __init__(self):
        super().__init__()
        self.exact = []
        self.preferred = []
    def preferred_import_printing(self, card):
        self.exact.append(card.name)
        if "Bolt" in card.name:
            return card.model_copy(update={"art":"scryfall:m21:42"})
        return None
    def preferred_new_card(self, card, preference):
        self.preferred.append(card.name)
        return card.model_copy(update={"art":"mpc:style"})


def test_import_option_reuses_bank_and_falls_back_to_style(tmp_path):
    strategy = PrintingStrategy()
    app = Soriano(tmp_path, strategy)
    original = app.add(text="1 Island", tokens=False)
    strategy.preferred.clear()
    events = []
    p = app.add(text="2 Bolt (m21) 42\n1 Island\n1 Plains", tokens=False,
                respect_printing=True, progress=lambda stage,done=0,total=0:events.append((stage,done,total)))
    assert set(strategy.exact) == {"Bolt (m21) 42","Plains"}
    assert strategy.preferred == ["Plains"]
    assert p.resolved[0].card.art == "scryfall:m21:42"
    assert p.resolved[1].front_path == original.resolved[0].front_path
    assert p.resolved[2].card.art == "mpc:style"
    assert ("Resolviendo imágenes", 2, 2) in events
    assert ("Organizando cartas y fichas", 3, 3) in events
    assert all(0<=done<=total for _,done,total in events)
    order_events=[]
    pdf=app.order([p.id],progress=lambda stage,done=0,total=0:order_events.append((stage,done,total)))
    assert pdf.is_file()
    assert any(stage=="Preparando imágenes de impresión" and done==total and total>0
               for stage,done,total in order_events)
    assert ("Maquetando hojas a doble cara",1,1) in order_events
    order_events.clear()
    assert app.order([p.id],progress=lambda stage,done=0,total=0:order_events.append((stage,done,total)))==pdf
    assert ("PDF existente listo",1,1) in order_events


def test_http_progress_does_not_wait_for_import_lock_and_is_private(tmp_path, monkeypatch):
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice","bob"):
        lib.accounts.set_password(name,"long password "+name)
    app = lib.get("alice")
    started, release = Event(), Event()
    original = app.add
    def paused(*args, **kwargs):
        kwargs["progress"]("Descargando imágenes", 2, 5)
        started.set()
        assert release.wait(10)
        return original(*args, **kwargs)
    monkeypatch.setattr(app,"add",paused)
    server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(lib,secure_cookie=False))
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    base=f"http://127.0.0.1:{server.server_port}"
    identifier="b"*32
    def request(path,data=None,cookie=None):
        headers={"Content-Type":"application/json"} if data is not None else {}
        if cookie:
            headers["Cookie"]=cookie
        req=Request(base+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
        with urlopen(req,timeout=10) as response:
            return json.loads(response.read()),response.headers
    try:
        ca=request("/api/login",{"username":"alice","password":"long password alice"})[1]["Set-Cookie"].split(";")[0]
        cb=request("/api/login",{"username":"bob","password":"long password bob"})[1]["Set-Cookie"].split(";")[0]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(request,"/api/import",{"text":"1 Bolt","tokens":False,"operation":identifier},ca)
            try:
                assert started.wait(5)
                progress,_=request("/api/progress/"+identifier,cookie=ca)
                assert progress["done"]==2 and progress["total"]==5
                assert not progress["finished"]
                with pytest.raises(HTTPError) as error:
                    request("/api/progress/"+identifier,cookie=cb)
                assert error.value.code==404
                with pytest.raises(HTTPError) as error:
                    request("/api/progress/"+identifier)
                assert error.value.code==401
            finally:
                release.set()
            result,_=future.result()
            assert result["projects"] and not result["errors"]
        progress,_=request("/api/progress/"+identifier,cookie=ca)
        assert progress["finished"]
    finally:
        release.set()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
