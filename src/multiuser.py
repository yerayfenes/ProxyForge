"""Per-user project libraries backed by a shared immutable image collection."""
from __future__ import annotations

import json
import shutil
import hashlib
import os
from uuid import uuid4
from pathlib import Path
from threading import RLock

from .accounts import Accounts, username_key
from .art_style import style_rank, option_language
from .image_bank import name_key, card_name
from .models import ArtOption, DeckCard, ResolvedCard
from .projects import Project, ProjectStore
from .shared_bank import SharedBank
from .soriano import Soriano
from .tokens import custom_token_name
from .token_bank import CustomTokenBank
from .strategies.local import LocalStrategy


class MultiUserSoriano(Soriano):
    independent_art = True

    def __init__(self, root, bank, strategy=None, bulk_dir=None):
        self.shared = bank
        self.request_lock = RLock()
        self.upload_index = Path(root) / "output" / "uploads.json"
        self.uploads = json.loads(self.upload_index.read_text(encoding="utf-8")) if self.upload_index.is_file() else {}
        super().__init__(root, strategy, bulk_dir=bulk_dir)
        self.private_tokens = CustomTokenBank(self.output / "custom_tokens.json", self.shared)
        self.public_tokens = CustomTokenBank(self.shared.directory / "custom_tokens.json", self.shared)

    def preview_cache(self):
        return self.shared.previews

    def default_image_path(self):
        return self.shared.directory / "soriano-playtest-back.png"

    def backs(self):
        names = set(super().backs())
        names.add(self.default.name)
        names.update(name for name, path in self.uploads.items() if Path(path).is_file())
        return sorted(names)

    def image_path(self, name):
        if not isinstance(name, str) or Path(name).name != name or name in (".", "..") or "\\" in name:
            raise ValueError("Imagen local no válida.")
        if name in self.uploads:
            path = Path(self.uploads[name])
            if path.resolve().parent != self.shared.assets:
                raise ValueError("Referencia de imagen no válida.")
            return path
        if name == self.default.name:
            return self.default
        return super().image_path(name)

    def common_back_name(self, path):
        if path == self.default:
            return self.default.name
        for name, target in self.uploads.items():
            if Path(target) == path:
                return name
        return super().common_back_name(path)

    def save_uploads(self):
        tmp = self.upload_index.with_name("." + uuid4().hex + ".tmp")
        try:
            tmp.write_text(json.dumps(self.uploads, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.upload_index)
        finally:
            tmp.unlink(missing_ok=True)

    def register_upload(self, name, path):
        if name in self.uploads and Path(self.uploads[name]) != path:
            raise ValueError("Ya existe una imagen diferente con este nombre.")
        if self.uploads.get(name) != str(path):
            self.uploads[name] = str(path)
            self.save_uploads()
        return name

    def store_upload(self, name, raw):
        path = self.shared.upload(raw, Path(name).suffix)
        if name in self.uploads and Path(self.uploads[name]) != path:
            name = "custom-" + hashlib.sha256(raw).hexdigest() + Path(name).suffix
        return self.register_upload(name, path)

    def upload_face(self, marker, card):
        return self.shared.asset(self.image_path(marker[5:]))

    def custom_face(self, encoded):
        name = self.save_image(encoded)
        return "file:" + name, self.image_path(name)

    def local_strategy(self):
        # The blob directory is never used as a browsable local directory.
        # Only the owning account's aliases and private legacy files resolve.
        owner = self
        class PrivateLocalStrategy(LocalStrategy):
            def _resolve_local_file(self, name):
                return owner.image_path(name) if name in owner.backs() else None
        return PrivateLocalStrategy(str(self.images))

    def migrate_name_bank(self):
        # The old single-user migration overwrites named artwork and is
        # deliberately not run on immutable shared assets.
        pass

    def cleanup_bank(self, previous=()):
        # Reclaim transient downloads only after published assets and project
        # references are saved. Never delete shared assets or original uploads.
        live = self.managed_paths()
        for path in self.downloads.glob("*.png"):
            if path.resolve() not in live:
                path.unlink(missing_ok=True)

    def bank_record(self, name, token=False, pair=False, paired=False):
        key, record = super().bank_record(name, token, pair, paired)
        if self.shared.valid(record) and self.record_language(record) not in ("foreign", "textless"):
            return key, record
        variants = [r for r in self.shared.variants(name, token, pair, paired)
                    if self.record_language(r) not in ("foreign", "textless")]
        if not variants:
            return key, None
        # Existing personal selection first, then preferred available version.
        best = self.shared.ranked(variants, self.art_style)[0]
        return best["key"], best

    def apply_item(self, item, token=False):
        if not self.preferences["sync_art_across_projects"]:
            return item
        # Existing artwork belongs to this project, not to the current
        # personal preference or another user's selection.
        updated = super().apply_item(item, token)
        original = item.card
        if original.requires_back:
            if self.valid(item.front_path) and self.valid(item.back_path):
                return item
            if (self.valid(item.front_path) or self.valid(item.back_path)) and (
                    updated.card.art != original.art or updated.card.name != original.name):
                return item
            return updated
        if self.valid(item.front_path):
            if updated.card.requires_back:
                return item
            updated = updated.model_copy(update={"front_path": item.front_path,
                "card": updated.card.model_copy(update={"art": original.art, "search_name": original.search_name})})
        if original.back_name and self.valid(item.back_path):
            updated = updated.model_copy(update={"back_path": item.back_path,
                "card": updated.card.model_copy(update={"back_art": original.back_art,
                                                       "back_search_name": original.back_search_name})})
        return updated

    def _metadata(self, name, art):
        normalized = (art or "").removeprefix("scryfall:")
        for data in self.catalog.get(name, []):
            option = ArtOption.model_validate(data)
            if option.value.removeprefix("scryfall:") == normalized:
                return option
        # Preferred imports populate the strategy's metadata cache even
        # before the user opens a gallery. No new HTTP requests are needed.
        if (art or "").startswith("mpc:"):
            from .strategies.mtg import _mpc_art_option
            cached = getattr(self.strategy, "_mpc_card_cache", {})
            data = cached.get(art[4:])
            if isinstance(data, dict):
                return _mpc_art_option(data)
        if normalized and ":" in normalized and not normalized.startswith(("mpc:", "file:")):
            from .strategies.mtg import _art_option
            edition, collector = normalized.split(":", 1)
            for data in getattr(self.strategy, "_card_cache", {}).values():
                if isinstance(data, dict) and data.get("set") == edition and str(data.get("collector_number")) == collector:
                    return _art_option(data)
        return None

    def publish(self, item, token=False, face="front", manual=False, replace=False):
        card = item.card
        if card.requires_back:
            if not self.valid(item.front_path) or not self.valid(item.back_path):
                return None
            name, art, front, back, alias = card.name, card.art, item.front_path, item.back_path, card.search_name
        elif face == "back":
            name, art, front, back, alias = card.back_name, card.back_art, item.back_path, None, card.back_search_name
        else:
            name, art, front, back, alias = card.name, card.art, item.front_path, None, card.search_name
        if not name or not self.valid(front):
            return None
        record = self.shared.add(name, token, art, front, back, alias,
                                 self._metadata(alias or name, art), manual)
        key = record["key"]
        if replace or not self.shared.valid(self.selections.get(key)):
            self.selections[key] = record
        return record

    @staticmethod
    def _use(item, record, face):
        card = item.card
        if record.get("back_path"):
            return item.model_copy(update={"front_path": Path(record["path"]), "back_path": Path(record["back_path"]),
                "card": card.model_copy(update={"art": record.get("art"), "search_name": record.get("search_name"),
                    "requires_back": True, "front_only": False, "back_name": None, "back_art": None,
                    "back_search_name": None})})
        if face == "back":
            return item.model_copy(update={"back_path": Path(record["path"]),
                "card": card.model_copy(update={"back_art": record.get("art"),
                                                "back_search_name": record.get("search_name")})})
        return item.model_copy(update={"front_path": Path(record["path"]),
            "card": card.model_copy(update={"art": record.get("art"), "search_name": record.get("search_name")})})

    def _share_item(self, item, token):
        for face in ("front", "back") if item.card.back_name and not item.card.requires_back else ("front",):
            record = self.publish(item, token, face)
            if record:
                item = self._use(item, record, face)
        return item

    def resolve_with_bank(self, pid, item, token=False, resolver=None):
        result = super().resolve_with_bank(pid, item, token, resolver)
        return self._share_item(result, token)

    def recovery_choice(self, name, token=False):
        return super().recovery_choice(name, token) if self.preferences["sync_art_across_projects"] else {}

    def publish_recovered(self, p, i, item):
        record = self.publish(item, False, manual=False, replace=True)
        if record:
            self._apply_record(p, i, "front", record)

    def sync_across_projects(self, p, record):
        """Apply an explicit choice to matching faces in this account only.

        Never rewrite another user's files, private custom-token projects,
        or mix single-faced artwork with an official two-faced printing.
        """
        if not self.preferences["sync_art_across_projects"]:
            return
        if self.record_language(record) in ("foreign", "textless"):
            return
        pair = bool(record.get("back_path"))
        for project in [p, *[other for other in self.store.list() if other.id != p.id]]:
            if project.kind == "custom_tokens":
                continue
            changed = False
            for i, item in enumerate(project.resolved):
                token = i >= project.token_start
                card = item.card
                if pair != bool(card.requires_back):
                    continue
                updated = item
                if name_key(card.name, token) == record["key"]:
                    updated = self._use(updated, record, "front")
                if not pair and card.back_name and name_key(card.back_name, token) == record["key"]:
                    updated = self._use(updated, record, "back")
                if updated != item:
                    project.resolved[i] = updated
                    changed = True
            if changed and project.id != p.id:
                self.store.save(project)

    def sync_selection(self, p, item, face, manual=True):
        if p.kind == "custom_tokens":
            self.store.save(p)
            return
        i = next(i for i, current in enumerate(p.resolved) if current is item or current == item)
        record = self.publish(item, i >= p.token_start, face, manual, replace=True)
        if record:
            self._apply_record(p, i, face, record)
            if manual:
                self.sync_across_projects(p, record)
        self.save_selections()
        self.store.save(p)
        self.cleanup_bank()

    def _apply_record(self, p, i, face, record):
        item = self.index(p, i)
        p.resolved[i] = self._use(item, record, face)
        # Paired token fronts/backs in this deck represent the same named
        # token identity. Keep both appearances consistent, not other decks.
        if i >= p.token_start and not record.get("back_path"):
            for j in range(p.token_start, len(p.resolved)):
                current = p.resolved[j]
                if current.card.requires_back:
                    continue
                if name_key(current.card.name, True) == record["key"]:
                    current = self._use(current, record, "front")
                if current.card.back_name and name_key(current.card.back_name, True) == record["key"]:
                    current = self._use(current, record, "back")
                p.resolved[j] = current

    def remember_custom_token(self, item):
        return self.private_tokens.remember(item)

    def add_custom_token(self, p, data):
        p = super().add_custom_token(p, data)
        record = self.remember_custom_token(p.resolved[-1])
        if p.kind == "deck" and record:
            self.public_tokens.save_record(record)
        return p

    def change_custom_token(self, p, i, data):
        self.remember_custom_token(self.index(p, i))
        p = super().change_custom_token(p, i, data)
        record = self.remember_custom_token(self.index(p, i))
        if p.kind == "deck" and record:
            self.public_tokens.save_record(record)
        return p

    def discover_private_tokens(self):
        # Backfill existing projects (including archived ones) without sharing.
        archived = self.output / "deleted-projects"
        for project in self.store.list() + ProjectStore(archived).list():
            for i, item in enumerate(project.resolved):
                if project.kind == "custom_tokens" or (i >= project.token_start and custom_token_name(item.card.name)):
                    self.remember_custom_token(item)

    def token_bank_options(self):
        self.discover_private_tokens()
        result = []
        for scope, bank in (("private", self.private_tokens), ("shared", self.public_tokens)):
            for record in bank.list():
                base = "/api/custom-token-bank/" + scope + "/" + record["id"]
                result.append({"id": record["id"], "name": record["name"],
                               "scope": scope, "back_mode": record["back_mode"],
                               "front_url": base + "/front",
                               "back_url": base + "/back" if record.get("back_path") else None})
        return sorted(result, key=lambda r: (r["name"].casefold(), r["scope"]))

    def token_bank_record(self, scope, identifier):
        if scope == "private":
            return self.private_tokens.get(identifier)
        if scope == "shared":
            return self.public_tokens.get(identifier)
        raise ValueError("Banco de fichas no válido.")

    def token_bank_image(self, scope, identifier, face):
        record = self.token_bank_record(scope, identifier)
        if face not in ("front", "back") or not record.get(face + "_path"):
            raise ValueError("Cara no disponible.")
        return Path(record[face + "_path"])

    def share_bank_token(self, identifier):
        record = self.private_tokens.get(identifier)
        return self.public_tokens.save_record(record)

    def share_project_token(self, p, index):
        index = int(index)
        item = self.index(p, index)
        if p.kind != "custom_tokens" and (index < p.token_start or not custom_token_name(item.card.name)):
            raise ValueError("Selecciona una ficha personalizada.")
        record = self.remember_custom_token(item)
        if not record:
            raise ValueError("La ficha no tiene todas sus imágenes.")
        return self.share_bank_token(record["id"])

    def add_bank_token(self, p, data):
        record = self.token_bank_record(data.get("scope"), data.get("id"))
        qty = int(data.get("quantity", 1))
        if not 1 <= qty <= 999:
            raise ValueError("Cantidad no válida.")
        if p.kind != "custom_tokens" and data.get("scope") == "private":
            if data.get("confirm") is not True:
                raise ValueError("Confirma que las imágenes se compartirán.")
            self.public_tokens.save_record(record)
        name = record["name"]
        if p.kind != "custom_tokens" and not custom_token_name(name):
            name = "custom: " + name
        front = Path(record["front_path"])
        back = Path(record["back_path"]) if record.get("back_path") else None
        art = "file:" + self.register_upload("bank-" + front.name, front)
        back_art = "file:" + self.register_upload("bank-" + back.name, back) if back else None
        back_name = name if back == front else (name + " · reverso" if back else None)
        item = ResolvedCard(card=DeckCard(name=name, quantity=qty, art=art, custom_token_upload=True,
                            back_name=back_name, back_art=back_art),
                            front_path=front, back_path=back)
        p.resolved.append(item)
        self.remember_custom_token(item)
        if p.kind != "custom_tokens":
            self.publish(item, True, "front")
            if back:
                self.publish(item, True, "back")
            self.save_selections()
        self.store.save(p)
        return p

    def shared_options(self, p, i, face="front"):
        if face not in ("front", "back"):
            raise ValueError("Cara no válida.")
        card = self.index(p, i).card
        if p.kind == "custom_tokens" or (card.requires_back and face == "back"):
            return []
        name = card.name if face == "front" else card.back_name
        if not name:
            return []
        records = self.shared.variants(name, i >= p.token_start, card.requires_back,
                                       face == "back" or bool(card.back_name))
        return self.shared.ranked([r for r in records if self.record_language(r) not in ("foreign", "textless")], self.art_style)

    def public_options(self, p, i, face="front"):
        result = []
        for record in self.shared_options(p, i, face):
            option = self.shared.option(record)
            result.append({"id": record["id"], "label": option.label, "source": option.source,
                           "dpi": record["dpi"], "pair": bool(record.get("back_path")),
                           "language_status": self.record_language(record),
                           "image_url": "/api/shared-art/" + record["id"]})
        return result

    def select_shared(self, p, i, face, identifier, sync=True):
        record = next((r for r in self.shared_options(p, i, face) if r["id"] == identifier), None)
        if record is None:
            raise ValueError("El arte no corresponde a esta carta o cara.")
        self._apply_record(p, i, face, record)
        self.selections[record["key"]] = record
        if sync:
            self.sync_across_projects(p, record)
        self.save_selections()
        self.store.save(p)
        return p

    def art_language(self, name, art):
        status = super().art_language(name, art)
        if status != "unknown" or not name or not art:
            return status
        # Shared metadata from another user is useful even if this account
        # has not opened the remote gallery yet.
        for record in self.shared.variants(name, False) + self.shared.variants(name, True):
            if (record.get("art") or "").removeprefix("scryfall:") == art.removeprefix("scryfall:"):
                status = record.get("language_status") or option_language(self.shared.option(record))
                if status != "unknown":
                    return status
        return "unknown"

    def review_languages(self, p, indexes):
        report = super().review_languages(p, indexes)
        # Propagate metadata findings, not project changes, to the collective bank.
        changed = False
        with self.shared.lock:
            for i in indexes:
                item = self.index(p, i)
                for face in ("front", "back") if item.card.back_name and not item.card.requires_back else ("front",):
                    name = item.card.name if face == "front" else item.card.back_name
                    art = item.card.art if face == "front" else item.card.back_art
                    path = item.front_path if face == "front" else item.back_path
                    status = super().art_language(self.lookup_name(item.card, face), art)
                    if status == "unknown" or not path:
                        continue
                    for record in self.shared.variants(name, i >= p.token_start):
                        if record.get("art") == art and Path(record["path"]) == path and record.get("language_status") != status:
                            record["language_status"] = status
                            changed = True
            if changed:
                self.shared.save()
        return report

    def change_card(self, p, i, data):
        if "shared_art" in data:
            return self.select_shared(p, i, data.get("face", "front"), data["shared_art"],
                                      sync=not data.get("automatic", False))
        if "art" in data:
            face = data.get("face", "front")
            marker = data["art"]
            for record in self.shared_options(p, i, face):
                if isinstance(marker, str) and marker and not marker.startswith("file:") and (record.get("art") or "").removeprefix("scryfall:") == marker.removeprefix("scryfall:"):
                    return self.select_shared(p, i, face, record["id"],
                                              sync=not data.get("automatic", False))
        return super().change_card(p, i, data)

    def replace_token_list(self, p, text):
        # Preserve the variants this specific deck already selected when
        # quantities are changed or its front/back pairings are rebuilt.
        previous = {}
        for item in p.resolved[p.token_start:]:
            for face in ("front", "back") if item.card.back_name and not item.card.requires_back else ("front",):
                record = self.publish(item, True, face)
                if record:
                    previous[record["key"]] = record
        p = super().replace_token_list(p, text)
        for i in range(p.token_start, len(p.resolved)):
            item = p.resolved[i]
            key = name_key(item.card.name, True)
            if key in previous:
                self._apply_record(p, i, "front", previous[key])
            item = p.resolved[i]
            if item.card.back_name and not item.card.requires_back:
                key = name_key(item.card.back_name, True)
                if key in previous:
                    self._apply_record(p, i, "back", previous[key])
        self.store.save(p)
        self.cleanup_bank()
        return p

    def replace_style_batch(self, p, indexes, allow_similar=False):
        report = {"replaced": 0, "unchanged": 0, "no_match": 0, "failed": 0, "skipped": 0, "errors": []}
        indexes = list(dict.fromkeys(indexes))
        if len(indexes) > 100:
            raise ValueError("Máximo 100 referencias por lote.")
        eligible = []
        for i in indexes:
            item = self.index(p, i)
            card = item.card
            if (p.kind != "deck" or i >= p.token_start or card.requires_back or card.back_name
                    or not self.valid(item.front_path) or (card.art or "").startswith("file:")):
                report["skipped"] += 1
            else:
                eligible.append(i)
        def matches(option):
            rank = style_rank(option, self.art_style)
            return rank[:3] == (True, True, True) and (
                not self.art_style.get("source") or rank[3] or allow_similar)
        # Prefer matching cached art, even offline. Only fetch galleries for
        # cards without a compatible shared version.
        unresolved = []
        for i in eligible:
            options = [r for r in self.shared_options(p, i) if r.get("option")
                       and matches(self.shared.option(r))]
            if options:
                record = options[0]
                if Path(record["path"]) == p.resolved[i].front_path:
                    report["unchanged"] += 1
                else:
                    self.select_shared(p, i, "front", record["id"], sync=False)
                    report["replaced"] += 1
            else:
                unresolved.append(i)
        if unresolved:
            scan = self.scan_batch(p, unresolved, best=False)
            report["errors"].extend(scan["errors"])
        for i in unresolved:
            card = p.resolved[i].card
            options = [ArtOption.model_validate(v) for v in self.catalog.get(self.lookup_name(card), [])]
            options = sorted((o for o in options if matches(o)), key=lambda o: style_rank(o, self.art_style), reverse=True)
            if not options:
                report["no_match"] += 1
                continue
            for option in options:
                marker = option.value if option.value.startswith(("mpc:", "scryfall:")) else "scryfall:" + option.value
                if marker == card.art or option.value == card.art:
                    report["unchanged"] += 1
                    break
                available = getattr(self.strategy, "has_exact_art", None)
                try:
                    if available and not available(marker):
                        continue
                    candidate = self.resolve_entry(p.id, card.model_copy(update={"art": marker}))
                    if candidate.card.requires_back or candidate.card.art != marker or not self.valid(candidate.front_path):
                        continue
                    record = self.publish(candidate, False, manual=True, replace=True)
                    if record:
                        self._apply_record(p, i, "front", record)
                        report["replaced"] += 1
                        break
                except (OSError, ValueError) as exc:
                    report["errors"].append(f"{card.name}: {exc}")
            else:
                report["failed"] += 1
        self.save_selections()
        self.store.save(p)
        self.cleanup_bank()
        return report


class UserLibrary:
    def __init__(self, root, strategy_factory=None):
        self.root = Path(root).resolve()
        self.accounts = Accounts(self.root / "output" / "accounts.sqlite3")
        bulk = os.environ.get("PROXYFORGE_BULK_DIR")
        self.bulk_dir = Path(bulk).resolve() if bulk else None
        self.bank = SharedBank(self.root / "output" / "shared-art",
                               preview_dir=self.bulk_dir / "previews" if self.bulk_dir else None)
        self.users = {}
        self.lock = RLock()
        self.strategy_factory = strategy_factory
        self.workers = 8

    def get(self, name):
        name = username_key(name)
        if not self.accounts.exists(name):
            raise ValueError("Usuario no encontrado.")
        with self.lock:
            if name not in self.users:
                strategy = self.strategy_factory() if self.strategy_factory else None
                self.users[name] = MultiUserSoriano(self.root / "output" / "users" / name, self.bank, strategy,
                    bulk_dir=self.bulk_dir / "users" / name if self.bulk_dir else None)
            return self.users[name]

    def migrate_if_needed(self, name):
        """Startup-safe legacy migration, to one explicitly chosen owner.

        Run offline. An existing migration marker for ANY account is enough
        to prevent the old library from being copied into a new account.
        """
        name = username_key(name)
        output = self.root / "output"
        markers = sorted((output / "users").glob("*/output/legacy-migrated.json"))
        if markers:
            owners = ", ".join(sorted({p.parent.parent.name for p in markers}))
            return f"Legacy migration already completed for: {owners}. Nothing to do."
        projects = list((output / "projects").glob("*.json"))
        bank = output / "art_bank.json"
        records = json.loads(bank.read_text(encoding="utf-8")) if bank.is_file() else {}
        if not projects and not records:
            return "No legacy projects or artwork bank to migrate."
        if not self.accounts.exists(name):
            raise ValueError("Create the destination account first.")
        # An interrupted older migration may have saved some projects but
        # not its completion marker. Refuse to copy them into another user.
        legacy_ids = {p.name for p in projects}
        for folder in (output / "users").glob("*/output"):
            for collection in ("projects", "deleted-projects"):
                if any(p.name in legacy_ids for p in (folder / collection).glob("*.json")):
                    raise ValueError("An incomplete or unmarked legacy migration exists for "
                                     + folder.parent.name + "; verify the original and copied projects before continuing.")
        self.migrate_legacy(name)
        return f"Legacy library migrated to {name}."

    def migrate_legacy(self, name):
        """Offline, explicit, non-destructive copy of the previous local library."""
        user = self.get(name)
        marker = user.output / "legacy-migrated.json"
        if marker.exists():
            raise ValueError("La biblioteca anterior ya se migró a este usuario.")
        legacy = self.root / "output"
        store = ProjectStore(legacy / "projects")
        projects = store.list()
        if any((user.store.folder / (p.id + ".json")).exists() for p in projects):
            raise ValueError("Ya existen proyectos con esos identificadores; no se sobrescriben.")
        old_images = self.root / "input" / "images"
        if old_images.exists():
            for source in old_images.iterdir():
                if source.is_file() and source.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    user.register_upload(source.name, self.bank.asset(source))
        for file in ("art_catalog.json", "art_style.json"):
            source = legacy / file
            target = user.output / file
            if source.is_file() and not target.exists():
                shutil.copyfile(source, target)
                if file == "art_catalog.json":
                    user.catalog = json.loads(target.read_text(encoding="utf-8"))
        def source_path(path):
            if path is None:
                return None
            path = Path(path)
            if not path.is_absolute():
                return self.root / path
            # Same /app layout in Docker; support copied absolute paths
            # ending with input/output, but never guess an absent image.
            if path.is_file():
                return path
            for part in ("output", "input"):
                if part in path.parts:
                    return self.root.joinpath(*path.parts[path.parts.index(part):])
            return path
        bank_file = legacy / "art_bank.json"
        if bank_file.is_file():
            for key, record in json.loads(bank_file.read_text(encoding="utf-8")).items():
                front, back = source_path(record.get("path")), source_path(record.get("back_path"))
                if not user.valid(front) or (back and not user.valid(back)):
                    continue
                option = user._metadata(record.get("search_name") or record["name"], record.get("art"))
                shared = self.bank.add(record["name"], key.startswith("token:"), record.get("art"),
                                       front, back, record.get("search_name"), option, record.get("manual", False))
                user.selections.setdefault(shared["key"], shared)
        for p in projects:
            common = source_path(p.common_back)
            if user.valid(common):
                dest = self.bank.asset(common)
                user.register_upload(common.name, dest)
                p.common_back = dest
            else:
                p.common_back = user.default
            for i, item in enumerate(p.resolved):
                item = item.model_copy(update={"front_path": source_path(item.front_path),
                                               "back_path": source_path(item.back_path)})
                if p.kind == "custom_tokens":
                    changes = {}
                    for face in ("front_path", "back_path"):
                        source = getattr(item, face)
                        if user.valid(source):
                            changes[face] = self.bank.asset(source)
                    item = item.model_copy(update=changes)
                else:
                    item = user._share_item(item, i >= p.token_start)
                p.resolved[i] = item
            user.store.save(p)
        user.save_selections()
        marker.write_text(json.dumps({"projects": len(projects)}), encoding="utf-8")
