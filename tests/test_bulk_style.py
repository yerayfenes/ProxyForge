"""Explicit bulk style replacement, without weakening automatic cache locks."""
from PIL import Image
from mocks import FakeStrategy
from src.models import ArtOption
from src.soriano import Soriano


def option(value, source="Silvan", keywords="Full Art", dpi=900):
    return ArtOption(value=value, label=f"MPC · {dpi} DPI · {source}",
                     source=source, keywords=keywords,
                     image_url="https://example.com/image.png")


class Gallery(FakeStrategy):
    def __init__(self):
        super().__init__()
        self.downloads = []
    def list_art_options(self, name):
        if name.startswith("Island"):
            return [option("mpc:other", "Other")]
        if name.startswith("Plains"):
            return [option("mpc:failed")]
        if name.startswith("Swamp"):
            return [option("mpc:failed", dpi=1200), option("mpc:second", dpi=800)]
        return [option("mpc:silvan"), option("mpc:foreign", keywords="Full Art Japanese", dpi=1800)]
    def fetch_card_image(self, name, path, art=None):
        self.downloads.append((name, art))
        if art == "mpc:failed":
            return False
        if art and art.startswith("mpc:"):
            Image.new("RGB", (630,880), "orange").save(path)
            return True
        return super().fetch_card_image(name,path,art)


def test_replace_preferred_style_shared_bank_and_safe_failure(tmp_path):
    strategy = Gallery()
    app = Soriano(tmp_path, strategy)
    app.set_style_preference({"source": "Silvan", "frame": "full-art"})
    p = app.add(text="2 Bolt (m21) 1\n1 Island\n1 Plains\n1 Swamp", tokens=False)
    q = app.add(text="3 Bolt (m10) 2", tokens=False)
    original = [item.front_path.read_bytes() for item in p.resolved]
    strategy.downloads.clear()
    app.scan_batch(p,[0,1,2,3],best=True)
    assert strategy.downloads == []
    r = app.replace_style_batch(p,[0,1,2,3,0])
    assert (r["replaced"],r["no_match"],r["failed"]) == (2,1,1)
    p = app.get(p.id)
    q = app.get(q.id)
    assert p.resolved[0].card.art == q.resolved[0].card.art == "mpc:silvan"
    assert p.resolved[0].front_path == q.resolved[0].front_path
    assert p.resolved[0].front_path.read_bytes() != original[0]
    assert p.resolved[1].front_path.read_bytes() == original[1]
    assert p.resolved[2].front_path.read_bytes() == original[2]
    assert p.resolved[3].card.art == "mpc:second"
    assert p.card_count() == 5 and q.card_count() == 3
    assert len([n for n,a in strategy.downloads if a == "mpc:silvan"]) == 1
    strategy.downloads.clear()
    r = app.replace_style_batch(q,[0])
    assert r["unchanged"] == 1 and strategy.downloads == []
    r = app.replace_style_batch(p,[1],allow_similar=True)
    assert r["replaced"] == 1
    assert app.get(p.id).resolved[1].card.art == "mpc:other"


def test_bulk_style_skips_tokens_uploads_and_official_pairs(tmp_path):
    app = Soriano(tmp_path,Gallery())
    p = app.add(text="1 Bolt\n1 Plains",tokens=False)
    p = app.add_token(p,"Rabbit (tblb) 1","Food",2)
    p.resolved[0].card.art = "file:custom.png"
    p.resolved[1].card.requires_back = True
    p.resolved[1].back_path = p.common_back
    app.store.save(p)
    app.strategy.downloads.clear()
    r = app.replace_style_batch(p,[0,1,2])
    assert r["skipped"] == 3
    assert app.strategy.downloads == []
