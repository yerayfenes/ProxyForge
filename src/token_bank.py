"""Persistent reusable custom-token records with account-scoped access."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4


class CustomTokenBank:
    def __init__(self, path, shared):
        self.path = Path(path)
        self.shared = shared

    def _read(self):
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _valid(self, record):
        if not record:
            return False
        for key in ("front_path", "back_path"):
            value = record.get(key)
            if value is None and key == "back_path":
                continue
            if not isinstance(value, str):
                return False
            path = Path(value)
            if path.resolve().parent != self.shared.assets or not path.is_file():
                return False
        return True

    def list(self):
        with self.shared.lock:
            return [record for record in self._read().values() if self._valid(record)]

    def get(self, identifier):
        if not isinstance(identifier, str):
            raise ValueError("Ficha no encontrada.")
        with self.shared.lock:
            record = self._read().get(identifier)
            if not self._valid(record):
                raise ValueError("Ficha no encontrada.")
            return record

    def save_record(self, record):
        if not self._valid(record):
            raise ValueError("Imágenes de la ficha no disponibles.")
        with self.shared.lock:
            records = self._read()
            identifier = record["id"]
            if identifier not in records:
                records[identifier] = record
                temporary = self.path.with_name("." + uuid4().hex + ".tmp")
                try:
                    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
                    temporary.replace(self.path)
                finally:
                    temporary.unlink(missing_ok=True)
            return records[identifier]

    def remember(self, item):
        card = item.card
        if not item.front_path or not item.front_path.is_file():
            return None
        if card.back_name and (not item.back_path or not item.back_path.is_file()):
            return None
        front = self.shared.asset(item.front_path)
        back = self.shared.asset(item.back_path) if item.back_path and item.back_path.is_file() else None
        mode = "same" if back == front else ("custom" if back else "common")
        signature = [card.name, front.name, back.name if back else None]
        identifier = hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
        return self.save_record({"id": identifier, "name": card.name,
                                 "front_path": str(front), "back_path": str(back) if back else None,
                                 "back_mode": mode})
