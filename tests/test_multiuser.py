"""Private projects/PDFs and shared immutable art in server mode."""
import base64
import io
import zipfile
import json
from http.server import ThreadingHTTPServer
from threading import Thread, Event
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest
from PIL import Image

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.art_style import style_rank
from src.models import ArtOption, DeckCard, ResolvedCard
from src.multiuser import UserLibrary
from src.server import handler_for
from src.soriano import Soriano


class ArtStrategy(FakeStrategy):
    supports_art = True

    def list_art_options(self, name):
        return [
            ArtOption(value="mpc:classic123", label="MPC · 600 DPI", source="Classic Artist",
                      image_url="https://example.com/classic.png"),
            ArtOption(value="mpc:fullart123", label="MPC · 900 DPI", source="New Artist",
                      keywords="Full Art", image_url="https://example.com/full.png"),
        ]

    def preferred_new_card(self, card, preference):
        option = max(self.list_art_options(card.name), key=lambda o: style_rank(o, preference))
        return card.model_copy(update={"art": option.value})

    def fetch_card_image(self, name, path, art=None):
        self.calls.append((name, art))
        Image.new("RGB", (63, 88), "blue" if art=="mpc:classic123" else "green").save(path)
        return True


def library(tmp_path):
    lib = UserLibrary(tmp_path, ArtStrategy)
    for name in ("alice", "bob"):
        lib.accounts.set_password(name, "long password " + name)
    return lib


def test_separate_choices_and_style_scopes(tmp_path):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    assert alice.art_style == {"source": "", "frame": "any"}
    alice.set_style_preference({"source": "Classic Artist", "frame": "standard"})
    a = alice.add(text="2 Bolt", tokens=False)
    another = alice.add(text="1 Bolt", tokens=False)
    old = a.resolved[0].front_path
    original = old.read_bytes()
    b = bob.add(text="1 Bolt", tokens=False)
    assert b.resolved[0].front_path == old
    assert bob.strategy.calls == []
    bob.lookup_arts("Bolt")
    bob.change_card(b, 0, {"art": "mpc:fullart123"})
    new = bob.get(b.id).resolved[0].front_path
    assert new != old and old.read_bytes() == original
    assert alice.get(a.id).resolved[0].front_path == old
    assert len(lib.bank.variants("Bolt")) == 2
    assert bob.art_style == {"source": "", "frame": "any"}
    alice.set_style_preference({"source": "New Artist", "frame": "full-art"})
    calls = len(alice.strategy.calls)
    result = alice.replace_style_batch(alice.get(a.id), [0])
    assert result["replaced"] == 1
    assert alice.get(a.id).resolved[0].front_path == new
    assert alice.get(another.id).resolved[0].front_path == old
    assert len(alice.strategy.calls) == calls
    assert alice.replace_style_batch(alice.get(another.id), [0])["replaced"] == 1
    alice.remove_project(a.id)
    assert old.is_file() and new.is_file()
    assert len(lib.bank.variants("Bolt")) == 2
    with pytest.raises(ValueError):
        alice.get(b.id)
    reopened = UserLibrary(tmp_path, ArtStrategy)
    assert reopened.get("alice").art_style == {"source":"New Artist", "frame":"full-art"}
    assert reopened.get("bob").get(b.id).resolved[0].front_path == new


def test_user_preferences_sync_and_independent_art(tmp_path):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    assert alice.preferences == {"sync_art_across_projects": True, "auto_download_pdf": True}
    alice.set_style_preference({"source": "Classic Artist", "frame": "standard"})
    a = alice.add(text="2 Bolt", tokens=False)
    another = alice.add(text="1 Bolt", tokens=False)
    b = bob.add(text="1 Bolt", tokens=False)
    old = a.resolved[0].front_path
    alice.change_card(a, 0, {"art": "mpc:fullart123"})
    new = alice.get(a.id).resolved[0].front_path
    assert new != old
    assert alice.get(another.id).resolved[0].front_path == new
    assert alice.get(a.id).resolved[0].card.quantity == 2
    assert bob.get(b.id).resolved[0].front_path == old
    alice.set_preferences({"sync_art_across_projects": False})
    # Explicit selection of an already stored variant follows the same scope.
    classic = next(r for r in lib.bank.variants("Bolt") if r["path"] == str(old))
    alice.change_card(alice.get(a.id), 0, {"shared_art": classic["id"]})
    assert alice.get(a.id).resolved[0].front_path == old
    assert alice.get(another.id).resolved[0].front_path == new
    alice.set_style_preference({"source": "New Artist", "frame": "full-art"})
    c = alice.add(text="1 Bolt", tokens=False)
    assert c.resolved[0].front_path == new
    assert alice.get(a.id).resolved[0].front_path == old
    assert all(bob.preferences.values())
    with pytest.raises(ValueError):
        alice.set_preferences({"auto_download_pdf": "false"})
    reopened = UserLibrary(tmp_path, ArtStrategy)
    assert not reopened.get("alice").preferences["sync_art_across_projects"]
    assert set(reopened.get("alice").preferences) == {"sync_art_across_projects", "auto_download_pdf"}
    assert all(reopened.get("bob").preferences.values())


