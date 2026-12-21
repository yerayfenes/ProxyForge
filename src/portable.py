"""Portable per-account collections: metadata plus non-recoverable images."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .art_style import validate_style
from .models import DeckCard, ResolvedCard
from .projects import Project
from .tokens import custom_token_name
from .strategies.mtg import _parse_card_reference

log = logging.getLogger(__name__)
RESTORE_BATCH = 64

MAX_UPLOAD = 2 * 1024**3
MAX_EXPANDED = 4 * 1024**3
MAX_IMAGE = 128 * 1024**2
MAX_MANIFEST = 32 * 1024**2
MAX_MEMBERS = 25000
ASSET = re.compile(r"assets/([a-f0-9]{64})\.(png|jpg|webp)")
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def pinned(art):
    return bool(isinstance(art, str) and re.fullmatch(
        r"(?:mpc:[A-Za-z0-9_-]+|scryfall:[A-Za-z0-9]+:[A-Za-z0-9★*._-]+)", art))


def export_collection(app, destination, full=False):
    """Export active projects and personal reusable images, not other accounts."""
    projects = app.store.list()
    uploads = getattr(app, "uploads", {})
    local_paths = {Path(path).resolve() for path in uploads.values()}
    manual_pairs = set()
    records = list(app.selections.values())
    if hasattr(app, "shared"):
        with app.shared.lock:
            records += list(app.shared.records.values())
    for record in records:
        if record.get("manual") and record.get("back_path"):
            manual_pairs.update(Path(record[k]).resolve() for k in ("path", "back_path"))
    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        written = set()
        cache = {}
        total = 0

        def asset(path):
            nonlocal total
            if not path or not Path(path).is_file():
                return None
            path = Path(path).resolve()
            if path in cache:
                return cache[path]
            if path.stat().st_size > MAX_IMAGE:
                raise ValueError("Una imagen supera el límite del paquete portable.")
            with Image.open(path) as image:
                ext = FORMATS.get(image.format)
            if not ext:
                raise ValueError("Formato de imagen no compatible con la exportación.")
            key = "assets/" + digest(path) + "." + ext
            if key not in written:
                total += path.stat().st_size
                if total > MAX_EXPANDED or len(written) >= MAX_MEMBERS - 1:
                    raise ValueError("La colección supera el límite de exportación.")
                archive.write(path, key, compress_type=zipfile.ZIP_STORED)
                written.add(key)
            cache[path] = key
            return key

        exported = []
        for project in projects:
            obj = project.model_dump(mode="json")
            obj["common_back"] = asset(project.common_back)
            if not obj["common_back"]:
                raise ValueError("Falta el reverso común de " + project.name)
            for index, (item, entry) in enumerate(zip(project.resolved, obj["resolved"])):
                card = item.card
                local_pair = card.requires_back and any(
                    path and Path(path).resolve() in local_paths | manual_pairs
                    for path in (item.front_path, item.back_path))
                for face, marker in (("front", card.art), ("back", card.art if card.requires_back else card.back_art)):
                    path = getattr(item, face + "_path")
                    local = path and Path(path).resolve() in local_paths
                    include = (full or index in project.excluded_tokens or project.kind == "custom_tokens"
                               or local_pair or local or not pinned(marker))
                    entry[face + "_path"] = asset(path) if include else None
            exported.append(obj)
        aliases = {name: key for name, path in uploads.items() if (key := asset(path))}
        # Include unused original/legacy uploads from this account as well.
        for path in app.images.iterdir():
            if path.name not in aliases and path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                aliases[path.name] = asset(path)
        private = []
        if hasattr(app, "private_tokens"):
            for record in app.private_tokens.list():
                front, back = asset(record["front_path"]), asset(record.get("back_path"))
                if front:
                    private.append({"name": record["name"], "front": front, "back": back})
        manifest = {"format": "proxyforge-collection", "version": 1, "projects": exported,
                    "style": app.art_style, "preferences": app.preferences,
                    "uploads": aliases, "private_tokens": private}
        encoded = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_MANIFEST or total + len(encoded) > MAX_EXPANDED:
            raise ValueError("El manifiesto supera el límite de exportación.")
        archive.writestr("manifest.json", encoded, compress_type=zipfile.ZIP_DEFLATED)
    if Path(destination).stat().st_size > MAX_UPLOAD:
        raise ValueError("El paquete supera el límite de importación de 2 GiB.")


def _load(archive):
    infos = archive.infolist()
    if (len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_EXPANDED
            or len({i.filename for i in infos}) != len(infos)):
        raise ValueError("Paquete demasiado grande o con entradas duplicadas.")
    assets = set()
    for info in infos:
        if info.flag_bits & 1:
            raise ValueError("No se admiten paquetes cifrados.")
        if info.filename == "manifest.json":
            if info.file_size > MAX_MANIFEST:
                raise ValueError("Manifiesto demasiado grande.")
        elif ASSET.fullmatch(info.filename) and 0 < info.file_size <= MAX_IMAGE:
            assets.add(info.filename)
        else:
            raise ValueError("Entrada no válida en el paquete.")
    try:
        manifest = json.loads(archive.read("manifest.json"))
    except (KeyError, ValueError, UnicodeError) as exc:
        raise ValueError("Manifiesto no válido.") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != "proxyforge-collection" or manifest.get("version") != 1:
        raise ValueError("Formato de colección no compatible.")
    used = set()

    def ref(value, required=False):
        if value is None and not required:
            return
        if not isinstance(value, str) or value not in assets:
            raise ValueError("Referencia de imagen no válida en el paquete.")
        used.add(value)

    projects = []
    raw_projects = manifest.get("projects")
    if not isinstance(raw_projects, list) or len(raw_projects) > 5000:
        raise ValueError("Lista de proyectos no válida.")
    ids = set()
    count = 0
    for raw in raw_projects:
        if not isinstance(raw, dict):
            raise ValueError("Proyecto no válido.")
        ref(raw.get("common_back"), True)
        if not isinstance(raw.get("resolved"), list):
            raise ValueError("Lista de cartas no válida.")
        for entry in raw["resolved"]:
            if not isinstance(entry, dict):
                raise ValueError("Carta no válida.")
            ref(entry.get("front_path"))
            ref(entry.get("back_path"))
        project = Project.model_validate(raw)
        count += len(project.resolved)
        if (project.id in ids or not project.name.strip() or len(project.name) > 200
                or project.token_start > len(project.resolved)
                or (project.kind == "custom_tokens" and project.token_start != 0)
                or any(i < project.token_start or i >= len(project.resolved) for i in project.excluded_tokens)
                or count > 100000):
            raise ValueError("Proyecto no válido o duplicado.")
        for entry in project.resolved:
            card = entry.card
            if (card.tcg not in (None, "mtg") or card.sheet or card.quantity > 999
                    or any(v is not None and (len(v) > 500 or any(ord(c) < 32 for c in v))
                           for v in (card.name, card.art, card.back_name, card.back_art,
                                     card.search_name, card.back_search_name))):
                raise ValueError("Referencia de carta no válida.")
        ids.add(project.id)
        projects.append(project)
    uploads = manifest.get("uploads", {})
    if not isinstance(uploads, dict):
        raise ValueError("Índice de imágenes no válido.")
    for name, value in uploads.items():
        if (not name or len(name) > 240 or Path(name).name != name or "\\" in name
                or name in (".", "..") or any(ord(c) < 32 for c in name)):
            raise ValueError("Nombre de imagen no válido.")
        ref(value, True)
    private = manifest.get("private_tokens", [])
    if not isinstance(private, list):
        raise ValueError("Banco privado no válido.")
    for record in private:
        if not isinstance(record, dict) or not isinstance(record.get("name"), str) or not 1 <= len(record["name"]) <= 200:
            raise ValueError("Ficha privada no válida.")
        ref(record.get("front"), True)
        ref(record.get("back"))
    if used != assets:
        raise ValueError("El paquete contiene imágenes no referenciadas.")
    if not isinstance(manifest.get("style", {}), dict):
        raise ValueError("Estilo no válido.")
    style = validate_style(manifest.get("style", {}))
    preferences = manifest.get("preferences", {})
    if not isinstance(preferences, dict) or any(type(v) is not bool for v in preferences.values()):
        raise ValueError("Preferencias no válidas.")
    return projects, uploads, private, style, preferences, assets


def _restore_assets(app, archive, assets, work):
    result = {}
    for name in sorted(assets):
        match = ASSET.fullmatch(name)
        path = work / Path(name).name
        with archive.open(name) as source, path.open("wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
        if digest(path) != match[1]:
            raise ValueError("Una imagen del paquete no coincide con su SHA-256.")
        try:
            with Image.open(path) as image:
                if FORMATS.get(image.format) != match[2] or image.width * image.height > 100_000_000:
                    raise ValueError("Formato o dimensiones de imagen no válidos.")
                image.verify()
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("Imagen dañada en el paquete.") from exc
    for name in sorted(assets):
        path = work / Path(name).name
        result[name] = app.shared.asset(path)
        path.unlink()
    return result


def _alias(app, path):
    return app.register_upload("portable-" + path.name, path)


def _cached_remote(app, card, token, pair):
    candidates = app.shared.variants(card.name, token, pair=pair, paired=not pair)
    candidates = [r for r in candidates if app.record_language(r) not in ("foreign", "textless")
                  and (not card.art or r.get("art") == card.art)]
    if candidates:
        record = app.shared.ranked(candidates, app.art_style)[0]
        return ResolvedCard(card=card.model_copy(update={"art": record.get("art")}),
                            front_path=Path(record["path"]),
                            back_path=Path(record["back_path"]) if pair else None)
    return None


def _remote_key(card, token, pair):
    return card.model_dump_json(), token, pair


def _prepare_remote(app, project, start, end, assets, notify):
    """Fetch missing pinned faces in bounded batches; never publish from workers.

    Keep exact art and physical-face checks. Local assets, private/excluded
    tokens and existing shared variants never enter the download queue.
    """
    if project.kind == "custom_tokens":
        return {}
    tasks = {}
    def add(card, token, pair=False):
        if not pinned(card.art) or custom_token_name(card.name):
            return
        if _cached_remote(app, card, token, pair) is None:
            tasks.setdefault(_remote_key(card, token, pair), card)

    for i in range(start, end):
        if i in project.excluded_tokens:
            continue
        item = project.resolved[i]
        card, token = item.card, i >= project.token_start
        front = assets.get(item.front_path.as_posix()) if item.front_path else None
        back = assets.get(item.back_path.as_posix()) if item.back_path else None
        if card.requires_back:
            if front is None or back is None:
                add(card, token, True)
        else:
            if front is None:
                add(card.model_copy(update={"back_name": None, "back_art": None,
                                            "back_search_name": None}), token)
            if card.back_name and back is None:
                add(DeckCard(name=card.back_name, search_name=card.back_search_name,
                             quantity=1, art=card.back_art), token)
    if not tasks:
        return {}

    prepared = {}
    try:
        # Prime the provider's metadata cache once per batch, before workers.
        lookups = [app.lookup_card(card) for card in tasks.values()]
        notify("Consultando metadatos de artes exactos", 0, len(tasks))
        prefetch_metadata = getattr(app.strategy, "prefetch_soriano_metadata", None)
        if prefetch_metadata:
            prefetch_metadata(lookups)
        prefetch = getattr(app.strategy, "prefetch", None)
        if prefetch:
            prefetch(lookups)
        exact = getattr(app.strategy, "has_exact_art", None)
        pending = []
        for key, card in tasks.items():
            if exact and not exact(card.art):
                prepared[key] = ResolvedCard(card=card)
            else:
                pending.append((key, card))
        if pending:
            notify("Descargando artes exactos", 0, len(pending))
            results = app.exporter.resolve_images(project.id,
                [app.lookup_card(card) for _, card in pending],
                workers=app.workers,
                on_completed=lambda done, total, card: notify("Descargando artes exactos", done, total))
            if len(results) != len(pending):
                raise ValueError("Número de referencias resueltas inesperado.")
            for (key, card), result in zip(pending, results):
                found = result.model_copy(update={"card": app.restore_reference(card, result.card)})
                pair = key[2]
                prepared[key] = (found if bool(found.card.requires_back) == pair and found.card.art == card.art
                                 else ResolvedCard(card=card))
    except Exception:
        # Keep existing per-card recovery/error reporting if a batch fails.
        # The exporter reuses downloaded files, so completed work is not lost.
        log.exception("Portable image batch failed; using individual recovery")
    return prepared


def _remote(app, project, card, token, pair=False, prepared=None):
    marker = card.art
    if (marker or "").startswith("file:") or custom_token_name(card.name):
        return ResolvedCard(card=card)
    cached = _cached_remote(app, card, token, pair)
    if cached is not None:
        return cached
    if marker and not pinned(marker):
        return ResolvedCard(card=card)
    key = _remote_key(card, token, pair)
    if prepared is not None and key in prepared:
        return prepared[key]
    if marker and getattr(app.strategy, "has_exact_art", None) and not app.strategy.has_exact_art(marker):
        return ResolvedCard(card=card)
    found = app.resolve_entry(project.id, card)
    if bool(found.card.requires_back) != pair or (marker and found.card.art != marker):
        return ResolvedCard(card=card)
    return found


def _restore_item(app, project, item, assets, token, excluded, errors, prepared=None):
    card = item.card
    front = assets.get(item.front_path.as_posix()) if item.front_path else None
    back = assets.get(item.back_path.as_posix()) if item.back_path else None
    edits = {}
    if front and (project.kind == "custom_tokens" or (card.art or "").startswith("file:")):
        edits["art"] = "file:" + _alias(app, front)
    if back and not card.requires_back and (project.kind == "custom_tokens" or (card.back_art or "").startswith("file:")):
        edits["back_art"] = "file:" + _alias(app, back)
    if project.kind != "custom_tokens" and not excluded:
        try:
            if card.requires_back and (front is None or back is None):
                candidate = _remote(app, project, card, token, pair=True, prepared=prepared)
                if candidate.front_path and candidate.back_path:
                    front = front or app.shared.asset(candidate.front_path)
                    back = back or app.shared.asset(candidate.back_path)
                    edits["art"] = candidate.card.art
            elif not card.requires_back:
                if front is None:
                    lookup = card.model_copy(update={"back_name": None, "back_art": None, "back_search_name": None})
                    candidate = _remote(app, project, lookup, token, prepared=prepared)
                    if candidate.front_path:
                        front = app.shared.asset(candidate.front_path)
                        edits["art"] = candidate.card.art
                        if not card.search_name and candidate.card.name == _parse_card_reference(card.name)[0]:
                            edits["name"] = candidate.card.name
                if card.back_name and back is None:
                    lookup = DeckCard(name=card.back_name, search_name=card.back_search_name,
                                      quantity=1, art=card.back_art)
                    candidate = _remote(app, project, lookup, token, prepared=prepared)
                    if candidate.front_path:
                        back = app.shared.asset(candidate.front_path)
                        edits["back_art"] = candidate.card.art
                        if not card.back_search_name and candidate.card.name == _parse_card_reference(card.back_name)[0]:
                            edits["back_name"] = candidate.card.name
        except Exception as exc:
            errors.append(f"{project.name}: {card.name}: {exc}")
    restored = ResolvedCard(card=card.model_copy(update=edits), front_path=front, back_path=back)
    if project.kind == "custom_tokens":
        app.remember_custom_token(restored)
    else:
        restored = app._share_item(restored, token)
    return restored


def import_collection(app, source, restore_settings=True, progress=None):
    if not hasattr(app, "shared"):
        raise ValueError("La importación portable requiere el modo multiusuario.")
    notify = progress or (lambda *args: None)
    report = {"imported": [], "skipped": [], "missing": 0, "errors": []}
    try:
        with zipfile.ZipFile(source) as archive:
            projects, aliases, private, style, preferences, keys = _load(archive)
            notify("Verificando imágenes del paquete", 0, len(keys))
            with TemporaryDirectory(dir=app.transfer_dir) as directory:
                assets = _restore_assets(app, archive, keys, Path(directory))
            for alias, key in aliases.items():
                target = assets[key]
                if alias not in app.backs() and alias != app.default.name:
                    app.register_upload(alias, target)
                else:
                    _alias(app, target)
            for record in private:
                front = assets[record["front"]]
                back = assets[record["back"]] if record.get("back") else None
                app.remember_custom_token(ResolvedCard(card=DeckCard(name=record["name"], quantity=1,
                    back_name=record["name"] if back else None), front_path=front, back_path=back))
            if restore_settings:
                app.set_style_preference(style)
                app.set_preferences({k: v for k, v in preferences.items() if k in app.preferences})
            existing = {p.id for p in app.store.list()}
            existing.update(p.stem for p in (app.output / "deleted-projects").glob("*.json"))
            for number, project in enumerate(projects, 1):
                if project.id in existing:
                    report["skipped"].append(project.name)
                    continue
                common = assets[project.common_back.as_posix()]
                _alias(app, common)
                project.common_back = common
                for start in range(0, len(project.resolved), RESTORE_BATCH):
                    end = min(start + RESTORE_BATCH, len(project.resolved))
                    def batch_progress(stage, done=0, total=0):
                        notify(f"Proyecto {number}/{len(projects)} · {stage}", done, total)
                    prepared = _prepare_remote(app, project, start, end, assets, batch_progress)
                    for i in range(start, end):
                        notify(f"Proyecto {number}/{len(projects)} · {project.name}", i, len(project.resolved))
                        project.resolved[i] = _restore_item(app, project, project.resolved[i], assets,
                            i >= project.token_start, i in project.excluded_tokens, report["errors"], prepared)
                app.store.save(project)
                app.save_selections()
                app.cleanup_bank()
                report["missing"] += len(app.missing_indexes(project))
                report["imported"].append(app.summary(project))
            notify("Importación de colección finalizada", len(projects), len(projects))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError) as exc:
        raise ValueError("Archivo ZIP no válido o dañado.") from exc
    return report
