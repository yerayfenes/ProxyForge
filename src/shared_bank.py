"""Immutable shared artwork variants. Projects only reference chosen assets."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .image_bank import name_key
from PIL import Image
import shutil
from .exporter import estimate_print_dpi
from .models import ArtOption
from .previews import PreviewCache
from .art_style import style_rank, option_language


class SharedBank:
    def __init__(self, directory, preview_dir=None):
        self.directory = Path(directory).resolve()
        self.assets = self.directory / "images"
        self.assets.mkdir(parents=True, exist_ok=True)
        self.index = self.directory / "variants.json"
        self.previews = PreviewCache(preview_dir if preview_dir is not None else self.directory / ".preview-cache")
        self.lock = RLock()
        self.records = json.loads(self.index.read_text(encoding="utf-8")) if self.index.exists() else {}
        self.by_key = {}
        for identifier, record in self.records.items():
            self.by_key.setdefault(record["key"], []).append(identifier)

    def save(self):
        temporary = self.index.with_name("." + uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(self.records, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.index)
        finally:
            temporary.unlink(missing_ok=True)

    def asset(self, source, name=None):
        """One immutable blob per exact file content, regardless of card/user.

        Old name-based assets remain valid. Preserve the actual encoded file
        (including JPEG/PNG color metadata), rather than expanding JPEG to PNG.
        """
        source = Path(source).resolve()
        with self.lock:
            if source.parent == self.assets:
                return source
            with source.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            with Image.open(source) as image:
                extension = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(image.format)
            if extension is None:
                raise ValueError("Formato de imagen no compatible.")
            target = self.assets / (digest + extension)
            if target.is_file():
                return target
            # Reuse a matching old name+digest asset only after checking
            # bytes: older entries sometimes converted JPEG into PNG.
            for old in self.assets.glob("* [[]"+digest+"].png"):
                with old.open("rb") as file:
                    if hashlib.file_digest(file, "sha256").hexdigest() == digest:
                        return old
            temporary = self.assets / ("." + uuid4().hex + ".tmp")
            try:
                shutil.copyfile(source, temporary)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
            return target

    def upload(self, raw, extension):
        """Store private upload bytes without registering a public variant."""
        digest = hashlib.sha256(raw).hexdigest()
        with self.lock:
            target = self.assets / (digest + extension)
            if target.is_file():
                return target
            for old in self.assets.glob("* [[]"+digest+"].png"):
                with old.open("rb") as file:
                    if hashlib.file_digest(file, "sha256").hexdigest() == digest:
                        return old
            temporary = self.assets / ("." + uuid4().hex + ".tmp")
            try:
                temporary.write_bytes(raw)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
            return target

    def add(self, name, token, art, front, back=None, alias=None, option=None, manual=False):
        key = name_key(name, token)
        with self.lock:
            front = Path(front)
            back = Path(back) if back else None
            # Reuse an existing record without rehashing an immutable asset.
            for identifier in self.by_key.get(key, []):
                record = self.records[identifier]
                if (record.get("art") == art and record.get("search_name") == alias
                        and Path(record["path"]) == front
                        and (Path(record["back_path"]) if record.get("back_path") else None) == back):
                    if option and not record.get("option"):
                        record["option"] = option.model_dump(mode="json")
                        record["language_status"] = option_language(option)
                        self.save()
                    return record
            target = self.asset(front, name)
            reverse = self.asset(back, name + " - back") if back else None
            signature = [key, art, alias, target.name, reverse.name if reverse else None]
            identifier = hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
            if identifier not in self.records:
                record = {"id": identifier, "key": key, "name": name, "art": art,
                          "path": str(target), "search_name": alias, "manual": manual,
                          "dpi": estimate_print_dpi(target) or 0}
                if reverse:
                    record["back_path"] = str(reverse)
                if option:
                    record["option"] = option.model_dump(mode="json")
                    record["language_status"] = option_language(option)
                self.records[identifier] = record
                self.by_key.setdefault(key, []).append(identifier)
                self.save()
            elif option and not self.records[identifier].get("option"):
                self.records[identifier]["option"] = option.model_dump(mode="json")
                self.records[identifier]["language_status"] = option_language(option)
                self.save()
            return self.records[identifier]

    @staticmethod
    def valid(record):
        return bool(record and Path(record["path"]).is_file() and
                    (not record.get("back_path") or Path(record["back_path"]).is_file()))

    def variants(self, name, token=False, pair=False, paired=False):
        key = name_key(name, token)
        with self.lock:
            keys = [key]
            if not token and not paired and " // " not in key:
                keys.extend(k for k in self.by_key if k.startswith(key + " // "))
            result = [self.records[i] for k in keys for i in self.by_key.get(k, [])]
            return [r for r in result if self.valid(r)
                    and (not pair or r.get("back_path"))
                    and (not paired or not r.get("back_path"))]

    @staticmethod
    def option(record):
        data = record.get("option")
        if data:
            return ArtOption.model_validate(data)
        return ArtOption(value=record.get("art") or "", label=f"Bank · {record.get('dpi', 0)} DPI",
                         image_url="", keywords="", source="")

    def ranked(self, records, preference):
        return sorted(records, key=lambda r: (style_rank(self.option(r), preference), r.get("dpi", 0)), reverse=True)

    def get(self, identifier):
        with self.lock:
            record = self.records.get(identifier)
            if not self.valid(record):
                raise ValueError("Arte compartido no encontrado.")
            return record