def test_shared_variants_preserve_token_rules_identity_and_dfc(tmp_path):
    lib = library(tmp_path)
    a = lib.get("alice")
    first = lib.bank.add("Rat (tst) 1", True, "scryfall:tst:1", CARD_PNG)
    second = lib.bank.add("Rat (tst) 2", True, "scryfall:tst:2", CARD_BACK_PNG)
    assert [r["id"] for r in lib.bank.variants("Rat (tst) 1", True)] == [first["id"]]
    assert [r["id"] for r in lib.bank.variants("Rat (tst) 2", True)] == [second["id"]]
    p = a.add(text="1 Bolt", tokens=False)
    p = a.replace_token_list(p, "Rat (tst) 1")
    assert p.resolved[1].front_path == p.resolved[1].back_path
    with pytest.raises(ValueError):
        a.select_shared(p, 1, "front", second["id"])
    pair = lib.bank.add("Front // Back (mid) 42", False, "scryfall:mid:42", CARD_PNG, CARD_BACK_PNG)
    p = a.add(text="1 Front (mid) 42", tokens=False)
    item = p.resolved[0]
    assert item.card.requires_back
    assert str(item.front_path) == pair["path"] and str(item.back_path) == pair["back_path"]
    assert a.public_options(p, 0, "back") == []


def test_legacy_migration_copies_existing_art_and_private_custom_tokens(tmp_path):
    old = Soriano(tmp_path, ArtStrategy())
    old.set_style_preference({"source":"Classic Artist","frame":"standard"})
    p = old.add(text="3 Bolt", tokens=False)
    custom = old.create_token_project("Private custom")
    custom = old.add_custom_token(custom, {"name":"Unique private token",
        "front":base64.b64encode(CARD_PNG.read_bytes()).decode()})
    original = p.resolved[0].front_path
    lib = library(tmp_path)
    lib.migrate_legacy("alice")
    a,b = lib.get("alice"),lib.get("bob")
    copied = a.get(p.id)
    assert copied.card_count() == 3 and copied.resolved[0].front_path.is_file()
    assert copied.resolved[0].front_path.parent == lib.bank.assets
    assert original.is_file()
    assert a.get(custom.id).resolved[0].front_path.parent == lib.bank.assets
    assert lib.bank.variants("Unique private token", True) == []
    assert b.store.list() == []
    assert old.get(p.id).resolved[0].front_path == original
    with pytest.raises(ValueError):
        lib.migrate_legacy("alice")
    reopened = UserLibrary(tmp_path, ArtStrategy)
    assert reopened.get("alice").art_style == {"source":"Classic Artist","frame":"standard"}


