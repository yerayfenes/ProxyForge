import base64
import json
import zipfile

import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.models import DeckCard, ResolvedCard
from src.multiuser import UserLibrary
from src.portable import export_collection, import_collection
from src.projects import Project


def library(root):
    lib = UserLibrary(root, FakeStrategy)
    lib.accounts.set_password("alice", "long password alice")
    return lib.get("alice")


def test_portable_collection_round_trip(tmp_path):
    source = library(tmp_path / "source")
    destination = library(tmp_path / "destination")
    p = source.add(text="2 Bolt", tokens=False)
    card = p.resolved[0].card.model_copy(update={"art": "mpc:pin"})
    p.resolved[0] = source._share_item(p.resolved[0].model_copy(update={"card":card}), False)
    source.store.save(p)
    custom = source.create_token_project("Custom")
    custom = source.add_custom_token(custom, {"name":"Rabbit","quantity":3,
        "front":base64.b64encode(CARD_BACK_PNG.read_bytes()).decode(), "back_mode":"same"})
    source.set_preferences({"auto_download_pdf": False})
    source.set_style_preference({"source":"Example","frame":"full-art"})
    package = tmp_path / "collection.zip"
    export_collection(source, package)
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        by_id = {p["id"]:p for p in manifest["projects"]}
        assert by_id[p.id]["resolved"][0]["front_path"] is None
        assert by_id[custom.id]["resolved"][0]["front_path"] is not None
        assert all(not name.endswith(".pdf") for name in archive.namelist())
    report = import_collection(destination, package)
    assert len(report["imported"]) == 2 and report["missing"] == 0, report
    copied = destination.get(p.id)
    assert copied.resolved[0].card.art == "mpc:pin"
    assert copied.card_count() == 2
    assert copied.resolved[0].front_path.read_bytes() == p.resolved[0].front_path.read_bytes()
    copied_custom = destination.get(custom.id)
    assert copied_custom.token_count() == 3
    assert copied_custom.resolved[0].front_path.read_bytes() == custom.resolved[0].front_path.read_bytes()
    assert copied_custom.resolved[0].front_path == copied_custom.resolved[0].back_path
    assert copied.common_back.read_bytes() == p.common_back.read_bytes()
    assert destination.art_style["source"] == "Example"
    assert not destination.preferences["auto_download_pdf"]
    assert destination.private_tokens.list()
    assert not destination.public_tokens.list()
    again = import_collection(destination, package)
    assert not again["imported"] and len(again["skipped"]) == 2


def test_portable_reuses_exact_bank_variant_and_full_option(tmp_path):
    source = library(tmp_path / "source")
    destination = library(tmp_path / "destination")
    p = Project(name="Pinned", token_start=1, common_back=source.default,
        resolved=[ResolvedCard(card=DeckCard(name="Bolt",quantity=1,art="mpc:exact"),
            front_path=CARD_PNG)])
    p.resolved[0] = source._share_item(p.resolved[0], False)
    source.store.save(p)
    destination.shared.add("Bolt", False, "mpc:other", CARD_BACK_PNG)
    destination.shared.add("Bolt", False, "mpc:exact", CARD_PNG)
    package = tmp_path / "slim.zip"
    export_collection(source, package)
    report = import_collection(destination, package)
    assert report["missing"] == 0
    assert not destination.strategy.calls
    assert destination.get(p.id).resolved[0].card.art == "mpc:exact"
    full = tmp_path / "full.zip"
    export_collection(source, full, full=True)
    with zipfile.ZipFile(full) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["projects"][0]["resolved"][0]["front_path"]


def test_rejects_bad_zip_and_path_traversal(tmp_path):
    destination = library(tmp_path / "destination")
    package = tmp_path / "bad.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("../escaped.txt", "no")
    with pytest.raises(ValueError):
        import_collection(destination, package)
    assert not destination.store.list()
    assert not (tmp_path / "escaped.txt").exists()


def test_bulk_paths_on_nas(tmp_path, monkeypatch):
    bulk = tmp_path / "nas"
    monkeypatch.setenv("PROXYFORGE_BULK_DIR", str(bulk))
    app = library(tmp_path / "local")
    project = app.add(text="1 Bolt", tokens=False)
    pdf = app.order([project.id])
    assert pdf.is_relative_to(bulk / "users" / "alice" / "mtg")
    assert app.order_path(pdf.parent.name) == pdf
    assert app.downloads.is_relative_to(bulk)
    assert app.previews.directory == bulk / "previews"
    assert app.transfer_dir.is_relative_to(bulk)
    assert app.store.folder.is_relative_to(tmp_path / "local")
    assert not list((tmp_path / "local").rglob("*.pdf"))


def test_portable_downloads_pinned_faces_in_parallel_without_substitution(tmp_path, monkeypatch):
    source = library(tmp_path / "source")
    destination = library(tmp_path / "destination")
    destination.workers = 4
    project = Project(name="Batch", token_start=3, common_back=source.default,
        resolved=[ResolvedCard(card=DeckCard(name=name, quantity=quantity, art=art),
                               front_path=CARD_PNG)
                  for name, quantity, art in (("Bolt", 2, "mpc:bolt"),
                      ("Island", 3, "mpc:island"), ("Forest", 1, "mpc:missing"))])
    project.resolved = [source._share_item(item, False) for item in project.resolved]
    source.store.save(project)
    package = tmp_path / "batch.zip"
    export_collection(source, package)
    batches = []
    original = destination.exporter.resolve_images
    def capture(pid, cards, **kwargs):
        batches.append((len(cards), kwargs.get("workers")))
        return original(pid, cards, **kwargs)
    monkeypatch.setattr(destination.exporter, "resolve_images", capture)
    monkeypatch.setattr(destination.strategy, "has_exact_art", lambda art: art != "mpc:missing", raising=False)
    report = import_collection(destination, package)
    copied = destination.get(project.id)
    assert batches == [(2, 4)]
    assert [item.card.art for item in copied.resolved] == ["mpc:bolt", "mpc:island", "mpc:missing"]
    assert [item.card.quantity for item in copied.resolved] == [2, 3, 1]
    assert all(item.front_path and item.front_path.is_file() for item in copied.resolved[:2])
    assert copied.resolved[2].front_path is None
    assert report["missing"] == 1
