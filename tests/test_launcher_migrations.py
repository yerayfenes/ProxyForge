"""Launcher account provisioning and one-owner migration safety."""
import sys

import pytest

from mocks import FakeStrategy
from src import accounts
from src.multiuser import UserLibrary
from src.soriano import Soriano


def test_ensure_does_not_reset_password_or_prompt(tmp_path, monkeypatch, capsys):
    db = accounts.Accounts(tmp_path / "output" / "accounts.sqlite3")
    db.set_password("alice", "existing long password")
    session = db.login("alice", "existing long password", "test")
    monkeypatch.setattr(sys, "argv", ["accounts", "--root", str(tmp_path), "ensure", "ALICE"])
    monkeypatch.setattr(accounts.getpass, "getpass", lambda *args: pytest.fail("Existing password must not be reset"))
    accounts.main()
    assert "already exists" in capsys.readouterr().out
    assert db.user(session) == "alice"
    assert db.names() == ["alice"]


def test_ensure_new_account_and_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["accounts", "--root", str(tmp_path), "ensure", "bob"])
    monkeypatch.setattr(accounts.getpass, "getpass", lambda *args: "new long password")
    accounts.main()
    db = accounts.Accounts(tmp_path / "output" / "accounts.sqlite3")
    assert db.login("bob", "new long password", "test")
    monkeypatch.setattr(sys, "argv", ["accounts", "--root", str(tmp_path), "list"])
    capsys.readouterr()
    accounts.main()
    assert capsys.readouterr().out.strip() == "bob"


def test_guarded_migration_runs_once_for_explicit_owner(tmp_path):
    old = Soriano(tmp_path, FakeStrategy())
    p = old.add(text="1 Bolt", tokens=False)
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice", "bob"):
        lib.accounts.set_password(name, "long password " + name)
    assert "migrated to alice" in lib.migrate_if_needed("alice")
    first = lib.get("alice").get(p.id).resolved[0].front_path
    assert first.is_file()
    assert "already completed" in lib.migrate_if_needed("alice")
    assert "already completed" in lib.migrate_if_needed("bob")
    assert lib.get("bob").store.list() == []
    assert old.get(p.id).resolved[0].front_path.is_file()
    assert len(lib.get("alice").store.list()) == 1


def test_fresh_install_no_migration(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    assert "No legacy" in lib.migrate_if_needed("alice")
    assert lib.accounts.names() == []


def test_partial_migration_never_copies_to_another_user(tmp_path):
    old = Soriano(tmp_path, FakeStrategy())
    p = old.add(text="1 Bolt", tokens=False)
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice", "bob"):
        lib.accounts.set_password(name, "long password " + name)
    lib.get("alice").store.save(p)
    with pytest.raises(ValueError, match="incomplete or unmarked"):
        lib.migrate_if_needed("bob")
    assert lib.get("bob").store.list() == []
