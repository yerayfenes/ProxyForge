"""Application services for the local Magic/Soriano web app."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
import re
import shutil
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from .exporter import Exporter, estimate_print_dpi, _source_bleed_mm
from .padding import analyze_padding
from .previews import PreviewCache
from .models import ArtOption, DeckCard, ResolvedCard
from .art_style import DEFAULT_STYLE, style_from_option, style_rank, validate_style, option_language, readable_option
from .image_bank import card_name, name_key, filename, write_png
from .moxfield import import_deck_url
from .parser import parse_deck_text
from .deck_import import parse_import_text, canonical_deck_text
from .projects import Project, ProjectStore, combine_projects
from .strategies.local import LocalStrategy
from .strategies.mtg import MTGStrategy, _parse_card_reference, _collector_key
from .tokens import discover_tokens, custom_token_name, parse_token_list, pair_token_entries


DEFAULT_PREFERENCES = {
    "sync_art_across_projects": True,
    "auto_download_pdf": True,
}


class Soriano:
    # The legacy local name bank has mutable filenames. Independent artwork
    # is supported by the immutable multi-user bank, not by the legacy bank.
    independent_art = False

    def __init__(self, root: Path = Path("."), strategy=None, bulk_dir=None):
        self.root = root
        # Bounded parallel I/O; no CPU-count-sized flood of remote API calls.
        try:
            self.workers = max(1, min(32, int(os.environ.get("PROXYFORGE_WORKERS", "12"))))
        except ValueError:
            self.workers = 12
        self.images = root / "input" / "images"
        self.output = root / "output"
        self.store = ProjectStore(self.output / "projects")
        self.images.mkdir(parents=True, exist_ok=True)
        self.strategy = strategy if strategy is not None else MTGStrategy(min_request_interval=0.2)
        self.cache = self.output / "images"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.bulk_dir = Path(bulk_dir) if bulk_dir is not None else self.output
        self.order_dir = self.bulk_dir / "mtg"
        self.transfer_dir = self.bulk_dir / "transfers"
        self.transfer_dir.mkdir(parents=True, exist_ok=True)
        self.downloads = (self.bulk_dir / "downloads" if bulk_dir is not None else self.cache / ".downloads")
        self.downloads.mkdir(parents=True, exist_ok=True)
        self.previews = self.preview_cache()
        self.exporter = Exporter(
            self.strategy, str(self.order_dir), soriano=True, shared_images_dir=self.downloads,
            strategy_factory=lambda name: self.local_strategy()
            if name == "local" else self.strategy,
        )
        self.default = self.default_image_path()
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
        self.language_path = self.output / "art_languages.json"
        try:
            self.languages = json.loads(self.language_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.languages = {}
        self.legacy_selection_path = self.output / "art_selection.json"
        self.selection_path = self.output / "art_bank.json"
        try:
            self.selections = json.loads(self.selection_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.selections = {}
        self.style_path = self.output / "art_style.json"
        self.art_style = dict(DEFAULT_STYLE)
        try:
            saved = json.loads(self.style_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("frame") in ("any", "full-art", "standard") and isinstance(saved.get("source"), str):
                self.art_style = validate_style(saved)
        except (OSError, ValueError):
            pass
        self.preferences_path = self.output / "preferences.json"
        self.preferences = dict(DEFAULT_PREFERENCES)
        try:
            saved = json.loads(self.preferences_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.preferences.update({k: v for k, v in saved.items()
                                         if k in DEFAULT_PREFERENCES and type(v) is bool})
        except (OSError, ValueError):
            pass
        if not self.independent_art:
            self.preferences["sync_art_across_projects"] = True
        logging.info("Checking shared artwork bank and saved projects…")
        self.migrate_name_bank()
        logging.info("Artwork bank ready (%d records)", len(self.selections))

    @staticmethod
    def art_key(name):
        return name_key(name)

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

    def set_art_style(self, p, i, value, face="front"):
        card = self.index(p, i).card
        if p.kind == "custom_tokens" or face != "front" or card.requires_back or i >= p.token_start:
            raise ValueError("Elige el estilo de una carta normal.")
        option = next((o for o in self.lookup_arts(self.lookup_name(card)) if o.value == value), None)
        if option is None:
            raise ValueError("Arte no encontrado; actualiza las versiones.")
        return self.set_style_preference(style_from_option(option))

    def set_style_preference(self, data):
        self.art_style = validate_style(data)
        tmp = self.style_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.art_style, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.style_path)
        return self.art_style

    def set_preferences(self, data):
        if not isinstance(data, dict) or any(
                k not in DEFAULT_PREFERENCES or type(v) is not bool for k, v in data.items()):
            raise ValueError("Preferencias no válidas: utiliza valores booleanos.")
        if not self.independent_art and data.get("sync_art_across_projects") is False:
            raise ValueError("Los artes independientes requieren el banco multiusuario.")
        updated = {**self.preferences, **data}
        tmp = self.preferences_path.with_name("." + uuid4().hex + ".tmp")
        try:
            tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.preferences_path)
        finally:
            tmp.unlink(missing_ok=True)
        self.preferences = updated
        return dict(updated)

    def recovery_choice(self, name, token=False):
        return self.selections.get(name_key(name, token), {})

    def publish_recovered(self, p, i, item):
        self.publish(item, False, manual=False, replace=True)

    def resolve_entry(self, pid, card):
        result = self.exporter.resolve_images(pid, [self.lookup_card(card)])[0]
        if card.back_name and result.card.requires_back:
            raise ValueError("La ficha emparejada no puede sustituirse por una carta de dos caras oficiales.")
        return result.model_copy(update={"card": self.restore_reference(card, result.card)})

    def save_selections(self):
        tmp = self.selection_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.selections, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.selection_path)

    @staticmethod
    def valid(path):
        return path is not None and Path(path).is_file()

    @staticmethod
    def language_key(name, art):
        return card_name(name).casefold() + "|" + (art or "").removeprefix("scryfall:")

    def remember_languages(self, name, options):
        for option in options:
            status = option_language(option)
            key = self.language_key(name, option.value)
            if status != "unknown" or key not in self.languages:
                self.languages[key] = status

    def save_languages(self):
        tmp = self.language_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.languages, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.language_path)

    def art_language(self, name, art):
        if not name or not art or art.startswith("file:"):
            return "unknown"
        key = self.language_key(name, art)
        if self.languages.get(key, "unknown") != "unknown":
            return self.languages[key]
        for data in self.catalog.get(name, []):
            option = ArtOption.model_validate(data)
            if option.value.removeprefix("scryfall:") == art.removeprefix("scryfall:"):
                return option_language(option)
        # Freshly imported MPC documents are already in memory.
        if art.startswith("mpc:"):
            from .strategies.mtg import _mpc_language
            data = getattr(self.strategy, "_mpc_card_cache", {}).get(art[4:])
            if data:
                return _mpc_language(data)
        return "unknown"

    def record_language(self, record):
        if not record:
            return "unknown"
        status = self.art_language(record.get("search_name") or record.get("name"), record.get("art"))
        if status in ("foreign", "textless") or record.get("language_status") in ("foreign", "textless"):
            return status if status in ("foreign", "textless") else record["language_status"]
        if status != "unknown":
            return status
        if record.get("language_status") in ("foreign", "textless", "english"):
            return record["language_status"]
        if record.get("option"):
            return option_language(ArtOption.model_validate(record["option"]))
        return "unknown"

    def review_languages(self, p, indexes):
        """Review provider metadata for selected images, without changing pixels."""
        indexes = list(dict.fromkeys(indexes))
        if len(indexes) > 100:
            raise ValueError("Máximo 100 referencias por lote.")
        refs = []
        for i in indexes:
            item = self.index(p, i)
            card = item.card
            if p.kind == "custom_tokens":
                continue
            if card.art and not card.art.startswith("file:"):
                refs.append((self.lookup_name(card), card.art))
            if card.back_name and card.back_art and not card.back_art.startswith("file:"):
                refs.append((self.lookup_name(card, "back"), card.back_art))
        review = getattr(self.strategy, "review_art_languages", None)
        if review:
            for (name, art), status in review(list(dict.fromkeys(refs))).items():
                key = self.language_key(name, art)
                if status != "unknown" or key not in self.languages:
                    self.languages[key] = status
        for name, art in refs:
            status = self.art_language(name, art)
            self.languages.setdefault(self.language_key(name, art), status)
        self.save_languages()
        return {"reviewed": len(refs)}

    def bank_record(self, name, token=False, pair=False, paired=False):
        key = name_key(name, token)
        record = self.selections.get(key)
        if record and (not pair or record.get("back_path")) and (not paired or not record.get("back_path")):
            return key, record
        # A deck may use just the front name of a physical DFC.
        if not token and not paired:
            front = card_name(name).casefold().split(" // ")[0]
            candidates = [(k, r) for k, r in self.selections.items()
                          if r.get("back_path") and not k.startswith("token:")
                          and k.split(" // ")[0] == front]
            if len(candidates) == 1:
                return candidates[0]
        return key, None

    def apply_item(self, item, token=False):
        card = item.card
        _, choice = self.bank_record(card.name, token, card.requires_back, bool(card.back_name))
        paths, arts = {}, {}
        if choice and self.valid(choice.get("path")) and self.record_language(choice) not in ("foreign", "textless"):
            if choice.get("back_path"):
                if self.valid(choice["back_path"]):
                    paths.update(front_path=Path(choice["path"]), back_path=Path(choice["back_path"]))
                    arts.update(art=choice.get("art"), requires_back=True, front_only=False,
                                back_name=None, back_art=None, back_search_name=None)
            elif not card.requires_back:
                paths["front_path"] = Path(choice["path"])
                arts["art"] = choice.get("art")
            if paths and choice.get("search_name"):
                arts["search_name"] = choice["search_name"]
        if card.back_name and not card.requires_back:
            _, choice = self.bank_record(card.back_name, token, paired=True)
            if choice and self.valid(choice.get("path")) and self.record_language(choice) not in ("foreign", "textless"):
                paths["back_path"] = Path(choice["path"])
                arts["back_art"] = choice.get("art")
                if choice.get("search_name"):
                    arts["back_search_name"] = choice["search_name"]
        if not paths:
            return item
        return item.model_copy(update={**paths, "card": card.model_copy(update=arts)})

    def apply_selections(self, p):
        if p.kind == "custom_tokens":
            return False
        changed = False
        for i, item in enumerate(p.resolved):
            updated = self.apply_item(item, i >= p.token_start)
            if updated != item:
                p.resolved[i] = updated
                changed = True
        return changed

    def publish(self, item, token=False, face="front", manual=False, replace=False):
        """Store one selected image, or one complete verified pair, under its name."""
        card = item.card
        pair = card.requires_back
        if pair:
            if not self.valid(item.front_path) or not self.valid(item.back_path):
                return
            name, art, path, alias = card.name, card.art, item.front_path, card.search_name
        elif face == "back":
            name, art, path, alias = card.back_name, card.back_art, item.back_path, card.back_search_name
        else:
            name, art, path, alias = card.name, card.art, item.front_path, card.search_name
        if not name or not self.valid(path):
            return
        key, previous = self.bank_record(name, token, pair, bool(card.back_name) or face == "back")
        if previous and not replace and self.valid(previous.get("path")) and (
            not pair or self.valid(previous.get("back_path"))
        ):
            return
        # A complete DFC must never overwrite a single-face image or vice versa.
        if previous is None and key in self.selections:
            return
        target = filename(self.cache, key, name, self.selections)
        write_png(Path(path), target)
        entry = {"name": name, "art": art, "path": str(target),
                 "dpi": estimate_print_dpi(target) or 0, "manual": manual,
                 "search_name": alias, "language_status": self.art_language(alias or name, art)}
        if pair:
            reverse = filename(self.cache, key, name, self.selections, back=True)
            write_png(Path(item.back_path), reverse)
            entry["back_path"] = str(reverse)
        self.selections[key] = entry

    def sync_selection(self, p, item, face, manual=True):
        if p.kind == "custom_tokens":
            self.store.save(p)
            return
        index = next(i for i, current in enumerate(p.resolved) if current is item or current == item)
        old_paths = self.managed_paths()
        self.publish(item, index >= p.token_start, face, manual, replace=True)
        self.save_selections()
        self.apply_selections(p)
        self.store.save(p)
        for other in self.store.list():
            if other.id != p.id and self.apply_selections(other):
                self.store.save(other)
        self.cleanup_bank(old_paths)

    def managed_paths(self):
        paths = set()
        for p in self.store.list():
            paths.add(p.common_back.resolve())
            for item in p.resolved:
                paths.update(path.resolve() for path in (item.front_path, item.back_path) if path)
        # Archived custom projects may still own unique uploaded artwork.
        for path in (self.output / "deleted-projects").glob("*.json"):
            try:
                p = Project.model_validate_json(path.read_text(encoding="utf-8"))
                paths.add(p.common_back.resolve())
                for item in p.resolved:
                    paths.update(face.resolve() for face in (item.front_path, item.back_path) if face)
            except (OSError, ValueError):
                logging.warning("Could not read archived project %s", path)
        for entry in self.selections.values():
            paths.update(Path(entry[field]).resolve() for field in ("path", "back_path") if entry.get(field))
        return paths

    def cleanup_bank(self, previous=()):
        """Only remove generated cache files no saved project or bank record uses."""
        live = self.managed_paths()
        cache = self.cache.resolve()
        legacy = (self.output / "mtg").resolve()
        candidates = set(previous)
        candidates.update(p.resolve() for p in self.downloads.glob("*.png"))
        candidates.update(p.resolve() for p in self.cache.glob("*.png")
                          if re.fullmatch(r"[A-Za-z0-9_-]+_[a-f0-9]{32}(?:-[a-f0-9]{16})?\.png", p.name))
        for path in candidates - live:
            path = Path(path)
            in_legacy = path.is_relative_to(legacy) and path.parent.name == "images"
            if path.parent in (cache, self.downloads.resolve()) or in_legacy:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logging.exception("Could not remove obsolete image %s", path)

    def resolve_with_bank(self, pid, item, token=False, resolver=None):
        """Reuse the active name before contacting either image source."""
        underlying = resolver or (lambda card: self.resolve_entry(pid, card))
        def resolve(card):
            if token and custom_token_name(card.name):
                path = None
                if (card.art or "").startswith("file:") and card.art[5:] in self.backs():
                    path = self.image_path(card.art[5:])
                return ResolvedCard(card=card, front_path=path)
            return underlying(card)
        item = self.apply_item(item, token)
        card = item.card
        if not self.valid(item.front_path) or (card.requires_back and not self.valid(item.back_path)):
            # An explicitly paired token reverse is resolved independently.
            lookup = card.model_copy(update={"back_name": None, "back_art": None, "back_search_name": None}) if card.back_name else card
            result = resolve(lookup)
            if card.back_name and not result.card.requires_back:
                result = result.model_copy(update={"card": result.card.model_copy(update={
                    "back_name": card.back_name, "back_art": card.back_art,
                    "back_search_name": card.back_search_name}),
                    "back_path": item.back_path})
            if result.card.requires_back:
                if self.valid(result.front_path) and self.valid(result.back_path):
                    item = result
                elif card.requires_back and card.art == result.card.art:
                    item = result.model_copy(update={
                        "front_path": item.front_path if self.valid(item.front_path) else result.front_path,
                        "back_path": item.back_path if self.valid(item.back_path) else result.back_path})
                elif not self.valid(item.front_path):
                    item = result
            elif not self.valid(item.front_path):
                item = result
            card = item.card
        if card.back_name and not card.requires_back and not self.valid(item.back_path):
            reverse = resolve(DeckCard(name=card.back_name, quantity=1,
                                       search_name=card.back_search_name, art=card.back_art))
            if not reverse.card.requires_back and self.valid(reverse.front_path):
                item = item.model_copy(update={"back_path": reverse.front_path,
                    "card": card.model_copy(update={"back_art": reverse.card.art})})
        self.publish(item, token)
        if item.card.back_name and not item.card.requires_back:
            self.publish(item, token, "back")
        return self.apply_item(item, token)

    def resolve_batch(self, pid, entries, token_start, report=None, respect_printing=False, progress=None):
        """Plan unique missing faces, download concurrently, publish serially.

        The workers never mutate the canonical bank or project JSON. Existing
        bank hits skip all network work, and paired token faces share a task.
        """
        notify = progress or (lambda *args: None)
        notify("Comprobando banco de imágenes")
        start = time.monotonic()
        tasks = {}
        new_indexes = []
        def key(card, token):
            return (name_key(card.name, token), card.requires_back)

        for i, original in enumerate(entries):
            token = i >= token_start
            item = self.apply_item(original, token)
            card = item.card
            missing_front = not self.valid(item.front_path) or (card.requires_back and not self.valid(item.back_path))
            missing_back = bool(card.back_name and not card.requires_back and not self.valid(item.back_path))
            if missing_front or missing_back:
                new_indexes.append(i)
            if missing_front:
                front = card.model_copy(update={"back_name": None, "back_art": None,
                                                "back_search_name": None}) if card.back_name else card
                if not (token and custom_token_name(front.name)):
                    tasks.setdefault(key(front, token), front)
            if missing_back:
                reverse = DeckCard(name=card.back_name, quantity=1,
                                   search_name=card.back_search_name, art=card.back_art)
                if not (token and custom_token_name(reverse.name)):
                    tasks.setdefault(key(reverse, token), reverse)

        if report is not None:
            report.update(new_indexes=new_indexes, reused_entries=len(entries)-len(new_indexes),
                          unique_missing_faces=len(tasks))
        logging.info("Import preflight: %d cached references, %d references needing images, %d unique missing face requests",
                     len(entries)-len(new_indexes), len(new_indexes), len(tasks))
        prepared = {}
        if tasks:
            inputs = list(tasks.values())
            lookups = [self.lookup_card(c) for c in inputs]
            prefetch = getattr(self.strategy, "prefetch_soriano_metadata", None)
            notify("Consultando metadatos de cartas", 0, 0)
            if prefetch:
                prefetch(lookups)
            prefer = getattr(self.strategy, "preferred_new_card", None)
            if prefer:
                # The canonical bank was checked before building these tasks.
                # Select a style before downloading, not via a second pass.
                eligible = [j for j, (k, c) in enumerate(zip(tasks, lookups))
                            if not k[0].startswith("token:") and not c.requires_back
                            and not (c.art or "").startswith("file:")]
                original_lookups = list(lookups)
                prime = getattr(self.strategy, "prefetch_art_catalog", None)
                select_printing = getattr(self.strategy, "preferred_import_printing", None) if respect_printing else None
                style_indexes = list(eligible)
                if select_printing:
                    style_indexes = []
                    notify("Comprobando ediciones originales", 0, len(eligible))
                    with ThreadPoolExecutor(max_workers=self.workers) as pool:
                        for n, (j, candidate) in enumerate(zip(eligible, pool.map(lambda j: select_printing(lookups[j]), eligible)), 1):
                            if candidate is None:
                                style_indexes.append(j)
                            else:
                                lookups[j] = candidate
                            notify("Comprobando ediciones originales", n, len(eligible))
                notify("Buscando ediciones y artes compatibles")
                if style_indexes and prime:
                    prime([lookups[j].name for j in style_indexes])
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    for n, (j, candidate) in enumerate(zip(style_indexes, pool.map(lambda j: prefer(lookups[j], self.art_style), style_indexes)), 1):
                        lookups[j] = candidate
                        notify("Seleccionando artes", n, len(style_indexes))
            notify("Descargando imágenes", 0, len(lookups))
            results = self.exporter.resolve_images(pid, lookups, workers=self.workers,
                on_completed=(lambda i, total, card: notify("Resolviendo imágenes", i, total)) if progress else None)
            if prefer:
                # A failed preferred download can fall back to the original
                # reference; do not download another version after success.
                fallback = [j for j in eligible if not self.valid(results[j].front_path)
                            and lookups[j] != original_lookups[j]]
                if fallback:
                    notify("Recuperando artes alternativos", 0, len(fallback))
                    recovered = self.exporter.resolve_images(pid, [original_lookups[j] for j in fallback],
                        workers=self.workers, on_completed=(lambda i, total, card: notify("Recuperando artes alternativos", i, total)) if progress else None)
                    for j, result in zip(fallback, recovered):
                        results[j] = result
            for k, card, result in zip(tasks, inputs, results):
                prepared[k] = result.model_copy(update={"card": self.restore_reference(card, result.card)})

        resolved = []
        notify("Organizando cartas y fichas", 0, len(entries))
        for i, item in enumerate(entries):
            token = i >= token_start
            def reuse(card):
                result = prepared.get(key(card, token))
                if result is None:
                    return self.resolve_entry(pid, card)
                # Reuse pixels and the selected print, not another entry's
                # quantity, original reference, foil flags or token pairing.
                if result.card.requires_back:
                    updated = card.model_copy(update={"name": result.card.name,
                        "art": result.card.art, "requires_back": True, "front_only": False,
                        "back_name": None, "back_art": None})
                else:
                    # Only remove a failed printing suffix after a successful
                    # resolution of the same name; retain manual search aliases.
                    clean, edition, number = _parse_card_reference(card.name)
                    name = (clean if not card.search_name and (edition or number)
                            and result.front_path and result.card.name == clean else card.name)
                    updated = card.model_copy(update={"name": name, "art": result.card.art,
                        "front_only": result.card.front_only})
                return result.model_copy(update={"card": updated})
            resolved.append(self.resolve_with_bank(pid, item, token, reuse))
            notify("Organizando cartas y fichas", i + 1, len(entries))
        logging.info("Resolved %d references (%d unique missing faces, %d workers) in %.2fs",
                     len(entries), len(tasks), self.workers, time.monotonic()-start)
        return resolved

    def recover_bank_index(self, projects):
        """Recover missing index entries from known project faces, not filenames.

        A complete verified pair is required for physical DFCs. Never infer
        rules identity or a single-faced layout from an unindexed PNG name.
        """
        candidates = []
        for p in projects:
            if p.kind == "custom_tokens":
                continue
            for i, item in enumerate(p.resolved):
                token = i >= p.token_start
                card = item.card
                for face in ("front", "back") if card.back_name and not card.requires_back else ("front",):
                    name = card.name if face == "front" else card.back_name
                    path = item.front_path if face == "front" else item.back_path
                    if not self.valid(path) or (card.requires_back and not self.valid(item.back_path)):
                        continue
                    _, record = self.bank_record(name, token, card.requires_back, bool(card.back_name))
                    if record and self.valid(record.get("path")) and (not card.requires_back or self.valid(record.get("back_path"))):
                        continue
                    dpi = estimate_print_dpi(path) or 0
                    candidates.append((dpi, item, token, face))
        for _, item, token, face in sorted(candidates, key=lambda x:x[0], reverse=True):
            try:
                self.publish(item, token, face)
            except (OSError, ValueError):
                logging.exception("Could not recover image bank entry for %s", item.card.name)
        if candidates:
            self.save_selections()

    def migrate_name_bank(self):
        projects = self.store.list()
        if self.selection_path.is_file():
            self.recover_bank_index(projects)
            for p in projects:
                if self.apply_selections(p):
                    self.store.save(p)
            self.cleanup_bank()
            return
        # Back up JSON before changing references. Original user uploads stay
        # in input/images; only redundant managed downloads are reclaimed.
        backup = self.output / "project-backups-v3"
        backup.mkdir(parents=True, exist_ok=True)
        old_backup = self.output / "project-backups-v2"
        old_backup.mkdir(exist_ok=True)
        for path in self.store.folder.glob("*.json"):
            for folder in (backup, old_backup):
                target = folder / path.name
                if not target.is_file():
                    shutil.copyfile(path, target)
        try:
            legacy = json.loads(self.legacy_selection_path.read_text(encoding="utf-8"))
            shutil.copyfile(self.legacy_selection_path, backup / "art_selection.json")
        except (OSError, ValueError):
            legacy = {}
        previous = self.managed_paths()
        candidates = []
        for p in projects:
            if p.kind == "custom_tokens":
                continue
            for i, item in enumerate(p.resolved):
                token = i >= p.token_start
                faces = ("front", "back") if item.card.back_name and not item.card.requires_back else ("front",)
                for face in faces:
                    path = item.front_path if face == "front" else item.back_path
                    name = item.card.name if face == "front" else item.card.back_name
                    if not name or not self.valid(path):
                        continue
                    dpi = estimate_print_dpi(path) or 0
                    if item.card.requires_back:
                        if not self.valid(item.back_path):
                            continue
                        dpi = min(dpi, estimate_print_dpi(item.back_path) or 0)
                    manual = any(v.get("manual") and v.get("path") and
                                 Path(v["path"]).resolve() == path.resolve() for v in legacy.values())
                    candidates.append((manual, dpi, p.id, i, face, token, item))
        # Select a manual choice first, then the best existing pixel resolution.
        for manual, _, _, _, face, token, item in sorted(candidates, key=lambda x: (x[0], x[1]), reverse=True):
            try:
                self.publish(item, token, face, manual)
            except (OSError, ValueError):
                logging.exception("Could not migrate artwork for %s", item.card.name)
        # Fill missing images from existing bank entries, or fetch only when
        # no reusable image is available. A failed lookup stays visible.
        attempted = set()
        for p in projects:
            if p.kind == "custom_tokens":
                continue
            self.apply_selections(p)
            for i, item in enumerate(p.resolved):
                if i in p.excluded_tokens:
                    continue
                token = i >= p.token_start
                key = (name_key(item.card.name, token), name_key(item.card.back_name, token) if item.card.back_name else "")
                if not self.valid(item.front_path) or ((item.card.requires_back or item.card.back_name) and not self.valid(item.back_path)):
                    if key not in attempted:
                        attempted.add(key)
                        try:
                            p.resolved[i] = self.resolve_with_bank(p.id, item, token)
                        except Exception:
                            logging.exception("Could not recover image for %s", item.card.name)
            self.apply_selections(p)
            self.store.save(p)
        self.save_selections()
        for p in self.store.list():
            if self.apply_selections(p):
                self.store.save(p)
        self.cleanup_bank(previous)
        logging.info("Name bank migration complete: %d artworks", len(self.selections))

    def get(self, pid):
        if not re.fullmatch(r"[a-f0-9]{32}", pid):
            raise ValueError("Proyecto no válido.")
        path = self.store.folder / (pid + ".json")
        if not path.is_file():
            raise ValueError("Proyecto no encontrado.")
        return Project.model_validate_json(path.read_text(encoding="utf-8"))

    def remove_project(self, pid):
        project = self.get(pid)
        self.store.remove(project)
        # The artwork bank is deliberately independent of the project library.
        # Do not remove any images, reverses or existing print orders here.
        return {"id": pid, "removed": True}

    def summary(self, p):
        return {"id": p.id, "name": p.name, "kind": p.kind, "cards": p.card_count(), "tokens": p.token_count()}

    @staticmethod
    def padding_info(path):
        if not path or not path.is_file():
            return None
        result = analyze_padding(path, _source_bleed_mm(path))
        return {"zoom": round(result.zoom, 4), "borders_mm": [round(x, 2) for x in result.borders_mm]}

    def detail(self, p):
        # Full-resolution padding analysis can be CPU/memory heavy. Use a
        # smaller pool than downloads and analyse each shared file only once.
        paths = list(dict.fromkeys(path for item in p.resolved for path in
                                  (item.front_path, item.back_path) if path))
        if p.common_back not in paths:
            paths.append(p.common_back)
        with ThreadPoolExecutor(max_workers=min(8, self.workers)) as pool:
            info = dict(zip(paths, pool.map(self.previews.info, paths)))
        padding = {path: meta["padding"] if meta else None for path, meta in info.items()}
        entries = []
        for i, item in enumerate(p.resolved):
            card = item.card
            front = item.front_path and item.front_path.is_file()
            back = item.back_path and item.back_path.is_file()
            entries.append({
                "index": i, "name": card.name, "quantity": card.quantity,
                "bank_key": name_key(card.name, i >= p.token_start),
                "token": i >= p.token_start, "excluded": i in p.excluded_tokens,
                "requires_back": card.requires_back, "back_name": card.back_name,
                "art": card.art, "front": bool(front), "back": bool(back),
                "back_art": card.back_art, "search_name": card.search_name, "back_search_name": card.back_search_name,
                "language_status": self.art_language(self.lookup_name(card), card.art),
                "back_language_status": self.art_language(self.lookup_name(card, "back"), card.back_art) if card.back_name else None,
                "clean_name": _parse_card_reference(self.lookup_name(card))[0],
                "back_clean_name": _parse_card_reference(self.lookup_name(card, "back"))[0] if card.back_name else None,
                "versions": len(self.catalog[self.lookup_name(card)]) if self.lookup_name(card) in self.catalog else None,
                "dpi": (info.get(item.front_path) or {}).get("dpi") if front else None,
                "padding": padding.get(item.front_path),
                "back_padding": padding.get(item.back_path),
            })
        return dict(self.summary(p), source=p.source_url, warnings=p.token_warnings,
                    common_back=self.common_back_name(p.common_back), common_back_padding=padding.get(p.common_back), entries=entries,
                    token_list=self.token_list(p) if p.kind == "deck" else [])

    def add(self, url="", text="", name="mazo", tokens=True, report=None, respect_printing=False, progress=None, include_sideboard=False):
        notify = progress or (lambda *args: None)
        notify("Leyendo lista del mazo")
        if url.strip():
            name, text = import_deck_url(url)
        cards, explicit_tokens = parse_import_text(text, include_sideboard=include_sideboard)
        if not cards or any(c.tcg not in (None, "mtg") or c.sheet for c in cards):
            raise ValueError("Introduce una lista de Magic válida.")
        for card in cards + explicit_tokens:
            for art in (card.art, card.back_art):
                if art and art.startswith("file:") and art[5:] not in self.backs():
                    raise ValueError("Imagen local no válida.")
        cards = [c.model_copy(update={"foil": False, "back_foil": False}) for c in cards]
        count = len(cards)
        text = canonical_deck_text(cards)
        explicit_tokens = [c.model_copy(update={"foil": False, "back_foil": False}) for c in explicit_tokens]
        warnings = []
        if tokens:
            notify("Identificando fichas del mazo")
            extra, warnings = discover_tokens(cards)
            explicit_keys = {name_key(c.name, True) for c in explicit_tokens}
            explicit_keys.update(name_key(c.back_name, True) for c in explicit_tokens if c.back_name)
            cards.extend(c for c in extra if name_key(c.name, True) not in explicit_keys)
        cards.extend(explicit_tokens)
        pid = uuid4().hex
        resolved = self.resolve_batch(pid, [ResolvedCard(card=card) for card in cards], count, report=report,
                                      respect_printing=respect_printing, progress=progress)
        notify("Guardando proyecto e imágenes")
        p = Project(id=pid, name=name.strip() or "mazo", source_url=url, deck_text=text,
                    resolved=resolved, token_start=count, token_warnings=warnings,
                    common_back=self.default)
        self.apply_selections(p)
        self.store.save(p)
        self.save_selections()
        self.cleanup_bank()
        # The primary resolver already tries the preferred art and original
        # printing. Only query full galleries for unresolved ordinary cards.
        # Never replace good images, manual uploads, or mix physical DFCs.
        missing = [i for i in self.missing_indexes(p)
                   if i < p.token_start and not p.resolved[i].card.requires_back
                   and not p.resolved[i].card.back_name
                   and not (p.resolved[i].card.art or "").startswith("file:")]
        for start in range(0, len(missing), 24):
            batch = missing[start:start + 24]
            notify("Buscando alternativas para imágenes faltantes", start, len(missing))
            try:
                self.scan_batch(p, batch, best=True, max_candidates=4)
            except Exception:
                # The imported project is already saved. A provider failure
                # must not lose the deck or turn it into a duplicate import.
                logging.exception("Automatic missing-image recovery failed")
            notify("Buscando alternativas para imágenes faltantes",
                   start + len(batch), len(missing))
        return p

    def missing_indexes(self, p):
        return [i for i, item in enumerate(p.resolved)
                if i not in p.excluded_tokens and (
                    not self.valid(item.front_path) or
                    ((item.card.requires_back or item.card.back_name)
                     and not self.valid(item.back_path)))]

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
        source = self.image_path(marker[5:])
        target = self.cache / (self.exporter.cache_key(None, "", marker) + ".png")
        if not target.is_file():
            # Normalize container format without reducing pixel dimensions.
            with Image.open(source) as image:
                image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(target, "PNG")
        return marker, target

    def add_custom_token(self, p, data):
        name = data.get("name", "")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise ValueError("Introduce el nombre de la ficha.")
        name = name.strip()
        if p.kind != "custom_tokens" and not custom_token_name(name):
            name = "custom: " + name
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
            back_name = str(data.get("back_name") or (name + " · reverso" if p.kind == "deck" else "Reverso personalizado")).strip()[:250]
        p.resolved.append(ResolvedCard(
            card=DeckCard(name=name.strip(), quantity=qty, art=art, custom_token_upload=True,
                          back_name=back_name, back_art=back_art),
            front_path=front, back_path=back))
        if p.kind == "deck":
            item = p.resolved[-1]
            self.publish(item, True, manual=True)
            if item.card.back_name:
                self.publish(item, True, "back", manual=True)
            self.save_selections()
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
            name = name.strip()
            if p.kind == "deck" and not custom_token_name(name):
                name = "custom: " + name
            card = card.model_copy(update={"name": name})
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
                card = card.model_copy(update={"back_art": marker, "back_name": card.name + " · reverso" if p.kind == "deck" else "Reverso personalizado"})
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
        if p.kind == "deck":
            self.publish(p.resolved[i], True, manual=True)
            if card.back_name:
                self.publish(p.resolved[i], True, "back", manual=True)
            self.save_selections()
        self.store.save(p)
        return p

    def preview_cache(self):
        return PreviewCache(self.output / ".preview-cache")

    def default_image_path(self):
        return self.images / "soriano-playtest-back.png"

    def local_strategy(self):
        return LocalStrategy(str(self.images))

    def image_path(self, name):
        return self.images / name

    def common_back_name(self, path):
        return path.name

    def store_upload(self, name, raw):
        path = self.images / name
        if not path.is_file():
            path.write_bytes(raw)
        return name

    def upload_face(self, marker, card):
        source = self.image_path(marker[5:])
        target = self.cache / (self.exporter.cache_key(card.tcg, card.name, marker) + ".png")
        if not target.is_file():
            shutil.copyfile(source, target)
        return target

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
        return self.store_upload(name, raw)

    def change(self, p, data):
        if "name" in data:
            p.name = str(data["name"]).strip()[:200] or p.name
        if "common_back" in data:
            name = data["common_back"]
            if name not in self.backs():
                raise ValueError("Reverso no encontrado.")
            p.common_back = self.image_path(name)
        if "image" in data:
            p.common_back = self.image_path(self.save_image(data["image"]))
        self.store.save(p)
        return p

    def index(self, p, i):
        if i < 0 or i >= len(p.resolved):
            raise ValueError("Carta no encontrada.")
        return p.resolved[i]

    def change_card(self, p, i, data):
        item = self.index(p, i)
        custom_face_upload = data.get("custom_token_face") is True
        if custom_face_upload and ("image" not in data or i < p.token_start or item.card.requires_back):
            raise ValueError("Solo puedes declarar una cara personalizada de una ficha no oficial.")
        if p.kind == "custom_tokens" or (i >= p.token_start and not item.card.requires_back
                and custom_token_name(item.card.name) and (item.card.custom_token_upload or "back_mode" in data)
                and not ("art" in data or "search_name" in data or "back_search_name" in data)):
            return self.change_custom_token(p, i, data)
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
            if custom_face_upload:
                field = "name" if face == "front" else "back_name"
                name = getattr(card, field)
                if not name:
                    raise ValueError("Esta ficha usa el reverso común del proyecto.")
                if not custom_token_name(name):
                    edits = {field: "custom: " + name,
                             "search_name" if face == "front" else "back_search_name": None}
                    # Preserve a same-name token pair's identity without
                    # replacing either image or changing the reverse mode.
                    if card.back_name == card.name:
                        edits.update(name="custom: " + name, back_name="custom: " + name,
                                     search_name=None, back_search_name=None)
                    card = card.model_copy(update=edits)
            local_token = (i >= p.token_start and not card.requires_back
                           and custom_token_name(card.name if face == "front" else card.back_name))
            if verify and not local_token:
                if i >= p.token_start and face == "back" and card.back_name and not card.requires_back:
                    reverse = DeckCard(name=card.back_search_name or card.back_name, quantity=1, art=card.back_art)
                    checked = verify(reverse)
                    if checked is None or checked.requires_back:
                        raise ValueError("No se pudo verificar el tipo de ficha. Si es personalizada, marca esa opción.")
                else:
                    checked = verify(self.lookup_card(card))
                    if checked is None:
                        raise ValueError("No se pudo verificar el tipo de carta. Si es una ficha personalizada, marca esa opción.")
                    card = self.restore_reference(card, checked)
            if card.requires_back and not data.get("confirm_official"):
                raise ValueError("Confirma que la imagen corresponde a la cara oficial de esta edición.")
            if face == "back" and not (card.requires_back or card.back_name):
                raise ValueError("Esta carta usa el reverso común del proyecto.")
            marker = "file:" + self.save_image(data["image"])
            target = self.upload_face(marker, card)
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
            if i >= p.token_start and custom_token_name(card.name if data.get("face", "front") == "front" else card.back_name):
                raise ValueError("Sube una imagen propia para esta ficha personalizada.")
            if art is not None and not isinstance(art, str):
                raise ValueError("Arte no válido.")
            # Arbitrary local path markers must never be accepted from the web.
            if art and art.startswith("file:") and art[5:] not in self.backs():
                raise ValueError("Imagen local no válida.")
            face = data.get("face", "front")
            if self.art_language(self.lookup_name(card, face), art) in ("foreign", "textless"):
                raise ValueError("Elige un arte en inglés con texto de reglas.")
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
                        source = self.image_path(marker[5:])
                        if source.is_file():
                            _, updates[field] = self.custom_face(base64.b64encode(source.read_bytes()).decode())
                if updates:
                    p.resolved[i] = item.model_copy(update=updates)
            self.store.save(p)
            return p
        previous = self.managed_paths()
        for i, item in enumerate(p.resolved):
            if (not self.valid(item.front_path) or
                ((item.card.requires_back or item.card.back_name) and not self.valid(item.back_path))):
                card = item.card
                edits = {}
                if card.search_name and not self.valid(item.front_path) and not card.requires_back:
                    edits["art"] = None
                if card.back_search_name and not self.valid(item.back_path):
                    edits["back_art"] = None
                p.resolved[i] = self.resolve_with_bank(p.id, item.model_copy(update={
                    "card": card.model_copy(update=edits)}), i >= p.token_start)
        self.apply_selections(p)
        self.store.save(p)
        self.save_selections()
        for other in self.store.list():
            if other.id != p.id and self.apply_selections(other):
                self.store.save(other)
        self.cleanup_bank(previous)
        return p

    def reduce_token_reserves(self, p):
        """Explicit opt-in for existing decks; keep art, pairs and exclusions.

        Match exact token references, never guess whether same-name tokens
        have the same abilities. Unmatched/manual tokens are left alone.
        """
        if p.kind != "deck":
            raise ValueError("Solo se pueden ajustar las fichas de un mazo.")
        cards = parse_deck_text(p.deck_text) if p.deck_text.strip() else [
            item.card for item in p.resolved[:p.token_start]]
        if not cards:
            return p
        recommendations, warnings = discover_tokens(cards)
        targets = {name_key(card.name, True): card.quantity for card in recommendations}
        for i in range(p.token_start, len(p.resolved)):
            if i in p.excluded_tokens:
                continue
            item = p.resolved[i]
            target = targets.get(name_key(item.card.name, True))
            if target is not None and item.card.quantity > target:
                p.resolved[i] = item.model_copy(update={
                    "card": item.card.model_copy(update={"quantity": target})})
        p.token_warnings = list(dict.fromkeys(p.token_warnings + warnings))
        self.store.save(p)
        return p

    def token_list(self, p):
        """Editable front reserves plus any manually selected back-only types."""
        fronts, backs = {}, {}
        for i, item in enumerate(p.resolved[p.token_start:], p.token_start):
            if i in p.excluded_tokens:
                continue
            card = item.card
            key = name_key(card.name, True)
            name, qty = fronts.get(key, (card.name, 0))
            fronts[key] = (name, qty + card.quantity)
            if card.back_name and not card.requires_back:
                key = name_key(card.back_name, True)
                name, qty = backs.get(key, (card.back_name, 0))
                backs[key] = (name, qty + card.quantity)
        return [{"name": name, "quantity": qty, "key": key} for key, (name, qty) in
                list(fronts.items()) + [(k,v) for k,v in backs.items() if k not in fronts]]

    def replace_token_list(self, p, text):
        """Replace only the token section, with a bank-first full re-pair."""
        if p.kind != "deck":
            raise ValueError("La lista de fichas pertenece a un mazo.")
        requested = parse_token_list(text)
        old = {}
        for item in p.resolved[p.token_start:]:
            card = item.card
            old[name_key(card.name, True)] = item
            self.publish(item, True)
            if card.back_name and not card.requires_back:
                reverse = ResolvedCard(card=DeckCard(name=card.back_name, quantity=1,
                    art=card.back_art, search_name=card.back_search_name), front_path=item.back_path)
                old.setdefault(name_key(card.back_name, True), reverse)
                self.publish(item, True, "back")
        self.save_selections()
        singles = {}
        canonical = getattr(self.strategy, "manual_token_reference", None)
        for name, qty in requested:
            key = name_key(name, True)
            record = self.selections.get(key)
            prior = old.get(key)
            if custom_token_name(name):
                card = DeckCard(name=name, quantity=qty)
            elif record and self.valid(record.get("path")) and (
                    not record.get("back_path") or self.valid(record["back_path"])):
                card = DeckCard(name=record.get("name") or name, quantity=qty,
                                art=record.get("art"), search_name=record.get("search_name"),
                                requires_back=bool(record.get("back_path")))
            elif prior is not None and prior.card.requires_back:
                card = prior.card.model_copy(update={"quantity": qty})
            else:
                _, edition, number = _parse_card_reference(name)
                matches = [(k, v) for k, v in self.selections.items()
                           if k.startswith("token:" + card_name(name).casefold() + "|")
                           and self.valid(v.get("path"))]
                if not edition and not number and len(matches) > 1:
                    raise ValueError("Ficha ambigua: " + name + ". Elige: " +
                                     "; ".join(v["name"] for _, v in matches))
                if not edition and not number and len(matches) == 1:
                    _, v = matches[0]
                    card = DeckCard(name=v["name"], quantity=qty, art=v.get("art"),
                                    search_name=v.get("search_name"),
                                    requires_back=bool(v.get("back_path")))
                elif canonical:
                    card = canonical(name).model_copy(update={"quantity": qty})
                else:
                    card = DeckCard(name=name, quantity=qty)
            key = name_key(card.name, True)
            if key in singles:
                previous = singles[key]
                qty = previous.quantity + card.quantity
                if qty > 999:
                    raise ValueError("Máximo 999 copias por ficha.")
                card = previous.model_copy(update={"quantity": qty})
            singles[key] = card
        entries = [ResolvedCard(card=card) for card in singles.values()]
        resolved = self.resolve_batch(p.id, entries, 0)
        paired = pair_token_entries(resolved)
        p.resolved = p.resolved[:p.token_start] + paired
        p.excluded_tokens.clear()
        p.token_warnings = []
        self.save_selections()
        self.store.save(p)
        return p

    def add_token(self, p, name, back, quantity):
        if p.kind == "custom_tokens":
            raise ValueError("Sube las imágenes de la ficha personalizada.")
        if not name.strip() or not 1 <= int(quantity) <= 999:
            raise ValueError("Ficha o cantidad no válida.")
        card = DeckCard(name=name.strip(), back_name=back.strip() or name.strip(), quantity=int(quantity))
        p.resolved.append(self.resolve_with_bank(p.id, ResolvedCard(card=card), True))
        self.store.save(p)
        self.save_selections()
        self.cleanup_bank()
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
            self.remember_languages(name, [ArtOption.model_validate(a) for a in self.catalog.get(name, [])])
            options = self.strategy.list_art_options(name)
            self.remember_languages(name, options)
            self.save_languages()
            options = sorted(options, key=self.option_dpi, reverse=True)
            self.catalog[name] = [a.model_dump(mode="json") for a in options]
            tmp = self.catalog_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.catalog, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.catalog_path)
        return [option for a in self.catalog[name] if readable_option(option := ArtOption.model_validate(a))]

    def scan_batch(self, p, indexes, fresh=False, best=False, reset=False, max_candidates=None):
        """Fetch artwork catalogs for a group, then apply upgrades in one write.

        The expensive metadata queries and image downloads overlap. Only the
        main thread changes persistent catalogs, projects or the name bank.
        """
        if p.kind == "custom_tokens":
            return {"scanned": 0, "errors": []}
        indexes = list(dict.fromkeys(indexes))
        if len(indexes) > 100:
            raise ValueError("Máximo 100 referencias por lote.")
        for i in indexes:
            self.index(p, i)
        start = time.monotonic()
        names = {}
        # Gallery searches already ignore edition annotations, so reuse a
        # discovered gallery from another printing instead of requesting it again.
        known = {card_name(n).casefold(): data for n, data in self.catalog.items()}
        copied = False
        for i in indexes:
            card = p.resolved[i].card
            for name in (self.lookup_name(card), self.lookup_name(card, "back") if card.back_name else None):
                if name and not custom_token_name(name) and (fresh or name not in self.catalog):
                    k = card_name(name).casefold()
                    if not fresh and k in known:
                        self.catalog[name] = known[k]
                        copied = True
                    else:
                        names.setdefault(k, []).append(name)
        errors = []
        if names:
            if reset:
                resetter = getattr(self.strategy, "reset_art_search", None)
                if resetter:
                    resetter()
            prefetch = getattr(self.strategy, "prefetch_art_catalog", None)
            lookups = [refs[0] for refs in names.values()]
            if prefetch:
                prefetch(lookups)
            def fetch(name):
                try:
                    options = self.strategy.list_art_options(name)
                    return sorted(options, key=self.option_dpi, reverse=True), None
                except Exception as exc:
                    logging.exception("Artwork search failed for %s", name)
                    return None, str(exc)
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for refs, (options, error) in zip(names.values(), pool.map(fetch, lookups)):
                    if error is not None:
                        errors.append(f"{refs[0]}: {error}")
                    else:
                        data = [a.model_dump(mode="json") for a in options]
                        for name in refs:
                            self.remember_languages(name, [ArtOption.model_validate(a) for a in self.catalog.get(name, [])])
                            self.remember_languages(name, options)
                            self.catalog[name] = data
        if names or copied:
            self.save_languages()
            tmp = self.catalog_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.catalog, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.catalog_path)

        # Batch the highest advertised-DPI candidate for each ordinary card.
        # Compare actual pixels before publishing; manual choices remain locked.
        candidates = {}
        if best:
            for i in indexes:
                item = p.resolved[i]
                card = item.card
                k = name_key(card.name)
                choice = self.recovery_choice(card.name)
                if i >= p.token_start or card.requires_back or card.back_name or choice.get("manual") or (card.art or "").startswith("file:"):
                    continue
                if self.valid(item.front_path) or self.valid(choice.get("path")):
                    continue  # no automatic replacement of any stored image
                dpi = 0
                options = [ArtOption.model_validate(v) for v in self.catalog.get(self.lookup_name(card), [])]
                options.sort(key=lambda o: style_rank(o, self.art_style), reverse=True)
                eligible = [o.value for o in options if readable_option(o) and self.option_dpi(o) > dpi
                            and (o.value != card.art or not self.valid(item.front_path))]
                if eligible:
                    candidates.setdefault(k, (i, dpi, card, eligible[:max_candidates]))

        if candidates:
            previous = self.managed_paths()
            pending = list(candidates.values())
            # Work in rounds so an unavailable or inflated-DPI top result
            # can fall back to the next ranked image, without serializing
            # every other card or overriding a manual selection.
            while pending:
                lookups = [self.lookup_card(card.model_copy(update={"art": arts[0]}))
                           for _, _, card, arts in pending]
                prefetch = getattr(self.strategy, "prefetch_soriano_metadata", None)
                if prefetch:
                    prefetch(lookups)
                results = self.exporter.resolve_images(p.id, lookups, workers=self.workers)
                remaining = []
                for (i, dpi, card, arts), result in zip(pending, results):
                    if (not result.card.requires_back and self.valid(result.front_path)
                            and (estimate_print_dpi(result.front_path) or 0) > dpi):
                        item = result.model_copy(update={"card": self.restore_reference(card, result.card)})
                        self.publish_recovered(p, i, item)
                    elif len(arts) > 1:
                        remaining.append((i, dpi, card, arts[1:]))
                pending = remaining
            self.save_selections()
            self.apply_selections(p)
            self.store.save(p)
            for other in self.store.list():
                if other.id != p.id and self.apply_selections(other):
                    self.store.save(other)
            self.cleanup_bank(previous)
        logging.info("Scanned %d references (%d catalog queries, %d upgrade candidates) in %.2fs",
                     len(indexes), len(names), len(candidates), time.monotonic()-start)
        return {"scanned": len(indexes), "errors": errors}

    def replace_style_batch(self, p, indexes, allow_similar=False):
        """Explicitly replace existing ordinary-card art, never via import.

        Keep the old image unless a matching candidate downloads successfully.
        A preferred contributor is required unless the user permits other
        contributors with the same frame. Physical pairs and uploads are excluded.
        """
        report = {"replaced": 0, "unchanged": 0, "no_match": 0, "failed": 0,
                  "skipped": 0, "errors": []}
        indexes = list(dict.fromkeys(indexes))
        if len(indexes) > 100:
            raise ValueError("Máximo 100 referencias por lote.")
        eligible = {}
        for i in indexes:
            item = self.index(p, i)
            card = item.card
            key = name_key(card.name)
            choice = self.selections.get(key, {})
            if (p.kind != "deck" or i >= p.token_start or card.requires_back or card.back_name
                    or choice.get("back_path") or not self.valid(item.front_path)
                    or (card.art or "").startswith("file:")):
                report["skipped"] += 1
                continue
            if key in eligible:
                continue
            eligible[key] = i
        if not eligible:
            return report
        # Discover missing catalogs without changing images.
        scan = self.scan_batch(p, list(eligible.values()), best=False)
        report["errors"].extend(scan["errors"])
        pending = []
        for key, i in eligible.items():
            item = p.resolved[i]
            card = item.card
            options = [ArtOption.model_validate(v) for v in self.catalog.get(self.lookup_name(card), [])]
            options.sort(key=lambda o: style_rank(o, self.art_style), reverse=True)
            matching = []
            for option in options:
                rank = style_rank(option, self.art_style)
                if rank[:3] != (True, True, True):
                    continue
                if self.art_style.get("source") and not rank[3] and not allow_similar:
                    continue
                # A Scryfall candidate must use the official image rather
                # than silently selecting a same-printing MPC alternative.
                marker = option.value if option.value.startswith(("mpc:", "scryfall:")) else "scryfall:" + option.value
                if marker == card.art or option.value == card.art:
                    if not matching:
                        report["unchanged"] += 1
                    # Never fall back to a worse-ranked image than the current one.
                    break
                if marker not in matching:
                    matching.append(marker)
            if matching:
                pending.append((key, card, matching))
            elif not any(o.value == card.art or "scryfall:" + o.value == card.art
                         for o in options if style_rank(o, self.art_style)[:3] == (True, True, True)
                         and (not self.art_style.get("source") or style_rank(o, self.art_style)[3] or allow_similar)):
                report["no_match"] += 1

        previous = self.managed_paths()
        while pending:
            lookups = [self.lookup_card(card.model_copy(update={"art": arts[0]}))
                       for _, card, arts in pending]
            prefetch = getattr(self.strategy, "prefetch_soriano_metadata", None)
            if prefetch:
                prefetch(lookups)
            # If an explicit MPC document vanished, do not allow its normal
            # Scryfall fallback to masquerade as the preferred style.
            available = getattr(self.strategy, "has_exact_art", None)
            valid_indexes = [j for j, lookup in enumerate(lookups)
                             if not available or available(lookup.art)]
            results = dict(zip(valid_indexes, self.exporter.resolve_images(
                p.id, [lookups[j] for j in valid_indexes], workers=self.workers))) if valid_indexes else {}
            remaining = []
            for j, (key, card, arts) in enumerate(pending):
                result = results.get(j)
                if (result is not None and not result.card.requires_back and not result.card.back_name
                        and result.card.art == arts[0] and self.valid(result.front_path)):
                    try:
                        item = result.model_copy(update={"card": self.restore_reference(card, result.card)})
                        self.publish(item, False, manual=True, replace=True)
                        if self.selections.get(key, {}).get("art") != arts[0]:
                            raise ValueError("No se pudo actualizar el banco.")
                        report["replaced"] += 1
                        continue
                    except (OSError, ValueError) as exc:
                        report["errors"].append(f"{card.name}: {exc}")
                if len(arts) > 1:
                    remaining.append((key, card, arts[1:]))
                else:
                    report["failed"] += 1
                    report["errors"].append(f"{card.name}: no se pudo descargar un arte compatible; se conserva el anterior.")
            pending = remaining
        if report["replaced"]:
            self.save_selections()
            for other in self.store.list():
                if self.apply_selections(other):
                    self.store.save(other)
        self.cleanup_bank(previous)
        return report

    def scan_card(self, p, i, fresh=False, best=False):
        if p.kind == "custom_tokens":
            return p
        item = self.index(p, i)
        card = item.card
        options = [] if custom_token_name(card.name) else self.lookup_arts(self.lookup_name(card), fresh)
        # Discover both faces of paired ordinary tokens, too.
        if card.back_name and not card.requires_back and not custom_token_name(card.back_name):
            self.lookup_arts(self.lookup_name(card, "back"), fresh)
        choice = self.recovery_choice(card.name, i >= p.token_start)
        if best and i < p.token_start and not card.requires_back and not choice.get("manual") and not (card.art or "").startswith("file:") and not self.valid(item.front_path) and not self.valid(choice.get("path")):
            current_dpi = estimate_print_dpi(item.front_path) if item.front_path and item.front_path.is_file() else 0
            for option in sorted(options, key=lambda o: style_rank(o, self.art_style), reverse=True):
                if option.value == card.art and self.valid(item.front_path):
                    continue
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
        if i >= p.token_start and custom_token_name(card.name if face == "front" else card.back_name):
            return {"total": 0, "options": []}
        words = query.casefold().split()
        options = [a for a in self.lookup_arts(name, fresh)
                   if all(w in (a.label + " " + a.keywords).casefold() for w in words)]
        if card.requires_back:
            options = [a.model_copy(update={"value": "scryfall:" + a.value}) for a in options
                       if not a.value.startswith(("mpc:", "file:", "scryfall:"))]
        options.sort(key=lambda o: style_rank(o, self.art_style), reverse=True)
        offset = max(0, int(offset))
        return {"total": len(options), "options": [
            dict(a.model_dump(mode="json"), dpi=self.option_dpi(a), language_status=option_language(a)) for a in options[offset:offset+48]]}

    def order(self, ids, progress=None):
        notify = progress or (lambda *args: None)
        notify("Validando cartas y reversos")
        projects = [self.get(pid) for pid in dict.fromkeys(ids)]
        entries = combine_projects(projects)
        # A named bank image may change without changing its path or art marker.
        # Include the bytes in the job identity so an old PDF cannot be reused.
        started = time.monotonic()
        # Version the rendering contract so legacy PDFs are never mistaken for
        # a completed atomic export. Keep content hashes, even for replacements
        # that preserve the filename, size or timestamp.
        digest = hashlib.sha256(b"soriano-stream-v1\0")
        digest.update(json.dumps([p.model_dump(mode="json") for p in projects],
                                 sort_keys=True).encode())
        images = sorted({path for item in entries for path in (item.front_path, item.back_path) if path})
        def hash_image(path):
            with path.open("rb") as source:
                return hashlib.file_digest(source, "sha256").digest()
        notify("Comprobando imágenes y PDF existente", 0, len(images))
        with ThreadPoolExecutor(max_workers=min(4, self.workers)) as pool:
            for i, image_hash in enumerate(pool.map(hash_image, images), 1):
                digest.update(image_hash)
                notify("Comprobando imágenes y PDF existente", i, len(images))
        signature = digest.hexdigest()[:20]
        job = "pedido_" + signature
        path = self.order_dir / job / ("soriano_" + job + ".pdf")
        if path.is_file() and path.stat().st_size >= 11:
            with path.open("rb") as pdf:
                if pdf.read(5) == b"%PDF-":
                    pdf.seek(-6, os.SEEK_END)
                    if pdf.read() == b"%%EOF\n":
                        logging.info("Reusing completed PDF %s (%.2fs)", job, time.monotonic()-started)
                        notify("PDF existente listo", 1, 1)
                        return path
        if progress:
            return self.exporter.render_pdfs(job, entries, progress=progress)[0]
        return self.exporter.render_pdfs(job, entries)[0]

    def order_path(self, job):
        if not re.fullmatch(r"pedido_[a-f0-9]{20}", job):
            raise ValueError("Pedido no válido.")
        path = self.order_dir / job / ("soriano_" + job + ".pdf")
        if not path.is_file():
            path = self.output / "mtg" / job / ("soriano_" + job + ".pdf")
        if not path.is_file():
            raise ValueError("PDF no encontrado.")
        return path
