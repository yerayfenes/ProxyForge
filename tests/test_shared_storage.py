"""Shared bytes, private references, and safe offline storage inventory."""
import base64
import os
import shutil

from PIL import Image
import pytest

from mocks import CARD_PNG, CARD_BACK_PNG, FakeStrategy
from src.multiuser import UserLibrary
from src.shared_bank import SharedBank
from src.storage import inventory


def test_identical_bytes_across_card_names_and_faces_are_one_blob(tmp_path):
    bank = SharedBank(tmp_path / "shared")
    a = bank.add("First", False, "mpc:a", CARD_PNG)
    b = bank.add("Second", False, "mpc:b", CARD_PNG)
    pair = bank.add("Front // Back", False, "scryfall:tst:1", CARD_PNG, CARD_PNG)
    assert a["id"] != b["id"]
    assert a["path"] == b["path"] == pair["path"] == pair["back_path"]
    assert len(list(bank.assets.iterdir())) == 1
    jpeg = tmp_path / "image.jpg"
    Image.new("RGB",(63,88),"purple").save(jpeg,"JPEG",quality=95)
    c = bank.add("Third", False, "mpc:c", jpeg)
    assert c["path"].endswith(".jpg")
    assert bank.upload(jpeg.read_bytes(), ".jpg").read_bytes() == jpeg.read_bytes()
    assert len(list(bank.assets.iterdir())) == 2


def test_reuses_old_named_asset(tmp_path):
    import hashlib
    bank = SharedBank(tmp_path/"shared")
    old = bank.assets / ("Bolt ["+hashlib.sha256(CARD_PNG.read_bytes()).hexdigest()+"].png")
    shutil.copyfile(CARD_PNG, old)
    assert bank.asset(CARD_PNG) == old
    assert len(list(bank.assets.iterdir()))==1


def test_private_uploads_and_previews_share_physical_storage(tmp_path):
    lib = UserLibrary(tmp_path, FakeStrategy)
    for name in ("alice","bob"):
        lib.accounts.set_password(name,"long password "+name)
    alice,bob=lib.get("alice"),lib.get("bob")
    assert alice.previews is bob.previews
    assert alice.default == bob.default
    assert not list(alice.images.iterdir()) and not list(bob.images.iterdir())
    raw=base64.b64encode(CARD_PNG.read_bytes()).decode()
    p=alice.create_token_project("Private")
    p=alice.add_custom_token(p,{"name":"Private token","front":raw})
    path=p.resolved[0].front_path
    assert path.parent==lib.bank.assets
    alias=p.resolved[0].card.art[5:]
    assert alias in alice.backs() and alias not in bob.backs()
    assert bob.local_strategy()._resolve_local_file(alias) is None
    assert bob.local_strategy()._resolve_local_file(path.name) is None
    assert not lib.bank.records
    q=bob.create_token_project("Other")
    q=bob.add_custom_token(q,{"name":"Other token","front":raw})
    assert q.resolved[0].front_path==path
    assert len(list(lib.bank.assets.iterdir()))==1
    p=alice.change(p,{"image":raw})
    assert p.common_back==path
    assert alice.detail(p)["common_back"] in alice.backs()
    assert alice.previews.jpeg(path,True)==bob.previews.jpeg(path,True)
    assert len(list(lib.bank.previews.directory.glob("*.json")))==1
    assert not list(alice.cache.glob("*.png"))
    assert not list(alice.images.iterdir())
    # New ordinary card using the same bytes does not create another blob.
    card=alice.add(text="1 Bolt",tokens=False)
    assert card.resolved[0].front_path==path
    assert len(list(lib.bank.assets.iterdir()))==1
    # Persisted ownership aliases resolve after restart.
    reopened=UserLibrary(tmp_path,FakeStrategy)
    assert reopened.get("alice").image_path(alias)==path


def test_storage_audit_and_compaction_preserve_paths_and_legacy(tmp_path):
    root=tmp_path
    paths=[root/"output"/"shared-art"/"images"/"a.png",
           root/"output"/"users"/"alice"/"output"/"images"/"b.png",
           root/"output"/"users"/"bob"/"input"/"images"/"c.png",
           root/"output"/"images"/"legacy.png"]
    for path in paths:
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(CARD_PNG,path)
    size=paths[0].stat().st_size
    result=inventory(root)
    assert result["exact_duplicate_bytes_before"]==3*size
    assert result["eligible_duplicate_bytes"]==2*size
    assert result["linked_paths"]==0
    try:
        os.link(paths[0],root/"link-test")
    except OSError:
        pytest.skip("Filesystem does not support hard links")
    (root/"link-test").unlink()
    result=inventory(root,compact=True)
    assert result["linked_paths"]==2
    assert result["exact_duplicate_bytes_remaining"]==size
    assert os.path.samefile(paths[0],paths[1]) and os.path.samefile(paths[0],paths[2])
    assert not os.path.samefile(paths[0],paths[3])
    assert all(p.read_bytes()==CARD_PNG.read_bytes() for p in paths)
    assert inventory(root,compact=True)["linked_paths"]==0
