"""Application services for the local Magic/Soriano web app."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from .exporter import Exporter, estimate_print_dpi
from .models import DeckCard
from .moxfield import import_deck_url
from .parser import parse_deck_text
from .projects import Project, ProjectStore, combine_projects
from .strategies.local import LocalStrategy
from .strategies.mtg import MTGStrategy
from .tokens import discover_tokens


class Soriano:
    def __init__(self, root: Path = Path("."), strategy=None):
        self.root = root
        self.images = root / "input" / "images"
        self.output = root / "output"
        self.store = ProjectStore(self.output / "projects")
        self.images.mkdir(parents=True, exist_ok=True)
        self.strategy = strategy if strategy is not None else MTGStrategy()
        self.cache = self.output / "images"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.exporter = Exporter(
            self.strategy, str(self.output / "mtg"), soriano=True, shared_images_dir=self.cache,
            strategy_factory=lambda name: LocalStrategy(str(self.images))
            if name == "local" else self.strategy,
        )
        self.default = self.images / "soriano-playtest-back.png"
        if not self.default.is_file():
            image = Image.new("RGB", (1488, 2079), "#18252c")
            draw = ImageDraw.Draw(image)
            draw.rectangle((65, 65, 1422, 2013), outline="#c8a86c", width=14)
            try:
                font = ImageFont.truetype("DejaVuSans-Bold.ttf", 120)
            except OSError:
                font = ImageFont.load_default(size=120)
            draw.text((744, 960), "PLAYTEST", font=font, anchor="mm", fill="#e5d5b5")
            draw.text((744, 1120), "PROXY", font=font, anchor="mm", fill="#e5d5b5")
            image.save(self.default)
        self.migrate_images()

    def migrate_images(self):
        """Copy old project images to the shared cache without network calls.
        Leave legacy files intact as a backup; conflicts retain both versions.
        """
        for project in self.store.list():
            changed = False
            for i, item in enumerate(project.resolved):
                updates = {}
                card = item.card
                for face, old in (("front_path", item.front_path), ("back_path", item.back_path)):
                    if not old or not old.is_file() or old.parent.resolve() == self.cache.resolve():
                        continue
                    if face == "front_path":
                        key = self.exporter.cache_key(card.tcg, card.name, card.art)
                    elif card.back_name:
                        key = self.exporter.cache_key(card.tcg, card.back_name, card.back_art)
                    else:
                        key = self.exporter.cache_key(card.tcg, card.name, card.art, automatic_back=True)
                    target = self.cache / (key + ".png")
                    if target.is_file() and target.read_bytes() != old.read_bytes():
                        digest = hashlib.sha256(old.read_bytes()).hexdigest()[:16]
                        target = self.cache / (key + "-" + digest + ".png")
                    if not target.is_file():
                        shutil.copyfile(old, target)
                    updates[face] = target
                if updates:
                    project.resolved[i] = item.model_copy(update=updates)
                    changed = True
            if changed:
                self.store.save(project)

    def get(self, pid):
        if not re.fullmatch(r"[a-f0-9]{32}", pid):
            raise ValueError("Proyecto no válido.")
        path = self.store.folder / (pid + ".json")
        if not path.is_file():
            raise ValueError("Proyecto no encontrado.")
        return Project.model_validate_json(path.read_text(encoding="utf-8"))

    def summary(self, p):
        return {"id": p.id, "name": p.name, "cards": p.card_count(), "tokens": p.token_count()}

    def detail(self, p):
        entries = []
        for i, item in enumerate(p.resolved):
            card = item.card
            front = item.front_path and item.front_path.is_file()
            back = item.back_path and item.back_path.is_file()
            entries.append({
                "index": i, "name": card.name, "quantity": card.quantity,
                "token": i >= p.token_start, "excluded": i in p.excluded_tokens,
                "requires_back": card.requires_back, "back_name": card.back_name,
                "art": card.art, "front": bool(front), "back": bool(back),
                "dpi": estimate_print_dpi(item.front_path) if front else None,
            })
        return dict(self.summary(p), source=p.source_url, warnings=p.token_warnings,
                    common_back=p.common_back.name, entries=entries)

    def add(self, url="", text="", name="mazo", tokens=True):
        if url.strip():
            name, text = import_deck_url(url)
        cards = parse_deck_text(text)
        if not cards or any(c.tcg not in (None, "mtg") or c.sheet for c in cards):
            raise ValueError("Introduce una lista de Magic válida.")
        for card in cards:
            for art in (card.art, card.back_art):
                if art and art.startswith("file:") and art[5:] not in self.backs():
                    raise ValueError("Imagen local no válida.")
        cards = [c.model_copy(update={"foil": False, "back_foil": False}) for c in cards]
        count = len(cards)
        warnings = []
        if tokens:
            extra, warnings = discover_tokens(cards)
            cards.extend(extra)
        pid = uuid4().hex
        resolved = self.exporter.resolve_images(pid, cards)
        p = Project(id=pid, name=name.strip() or "mazo", source_url=url, deck_text=text,
                    resolved=resolved, token_start=count, token_warnings=warnings,
                    common_back=self.default)
        self.store.save(p)
        return p

    def backs(self):
        return sorted(p.name for p in self.images.iterdir()
                      if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))

    def save_image(self, encoded):
        try:
            raw = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
                ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(image.format)
                if ext is None:
                    buffer = io.BytesIO()
                    image.convert("RGBA" if "A" in image.getbands() else "RGB").save(buffer, "PNG")
                    raw, ext = buffer.getvalue(), ".png"
        except (ValueError, OSError) as exc:
            raise ValueError("Imagen no válida.") from exc
        name = "custom-" + hashlib.sha256(raw).hexdigest()[:20] + ext
        path = self.images / name
        if not path.is_file():
            path.write_bytes(raw)
        return name

    def change(self, p, data):
        if "name" in data:
            p.name = str(data["name"]).strip()[:200] or p.name
        if "common_back" in data:
            name = data["common_back"]
            if name not in self.backs():
                raise ValueError("Reverso no encontrado.")
            p.common_back = self.images / name
        if "image" in data:
            p.common_back = self.images / self.save_image(data["image"])
        self.store.save(p)
        return p

    def index(self, p, i):
        if i < 0 or i >= len(p.resolved):
            raise ValueError("Carta no encontrada.")
        return p.resolved[i]

    def change_card(self, p, i, data):
        item = self.index(p, i)
        card = item.card
        if "quantity" in data:
            qty = int(data["quantity"])
            if not 0 <= qty <= 999 or (qty == 0 and i < p.token_start):
                raise ValueError("Cantidad no válida.")
            if qty == 0:
                p.excluded_tokens.add(i)
            else:
                p.excluded_tokens.discard(i)
                card = card.model_copy(update={"quantity": qty})
        if "art" in data or "image" in data:
            if card.requires_back:
                raise ValueError("Las dos caras oficiales deben conservar su impresión.")
            art = ("file:" + self.save_image(data["image"])) if "image" in data else data["art"]
            if art is not None and not isinstance(art, str):
                raise ValueError("Arte no válido.")
            # Arbitrary local path markers must never be accepted from the web.
            if art and art.startswith("file:") and art[5:] not in self.backs():
                raise ValueError("Imagen local no válida.")
            candidate = card.model_copy(update={"art": art})
            updated = self.exporter.resolve_images(p.id, [candidate])[0]
            if updated.front_path is None or ((updated.card.requires_back or updated.card.back_name)
                                             and updated.back_path is None):
                raise ValueError("No se pudo descargar ese arte; se mantiene el anterior.")
            item = updated
        else:
            item = item.model_copy(update={"card": card})
        p.resolved[i] = item
        self.store.save(p)
        return p

    def retry(self, p):
        for i, item in enumerate(p.resolved):
            if (not item.front_path or not item.front_path.is_file()
                or ((item.card.requires_back or item.card.back_name)
                    and (not item.back_path or not item.back_path.is_file()))):
                p.resolved[i] = self.exporter.resolve_images(p.id, [item.card])[0]
        self.store.save(p)
        return p

    def add_token(self, p, name, back, quantity):
        if not name.strip() or not 1 <= int(quantity) <= 999:
            raise ValueError("Ficha o cantidad no válida.")
        card = DeckCard(name=name.strip(), back_name=back.strip() or name.strip(), quantity=int(quantity))
        p.resolved.extend(self.exporter.resolve_images(p.id, [card]))
        self.store.save(p)
        return p

    def art_options(self, p, i, query="", offset=0):
        card = self.index(p, i).card
        if card.requires_back:
            raise ValueError("Esta carta conserva las dos caras oficiales.")
        words = query.casefold().split()
        options = [a for a in self.strategy.list_art_options(card.name)
                   if all(w in (a.label + " " + a.keywords).casefold() for w in words)]
        offset = max(0, int(offset))
        return {"total": len(options), "options": [
            a.model_dump(mode="json") for a in options[offset:offset+48]]}

    def order(self, ids):
        projects = [self.get(pid) for pid in dict.fromkeys(ids)]
        entries = combine_projects(projects)
        signature = hashlib.sha256(json.dumps([p.model_dump(mode="json") for p in projects],
                                              sort_keys=True).encode()).hexdigest()[:20]
        job = "pedido_" + signature
        return self.exporter.render_pdfs(job, entries)[0]

    def order_path(self, job):
        if not re.fullmatch(r"pedido_[a-f0-9]{20}", job):
            raise ValueError("Pedido no válido.")
        path = self.output / "mtg" / job / ("soriano_" + job + ".pdf")
        if not path.is_file():
            raise ValueError("PDF no encontrado.")
        return path