def test_http_authentication_and_cross_account_access(tmp_path):
    lib = library(tmp_path)
    alice,bob = lib.get("alice"),lib.get("bob")
    a = alice.add(text="1 Bolt", tokens=False)
    b = bob.add(text="1 Bolt", tokens=False)
    private_pdf = alice.order([a.id])
    server = ThreadingHTTPServer(("127.0.0.1",0), handler_for(lib, secure_cookie=False))
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    def request(path, data=None, cookie=None):
        headers = {}
        if data is not None:
            headers["Content-Type"]="application/json"
        if cookie:
            headers["Cookie"]=cookie
        req = Request(base+path, data=json.dumps(data).encode() if data is not None else None,headers=headers)
        with urlopen(req, timeout=15) as result:
            return result.read(), result.headers
    def login(name):
        _, headers = request("/api/login",{"username":name,"password":"long password "+name})
        value = headers["Set-Cookie"]
        assert "HttpOnly" in value and "SameSite=Strict" in value
        return value.split(";")[0]
    try:
        assert b"Iniciar sesi" in request("/")[0]
        for path in ("/api/projects", "/api/art-style", "/api/preferences", "/api/collection/export", "/api/projects/"+a.id,
                     "/api/pdf/"+private_pdf.parent.name, "/api/shared-art/"+next(iter(lib.bank.records))):
            with pytest.raises(HTTPError) as error:
                request(path)
            assert error.value.code == 401
        ca,cb = login("alice"),login("bob")
        assert all(json.loads(request("/api/preferences",cookie=ca)[0]).values())
        request("/api/preferences", {"auto_download_pdf": False}, cb)
        assert not json.loads(request("/api/preferences",cookie=cb)[0])["auto_download_pdf"]
        assert json.loads(request("/api/preferences",cookie=ca)[0])["auto_download_pdf"]
        assert json.loads(request("/api/me",cookie=ca)[0])["username"]=="alice"
        assert [x["id"] for x in json.loads(request("/api/projects",cookie=cb)[0])] == [b.id]
        for path,data in [
            ("/api/projects/"+a.id,None),
            ("/api/projects/"+a.id+"/image/0/front",None),
            ("/api/projects/"+a.id+"/shared-arts/0",None),
            ("/api/projects/"+a.id+"/remove",{"confirm":True}),
            ("/api/projects/"+a.id+"/cards/0",{"quantity":99}),
            ("/api/order",{"ids":[a.id]}),
            ("/api/pdf/"+private_pdf.parent.name,None)]:
            with pytest.raises(HTTPError) as error:
                request(path,data,cb)
            assert error.value.code in (400,403,404)
        assert alice.get(a.id).card_count()==1
        assert request("/api/projects/"+a.id+"/common-back",cookie=ca)[0].startswith(b"\xff\xd8")
        with pytest.raises(HTTPError) as error:
            request("/api/projects/"+a.id+"/common-back",cookie=cb)
        assert error.value.code in (400,403,404)
        assert json.loads(request("/api/custom-token-bank",cookie=cb)[0]) == []
        package, headers = request("/api/collection/export",cookie=ca)
        assert "proxyforge-collection.zip" in headers["Content-Disposition"]
        with zipfile.ZipFile(io.BytesIO(package)) as z:
            assert [p["id"] for p in json.loads(z.read("manifest.json"))["projects"]] == [a.id]
        req = Request(base+"/api/collection/import",data=package,headers={"Cookie":cb,"Content-Type":"application/zip"})
        with urlopen(req, timeout=30) as response:
            report = json.load(response)
        assert [p["id"] for p in report["imported"]] == [a.id]
        assert bob.get(a.id).card_count() == alice.get(a.id).card_count()
        assert request("/api/pdf/"+private_pdf.parent.name,cookie=ca)[0].startswith(b"%PDF")
        options=json.loads(request("/api/projects/"+b.id+"/shared-arts/0",cookie=cb)[0])
        assert options and request(options[0]["image_url"],cookie=cb)[0].startswith(b"\xff\xd8")
        request("/api/art-style",{"source":"New Artist","frame":"full-art"},cb)
        assert bob.art_style["source"]=="New Artist" and alice.art_style["source"]==""
        request("/api/logout",{},cb)
        with pytest.raises(HTTPError) as error:
            request("/api/projects",cookie=cb)
        assert error.value.code==401
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_background_jobs_return_before_work_and_are_owner_scoped(tmp_path, monkeypatch):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    p = alice.add(text="1 Bolt", tokens=False)
    started, release = Event(), Event()
    original_order = alice.order
    def slow_order(ids, progress=None):
        started.set()
        if not release.wait(10):
            raise RuntimeError("Test did not release background job")
        return original_order(ids, progress=progress)
    monkeypatch.setattr(alice, "order", slow_order)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(lib, secure_cookie=False))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def request(path, data=None, cookie=None, headers=None):
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = cookie
        if isinstance(data, dict):
            h["Content-Type"] = "application/json"
            data = json.dumps(data).encode()
        with urlopen(Request(base + path, data=data, headers=h), timeout=5) as response:
            return response.status, response.read(), response.headers

    def login(name):
        _, _, headers = request("/api/login", {"username": name, "password": "long password " + name})
        return headers["Set-Cookie"].split(";")[0]

    def wait_result(identifier, cookie):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            _, data, _ = request("/api/progress/" + identifier, cookie=cookie)
            snapshot = json.loads(data)
            if snapshot["finished"]:
                return snapshot
            time.sleep(.05)
        pytest.fail("Background job did not finish")

    try:
        ca, cb = login("alice"), login("bob")
        identifier = "a" * 32
        headers = {"X-ProxyForge-Async": "1"}
        status, data, _ = request("/api/order", {"ids": [p.id], "operation": identifier}, ca, headers)
        assert status == 202 and json.loads(data) == {"operation": identifier}
        assert started.wait(2)
        assert not json.loads(request("/api/progress/" + identifier, cookie=ca)[1])["finished"]
        with pytest.raises(HTTPError) as error:
            request("/api/progress/" + identifier, cookie=cb)
        assert error.value.code == 404
        with pytest.raises(HTTPError) as error:
            request("/api/order", {"ids": [p.id], "operation": identifier}, ca, headers)
        assert error.value.code == 400
        release.set()
        finished = wait_result(identifier, ca)
        assert finished["error"] is None
        assert request(finished["result"]["url"], cookie=ca)[1].startswith(b"%PDF")
        with pytest.raises(HTTPError) as error:
            request(finished["result"]["url"], cookie=cb)
        assert error.value.code in (400, 403, 404)

        identifier = "b" * 32
        status, _, _ = request("/api/import", {"text": "1 Bolt", "tokens": False, "operation": identifier}, cb, headers)
        assert status == 202
        finished = wait_result(identifier, cb)
        assert finished["error"] is None and len(finished["result"]["projects"]) == 1

        package = request("/api/collection/export", cookie=ca)[1]
        identifier = "c" * 32
        status, _, _ = request("/api/collection/import", package, cb,
            {"Content-Type": "application/zip", "X-ProxyForge-Operation": identifier, **headers})
        assert status == 202
        finished = wait_result(identifier, cb)
        assert finished["error"] is None
        assert [x["id"] for x in finished["result"]["imported"]] == [p.id]
        assert not list(bob.transfer_dir.iterdir())

        identifier = "d" * 32
        status, _, _ = request("/api/collection/import", b"invalid ZIP", cb,
            {"Content-Type": "application/zip", "X-ProxyForge-Operation": identifier, **headers})
        assert status == 202
        finished = wait_result(identifier, cb)
        assert finished["error"] and finished["result"] is None
        assert not list(bob.transfer_dir.iterdir())
    finally:
        release.set()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_custom_marker_upload_bypasses_lookup_only_for_explicit_token_faces(tmp_path, monkeypatch):
    lib = library(tmp_path)
    alice = lib.get("alice")
    p = alice.add(text="1 Bolt", tokens=False)
    p.resolved.append(ResolvedCard(card=DeckCard(name="White", back_name="White", quantity=1)))
    alice.store.save(p)
    calls = []
    def verify(card):
        calls.append(card.name)
        return None
    monkeypatch.setattr(alice.strategy, "soriano_faces", verify, raising=False)
    image = base64.b64encode(CARD_PNG.read_bytes()).decode()
    data = {"image": image, "face": "front"}
    with pytest.raises(ValueError, match="verificar"):
        alice.change_card(p, 1, data)
    assert calls == ["White"]
    calls.clear()
    with pytest.raises(ValueError):
        alice.change_card(p, 0, dict(data, custom_token_face=True))
    p = alice.change_card(p, 1, dict(data, custom_token_face=True))
    saved = alice.get(p.id).resolved[1]
    assert saved.card.name == saved.card.back_name == "custom: White"
    assert saved.front_path.is_file()
    assert not calls
    p = alice.change_card(p, 1, {"image": image, "face": "back"})
    assert alice.get(p.id).resolved[1].back_path.is_file()
    assert not calls
    p.resolved.append(ResolvedCard(card=DeckCard(name="Official token", quantity=1, requires_back=True)))
    alice.store.save(p)
    with pytest.raises(ValueError):
        alice.change_card(p, 2, dict(data, custom_token_face=True))


def test_custom_marker_does_not_relabel_different_paired_face(tmp_path, monkeypatch):
    lib = library(tmp_path)
    alice = lib.get("alice")
    p = alice.add(text="1 Bolt", tokens=False)
    p.resolved.append(ResolvedCard(card=DeckCard(name="White", back_name="Soldier", quantity=2)))
    alice.store.save(p)
    monkeypatch.setattr(alice.strategy, "soriano_faces", lambda card: None, raising=False)
    image = base64.b64encode(CARD_PNG.read_bytes()).decode()
    p = alice.change_card(p, 1, {"image": image, "custom_token_face": True})
    item = alice.get(p.id).resolved[1]
    assert item.card.name == "custom: White"
    assert item.card.back_name == "Soldier"
    assert item.card.quantity == 2
    assert item.back_path is None
