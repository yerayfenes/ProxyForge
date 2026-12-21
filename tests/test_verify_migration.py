"""Migration validation does not create or alter copied data."""
import json
from pathlib import Path

from src.accounts import Accounts
from src.verify_migration import audit


def test_audit_copied_library(tmp_path):
    output = tmp_path / "output"
    Accounts(output / "accounts.sqlite3").set_password("alice", "long password alice")
    bank = output / "shared-art"
    images = bank / "images"
    images.mkdir(parents=True)
    asset = images / "card.png"
    asset.write_bytes(b"fixture")
    (bank / "variants.json").write_text(json.dumps({"a": {"path": str(asset)}}))
    user = output / "users" / "alice" / "output"
    projects = user / "projects"
    projects.mkdir(parents=True)
    (user / "uploads.json").write_text(json.dumps({"back.png": str(asset)}))
    project = projects / "deck.json"
    project.write_text(json.dumps({"common_back": str(asset), "resolved": [
        {"card": {}, "front_path": str(asset)}, {"card": {}, "front_path": None}]}))
    original = project.read_bytes()
    result = audit(tmp_path)
    assert result["accounts"] == ["alice"]
    assert result["projects"] == result["variants"] == result["unresolved_faces"] == 1
    assert result["errors"] == result["missing_references"] == []
    asset.unlink()
    assert len(audit(tmp_path)["missing_references"]) == 4
    assert project.read_bytes() == original


def test_audit_missing_database_does_not_create_it(tmp_path):
    result = audit(tmp_path)
    assert result["errors"]
    assert not (tmp_path / "output" / "accounts.sqlite3").exists()
