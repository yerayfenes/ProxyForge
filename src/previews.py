"""Persistent, bounded-by-image-count cache for UI-only thumbnails and metadata."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

from PIL import Image

from .padding import measure_padding

VERSION = "1"


class PreviewCache:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.locks = [Lock() for _ in range(32)]

    def _identity(self, path):
        stat = path.stat()
        key = hashlib.sha256(os.fsencode(path.absolute())).hexdigest()
        stamp = [VERSION, stat.st_mtime_ns, stat.st_size]
        return key, stamp

    @staticmethod
    def _write(path, data):
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        try:
            temporary.write_bytes(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _jpeg(image):
        image.thumbnail((380, 530))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=88)
        return buffer.getvalue()

    def _load(self, path, trimmed=True):
        path = Path(path)
        key, stamp = self._identity(path)
        metadata = self.directory / (key + ".json")
        preview = self.directory / (key + ("-trim.jpg" if trimmed else "-raw.jpg"))
        with self.locks[int(key[:4], 16) % len(self.locks)]:
            try:
                info = json.loads(metadata.read_text(encoding="utf-8"))
                if info["stamp"] == stamp:
                    return info, preview.read_bytes()
            except (OSError, ValueError, KeyError):
                pass
            # One PNG decode supplies both the border analysis and thumbnail.
            # Do not change the source or the PDF rendering pipeline.
            with Image.open(path) as source:
                w, h = source.size
                px_per_mm = (h-w)/25
                bleed = (w/px_per_mm-63)/2 if px_per_mm > 0 else 0
                from .exporter import SOURCE_BLEED_RANGE_MM
                low, high = SOURCE_BLEED_RANGE_MM
                if not low <= bleed <= high:
                    bleed = 0.0
                padding = measure_padding(source, bleed)
                info = {"stamp": stamp, "dpi": round(w*25.4/(63+2*bleed)),
                        "padding": {"zoom": round(padding.zoom, 4),
                                    "borders_mm": [round(x, 2) for x in padding.borders_mm]}}
                # Generate both views from the same decoded image. Fixed
                # filenames replace old versions rather than accumulating.
                raw = self._jpeg(source.copy())
                fw = 63 / ((63+2*bleed)*padding.zoom)
                fh = 88 / ((88+2*bleed)*padding.zoom)
                crop = source.crop((round(w*(1-fw)/2), round(h*(1-fh)/2),
                                    round(w*(1+fw)/2), round(h*(1+fh)/2)))
                cropped = self._jpeg(crop)
            self._write(self.directory / (key + "-raw.jpg"), raw)
            self._write(self.directory / (key + "-trim.jpg"), cropped)
            self._write(metadata, json.dumps(info).encode())
            return info, cropped if trimmed else raw

    def info(self, path):
        if not path:
            return None
        try:
            return self._load(path)[0]
        except (OSError, ValueError):
            return None

    def jpeg(self, path, trimmed=False):
        if not path:
            raise ValueError("Imagen no encontrada.")
        return self._load(path, trimmed)[1]
