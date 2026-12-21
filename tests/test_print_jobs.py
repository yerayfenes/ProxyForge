"""Temporary print jobs retain duplex pairing and account isolation."""
import json
import os
import re
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from mocks import FakeStrategy
from src.multiuser import UserLibrary
from src.print_jobs import PrintShares, PrintSpool, split_entries, DELIVERED_SECONDS, UNDOWNLOADED_SECONDS
from src.projects import combine_projects
from src.server import handler_for


def library(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice", "bob", "charlie"):
        lib.accounts.set_password(name, "long password " + name)
    return lib


def test_split_preserves_order_quantities_and_duplex_backs(tmp_path):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    a = alice.add(text="10 Bolt", tokens=False)
    b = bob.add(text="11 Island", tokens=False)
    entries = combine_projects([a, b])
    batches = split_entries(entries, 1)
    assert [sum(i.card.quantity for i in batch) for batch in batches] == [9, 9, 3]
    assert [[i.card.quantity for i in batch] for batch in batches] == [[9], [1, 8], [3]]
    assert all(i.back_path is not None for batch in batches for i in batch)
    assert [i.card.quantity for i in entries] == [10, 11]
    assert len(split_entries(entries, 0)) == 1
    for invalid in (-1, 101, True, 1.5):
        with pytest.raises(ValueError):
            split_entries(entries, invalid)


def test_print_share_grant_and_revoke(tmp_path):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    project = alice.add(text="1 Bolt", tokens=False)
    grants = PrintShares(lib)
    refs = [{"owner": "alice", "id": project.id}]
    with pytest.raises(ValueError):
        grants.projects("bob", refs)
    with pytest.raises(ValueError):
        grants.change("bob", bob, {"recipient": "charlie", "ids": [project.id], "grant": True})
    grants.change("alice", alice, {"recipient": "bob", "ids": [project.id], "grant": True})
    assert grants.projects("bob", refs)[0].id == project.id
    assert grants.list("bob")["incoming"][0]["owner"] == "alice"
    assert grants.list("charlie")["incoming"] == []
    with pytest.raises(ValueError):
        grants.projects("charlie", refs)
    grants.change("alice", alice, {"recipient": "bob", "ids": [project.id], "grant": False})
    with pytest.raises(ValueError):
        grants.projects("bob", refs)


def test_spool_expiry_and_failed_transfer(tmp_path):
    spool = PrintSpool(tmp_path)
    job = "a" * 32
    folder = tmp_path / "alice" / job
    folder.mkdir(parents=True)
    first, second = folder / "part-001.pdf", folder / "part-002.pdf"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    with pytest.raises(OSError):
        with spool.download("alice", job, first.name):
            raise OSError("disconnected")
    assert not (folder / (first.name + ".sent")).exists()
    with spool.download("alice", job, first.name):
        with pytest.raises(ValueError):
            spool.delete("alice", job)
        with spool.download("alice", job, second.name):
            spool.sweep(force=True)
    marker = folder / (first.name + ".sent")
    old = time.time() - DELIVERED_SECONDS - 10
    os.utime(marker, (old, old))
    spool.sweep(force=True)
    assert not first.exists() and second.exists()
    assert spool.delete("bob", job)["deleted"]
    assert second.exists()
    spool.delete("alice", job)
    assert not folder.exists()

    folder.mkdir()
    second.write_bytes(b"undownloaded")
    old = time.time() - UNDOWNLOADED_SECONDS - 10
    os.utime(second, (old, old))
    spool.sweep(force=True)
    assert not folder.exists()


def test_http_shared_split_print_and_owner_only_download(tmp_path):
    lib = library(tmp_path)
    alice, bob = lib.get("alice"), lib.get("bob")
    a = alice.add(text="10 Bolt", tokens=False)
    b = bob.add(text="11 Island", tokens=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(lib, secure_cookie=False))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def request(path, data=None, cookie=None):
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if cookie:
            headers["Cookie"] = cookie
        req = Request(base + path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
        with urlopen(req, timeout=30) as response:
            return response.read(), response.headers

    def login(name):
        return request("/api/login", {"username": name, "password": "long password " + name})[1]["Set-Cookie"].split(";")[0]

    try:
        ca, cb = login("alice"), login("bob")
        order = {"ids": [b.id], "shared": [{"owner": "alice", "id": a.id}],
                 "temporary": True, "sheets_per_pdf": 1}
        with pytest.raises(HTTPError) as error:
            request("/api/order", order, cb)
        assert error.value.code == 400
        request("/api/print-shares", {"recipient": "bob", "ids": [a.id], "grant": True}, ca)
        incoming = json.loads(request("/api/print-shares", cookie=cb)[0])
        assert incoming["incoming"][0]["id"] == a.id
        # Sharing a print grant does not grant normal project or image access.
        with pytest.raises(HTTPError):
            request("/api/projects/" + a.id, cookie=cb)
        result = json.loads(request("/api/order", order, cb)[0])
        assert [f["cards"] for f in result["files"]] == [9, 9, 3]
        for file in result["files"]:
            pdf, _ = request(file["url"], cookie=cb)
            assert pdf.startswith(b"%PDF")
            assert len(re.findall(rb"/Type\s*/Page\b", pdf)) == 2
            with pytest.raises(HTTPError):
                request(file["url"], cookie=ca)
        request("/api/print-files/delete", {"job": result["job"]}, ca)
        assert request(result["url"], cookie=cb)[0].startswith(b"%PDF")
        request("/api/print-files/delete", {"job": result["job"]}, cb)
        with pytest.raises(HTTPError):
            request(result["url"], cookie=cb)
        request("/api/print-shares", {"recipient": "bob", "ids": [a.id], "grant": False}, ca)
        with pytest.raises(HTTPError):
            request("/api/order", order, cb)
        assert alice.get(a.id).card_count() == 10 and bob.get(b.id).card_count() == 11
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
