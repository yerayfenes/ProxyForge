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
from .models import ArtOption, DeckCard, ResolvedCard
from .moxfield import import_deck_url
from .parser import parse_deck_text
from .projects import Project, ProjectStore, combine_projects
from .strategies.local import LocalStrategy
from .strategies.mtg import MTGStrategy, _parse_card_reference, _collector_key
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
        self.catalog_path = self.output / "art_catalog.json"
        try:
            self.catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.catalog = {}
        self.selection_path = self.output / "art_selection.json"
        try:
            self.selections = json.loads(self.selection_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.selections = {}
        self.backup_legacy_projects()
        self.migrate_images()
        self.migrate_selections()

    def backup_legacy_projects(self):
        if self.selection_path.is_file():
            return
        backup = self.output / "project-backups-v2"
        backup.mkdir(parents=True, exist_ok=True)
        for path in self.store.folder.glob("*.json"):
            target = backup / path.name
            if not target.is_file():
                shutil.copyfile(path, target)

    @staticmethod
    def art_key(name):
        clean, edition, number = _parse_card_reference(name)
        return "|".join((" ".join(clean.casefold().split()), edition or "",
                         _collector_key(number) if number else ""))

    @staticmethod
    def lookup_name(card, face="front"):
        return (card.back_search_name or card.back_name) if face == "back" else (card.search_name or card.name)

    @staticmethod
    def lookup_card(card):
        """Temporary lookup identity; never replace the original deck reference."""
        return card.model_copy(update={
            "name": card.search_name or card.name,
            "back_name": card.back_search_name or card.back_name,
            "search_name": None, "back_search_name": None,
        })

    @staticmethod
    def restore_reference(original, resolved):
        if not (original.search_name or original.back_search_name):
            return resolved
        return resolved.model_copy(update={
            "name": original.name,
            "search_name": original.search_name,
            "back_name": None if resolved.requires_back else original.back_name,
            "back_search_name": None if resolved.requires_back else original.back_search_name,
        })

    def resolve_entry(self, pid, card):
        result = self.exporter.resolve_images(pid, [self.lookup_card(card)])[0]
        if card.back_name and result.card.requires_back:
            raise ValueError("La ficha emparejada no puede sustituirse por una carta de dos caras oficiales.")
        return result.model_copy(update={"card": self.restore_reference(card, result.card)})

    def face_refs(self, item):
        if item.card.requires_back:
            return []
        refs = [("front_path", "art", item.card.name)]
        if item.card.back_name:
            refs.append(("back_path", "back_art", item.card.back_name))
        return refs

    def save_selections(self):
        tmp = self.selection_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.selections, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.selection_path)

    def apply_selections(self, p):
        if p.kind == 'custom_tokens':
            return False
        changed = False
        for i, item in enumerate(p.resolved):
            paths, arts = {}, {}
            for path_field, art_field, name in self.face_refs(item):
                choice = self.selections.get(self.art_key(name))
                if not choice:
                    continue
                path = Path(choice["path"])
                if not path.is_file():
                    continue
                if getattr(item, path_field) != path or getattr(item.card, art_field) != choice["art"]:
                    paths[path_field] = path
                    arts[art_field] = choice["art"]
                    if "search_name" in choice:
                        arts["search_name" if art_field == "art" else "back_search_name"] = choice["search_name"]
            if paths:
                p.resolved[i] = item.model_copy(update={
                    **paths, "card": item.card.model_copy(update=arts)
                })
                changed = True
        return changed

    def migrate_selections(self):
        projects = self.store.list()
        # Existing selections (especially manual choices) are never replaced
        # on restart. Initial conflicts choose the best locally measured DPI.
        initial = not self.selection_path.is_file()
        if initial:
            for p in projects:
                if p.kind == 'custom_tokens':
                    continue
                for item in p.resolved:
                    for path_field, art_field, name in self.face_refs(item):
                        path = getattr(item, path_field)
                        if not path or not path.is_file():
                            continue
                        key = self.art_key(name)
                        dpi = estimate_print_dpi(path) or 0
                        old = self.selections.get(key)
                        if not old or dpi > old.get("dpi", 0):
                            self.selections[key] = {"art": getattr(item.card, art_field),
                                                    "path": str(path), "dpi": dpi, "manual": False}
            self.save_selections()
        for p in projects:
            if self.apply_selections(p):
                self.store.save(p)

    def sync_selection(self, p, item, face, manual=True):
        if p.kind == 'custom_tokens' or item.card.requires_back:
            self.store.save(p)
            return
        name = item.card.name if face == "front" else item.card.back_name
        path = item.front_path if face == "front" else item.back_path
        art = item.card.art if face == "front" else item.card.back_art
        if not name or not path or not path.is_file():
            return
        self.selections[self.art_key(name)] = {
            "art": art, "path": str(path), "dpi": estimate_print_dpi(path) or 0, "manual": manual,
            "search_name": item.card.search_name if face == "front" else item.card.back_search_name
        }
        self.save_selections()
        self.apply_selections(p)
        self.store.save(p)
        for other in self.store.list():
            if other.id != p.id and self.apply_selections(other):
                self.store.save(other)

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
        return {"id": p.id, "name": p.name, "kind": p.kind, "cards": p.card_count(), "tokens": p.token_count()}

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
                "back_art": card.back_art, "search_name": card.search_name, "back_search_name": card.back_search_name,
                "clean_name": _parse_card_reference(self.lookup_name(card))[0],
                "back_clean_name": _parse_card_reference(self.lookup_name(card, "back"))[0] if card.back_name else None,
                "versions": len(self.catalog[self.lookup_name(card)]) if self.lookup_name(card) in self.catalog else None,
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
        self.apply_selections(p)
        self.store.save(p)
        return p

    def create_token_project(self, name):
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise ValueError("Introduce un nombre de proyecto válido.")
        p = Project(name=name.strip(), kind="custom_tokens", resolved=[],
                    token_start=0, common_back=self.default)
        self.store.save(p)
        return p

    def custom_face(self, encoded):
        """Cache uploaded card-face pixels by content, with no external lookup."""
        marker = "file:" + self.save_image(encoded)
        source = self.images / marker[5:]
        target = self.cache / (self.exporter.cache_key(None, "", marker) + ".png")
        if not target.is_file():
            # Normalize container format without reducing pixel dimensions.
            with Image.open(source) as image:
                image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(target, "PNG")
        return marker, target

    def add_custom_token(self, p, data):
        if p.kind != "custom_tokens":
            raise ValueError("Abre un proyecto de fichas personalizadas.")
        name = data.get("name", "")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise ValueError("Introduce el nombre de la ficha.")
        qty = int(data.get("quantity", 1))
        if not 1 <= qty <= 999:
            raise ValueError("Cantidad no válida.")
        mode = data.get("back_mode", "same")
        if mode not in ("same", "custom", "common"):
            raise ValueError("Modo de reverso no válido.")
        if not data.get("front"):
            raise ValueError("Sube la imagen del anverso.")
        if mode == "custom" and not data.get("back"):
            raise ValueError("Sube también la imagen del reverso.")
        art, front = self.custom_face(data["front"])
        back_art, back, back_name = None, None, None
        if mode == "same":
            back_art, back, back_name = art, front, name.strip()
        elif mode == "custom":
            back_art, back = self.custom_face(data["back"])
            back_name = str(data.get("back_name") or "Reverso personalizado").strip()[:200]
        p.resolved.append(ResolvedCard(
            card=DeckCard(name=name.strip(), quantity=qty, art=art,
                          back_name=back_name, back_art=back_art),
            front_path=front, back_path=back))
        self.store.save(p)
        return p

    def change_custom_token(self, p, i, data):
        item = self.index(p, i)
        card = item.card
        if "quantity" in data:
            qty = int(data["quantity"])
            if not 0 <= qty <= 999:
                raise ValueError("Cantidad no válida.")
            if qty == 0:
                p.excluded_tokens.add(i)
            else:
                p.excluded_tokens.discard(i)
                card = card.model_copy(update={"quantity": qty})
        updates = {}
        if "name" in data:
            name = data["name"]
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
                raise ValueError("Nombre no válido.")
            card = card.model_copy(update={"name": name.strip()})
        if "image" in data:
            face = data.get("face", "front")
            if face not in ("front", "back"):
                raise ValueError("Cara no válida.")
            marker, path = self.custom_face(data["image"])
            if face == "front":
                same = card.back_name and item.front_path == item.back_path
                card = card.model_copy(update={"art": marker})
                updates["front_path"] = path
                if same:
                    card = card.model_copy(update={"back_art": marker})
                    updates["back_path"] = path
            else:
                card = card.model_copy(update={"back_art": marker, "back_name": "Reverso personalizado"})
                updates["back_path"] = path
        if "back_mode" in data:
            mode = data["back_mode"]
            if mode == "same":
                card = card.model_copy(update={"back_art": card.art, "back_name": card.name})
                updates["back_path"] = updates.get("front_path", item.front_path)
            elif mode == "common":
                card = card.model_copy(update={"back_art": None, "back_name": None})
                updates["back_path"] = None
            else:
                raise ValueError("Para un reverso diferente, sube su imagen.")
        p.resolved[i] = item.model_copy(update={**updates, "card": card})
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
        if p.kind == "custom_tokens":
            return self.change_custom_token(p, i, data)
        item = self.index(p, i)
        card = item.card
        for field in ("search_name", "back_search_name"):
            if field not in data:
                continue
            value = data[field]
            if value is not None and (not isinstance(value, str) or len(value) > 250 or any(ord(c) < 32 for c in value)):
                raise ValueError("Nombre de búsqueda no válido.")
            value = value.strip() if value else None
            if field == "back_search_name" and not card.back_name:
                raise ValueError("El reverso oficial se busca junto con el anverso.")
            original = card.name if field == "search_name" else card.back_name
            card = card.model_copy(update={field: value if value and value != original else None})
        if "quantity" in data:
            qty = int(data["quantity"])
            if not 0 <= qty <= 999 or (qty == 0 and i < p.token_start):
                raise ValueError("Cantidad no válida.")
            if qty == 0:
                p.excluded_tokens.add(i)
            else:
                p.excluded_tokens.discard(i)
                card = card.model_copy(update={"quantity": qty})
        if "image" in data:
            face = data.get("face", "front")
            if face not in ("front", "back"):
                raise ValueError("Cara no válida.")
            # A missing image can be supplied independently of the other face.
            # Verify physical layout before allowing a common reverse.
            verify = getattr(self.strategy, "soriano_faces", None)
            if verify:
                checked = verify(self.lookup_card(card))
                if checked is None:
                    raise ValueError("No se pudo verificar el tipo de carta. Reintenta la búsqueda.")
                card = self.restore_reference(card, checked)
            if card.requires_back and not data.get("confirm_official"):
                raise ValueError("Confirma que la imagen corresponde a la cara oficial de esta edición.")
            if face == "back" and not (card.requires_back or card.back_name):
                raise ValueError("Esta carta usa el reverso común del proyecto.")
            marker = "file:" + self.save_image(data["image"])
            source = self.images / marker[5:]
            target = self.cache / (self.exporter.cache_key(card.tcg, card.name, marker) + ".png")
            if not target.is_file():
                shutil.copyfile(source, target)
            if face == "front":
                if not card.requires_back:
                    card = card.model_copy(update={"art": marker})
                item = item.model_copy(update={"card": card, "front_path": target})
            else:
                if not card.requires_back:
                    card = card.model_copy(update={"back_art": marker})
                item = item.model_copy(update={"card": card, "back_path": target})
        elif "art" in data:
            art = data["art"]
            if art is not None and not isinstance(art, str):
                raise ValueError("Arte no válido.")
            # Arbitrary local path markers must never be accepted from the web.
            if art and art.startswith("file:") and art[5:] not in self.backs():
                raise ValueError("Imagen local no válida.")
            face = data.get("face", "front")
            if face not in ("front", "back") or (face == "back" and not card.back_name):
                raise ValueError("Cara no válida.")
            if card.requires_back and (face != "front" or not art or not art.startswith("scryfall:")):
                raise ValueError("Selecciona una impresión oficial con sus dos caras.")
            candidate = card.model_copy(update={"back_art" if face == "back" else "art": art})
            updated = self.resolve_entry(p.id, candidate)
            if (face == "front" and updated.front_path is None) or (face == "back" and updated.back_path is None):
                raise ValueError("No se pudo descargar ese arte; se mantiene el anterior.")
            if (card.requires_back and not updated.card.requires_back) or (updated.card.requires_back and (not updated.front_path or not updated.back_path)):
                raise ValueError("No se pudieron descargar las dos caras oficiales.")
            path = updated.front_path if face == "front" else updated.back_path
            if "minimum_dpi" in data and (estimate_print_dpi(path) or 0) <= data["minimum_dpi"]:
                raise ValueError("La imagen descargada no mejora la resolución actual.")
            # Keep any already-downloaded opposite face when resolving this one fails.
            if face == "front" and updated.back_path is None and not updated.card.requires_back:
                updated = updated.model_copy(update={"back_path": item.back_path})
            if face == "back" and updated.front_path is None:
                updated = updated.model_copy(update={"front_path": item.front_path})
            item = updated
        else:
            item = item.model_copy(update={"card": card})
        p.resolved[i] = item
        self.store.save(p)
        if "art" in data or "image" in data:
            self.sync_selection(p, item, data.get("face", "front"), manual=not data.get("automatic", False))
        return p

    def retry(self, p):
        if p.kind == "custom_tokens":
            for i, item in enumerate(p.resolved):
                updates = {}
                for field, marker in (("front_path", item.card.art), ("back_path", item.card.back_art)):
                    path = getattr(item, field)
                    if (not path or not path.is_file()) and marker and marker.startswith("file:"):
                        source = self.images / marker[5:]
                        if source.is_file():
                            _, updates[field] = self.custom_face(base64.b64encode(source.read_bytes()).decode())
                if updates:
                    p.resolved[i] = item.model_copy(update=updates)
            self.store.save(p)
            return p
        recovered = []
        for i, item in enumerate(p.resolved):
            if (not item.front_path or not item.front_path.is_file()
                or ((item.card.requires_back or item.card.back_name)
                    and (not item.back_path or not item.back_path.is_file()))):
                card = item.card
                # If the alias was edited to recover a missing face, search it
                # without a stale printing marker from the original import.
                edits = {}
                if card.search_name and (not item.front_path or not item.front_path.is_file()) and not card.requires_back:
                    edits["art"] = None
                if card.back_search_name and (not item.back_path or not item.back_path.is_file()):
                    edits["back_art"] = None
                updated = self.resolve_entry(p.id, card.model_copy(update=edits))
                if updated.card.requires_back and (not card.requires_back or card.art != updated.card.art):
                    p.resolved[i] = updated
                    continue
                p.resolved[i] = updated.model_copy(update={
                    "front_path": item.front_path if item.front_path and item.front_path.is_file() else updated.front_path,
                    "back_path": item.back_path if item.back_path and item.back_path.is_file() else updated.back_path,
                })
                if card.search_name and (not item.front_path or not item.front_path.is_file()) and updated.front_path:
                    recovered.append((i, "front"))
                if card.back_search_name and (not item.back_path or not item.back_path.is_file()) and updated.back_path:
                    recovered.append((i, "back"))
        self.store.save(p)
        for i, face in recovered:
            self.sync_selection(p, p.resolved[i], face)
        return p

    def add_token(self, p, name, back, quantity):
        if p.kind == "custom_tokens":
            raise ValueError("Sube las imágenes de la ficha personalizada.")
        if not name.strip() or not 1 <= int(quantity) <= 999:
            raise ValueError("Ficha o cantidad no válida.")
        card = DeckCard(name=name.strip(), back_name=back.strip() or name.strip(), quantity=int(quantity))
        p.resolved.extend(self.exporter.resolve_images(p.id, [card]))
        self.store.save(p)
        return p

    @staticmethod
    def option_dpi(option):
        match = re.search(r"(\d+)\s*DPI", option.label, re.I)
        return int(match.group(1)) if match else 0

    def lookup_arts(self, name, fresh=False):
        if fresh or name not in self.catalog:
            if fresh:
                reset = getattr(self.strategy, "reset_art_search", None)
                if reset:
                    reset()
            options = self.strategy.list_art_options(name)
            options = sorted(options, key=self.option_dpi, reverse=True)
            self.catalog[name] = [a.model_dump(mode="json") for a in options]
            tmp = self.catalog_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.catalog, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.catalog_path)
        return [ArtOption.model_validate(a) for a in self.catalog[name]]

    def scan_card(self, p, i, fresh=False, best=False):
        if p.kind == "custom_tokens":
            return p
        item = self.index(p, i)
        card = item.card
        options = self.lookup_arts(self.lookup_name(card), fresh)
        # Discover both faces of paired ordinary tokens, too.
        if card.back_name and not card.requires_back:
            self.lookup_arts(self.lookup_name(card, "back"), fresh)
        choice = self.selections.get(self.art_key(card.name), {})
        if best and i < p.token_start and not card.requires_back and not choice.get("manual") and not (card.art or "").startswith("file:"):
            current_dpi = estimate_print_dpi(item.front_path) if item.front_path and item.front_path.is_file() else 0
            for option in options:
                if item.front_path and item.front_path.is_file() and self.option_dpi(option) <= (current_dpi or 0):
                    break
                try:
                    candidate = self.change_card(p, i, {"art": option.value, "minimum_dpi": current_dpi or 0, "automatic": True})
                    new = candidate.resolved[i]
                    if not new.front_path:
                        continue
                    break
                except ValueError:
                    continue
        return p

    def art_options(self, p, i, query="", offset=0, face="front", fresh=False):
        if p.kind == "custom_tokens":
            return {"total": 0, "options": []}
        card = self.index(p, i).card
        if face not in ("front", "back"):
            raise ValueError("Cara no válida.")
        if card.requires_back and face == "back":
            return {"total": 0, "options": []}
        name = self.lookup_name(card, face)
        if not name:
            raise ValueError("Esta carta usa el reverso común.")
        words = query.casefold().split()
        options = [a for a in self.lookup_arts(name, fresh)
                   if all(w in (a.label + " " + a.keywords).casefold() for w in words)]
        if card.requires_back:
            options = [a.model_copy(update={"value": "scryfall:" + a.value}) for a in options
                       if not a.value.startswith(("mpc:", "file:", "scryfall:"))]
        offset = max(0, int(offset))
        return {"total": len(options), "options": [
            dict(a.model_dump(mode="json"), dpi=self.option_dpi(a)) for a in options[offset:offset+48]]}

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
