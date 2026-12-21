"""Temporary, owner-scoped web print orders and explicitly shared projects."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import RLock
import logging
import re
import shutil
import time
from uuid import uuid4

from .accounts import username_key
from .projects import combine_projects

log = logging.getLogger(__name__)
UNDOWNLOADED_SECONDS = 24 * 3600
DELIVERED_SECONDS = 15 * 60
MAX_CARDS = 3600
MAX_FILES = 400
OWNER = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
JOB = re.compile(r"[a-f0-9]{32}")
PART = re.compile(r"part-[0-9]{3}\.pdf")


def split_entries(entries, sheets):
    """Split quantities at complete duplex sheet boundaries, never split a face."""
    if type(sheets) is not int or not 0 <= sheets <= 100:
        raise ValueError("Hojas por PDF: 0 (sin dividir) o entre 1 y 100.")
    total = sum(item.card.quantity for item in entries)
    if not 0 < total <= MAX_CARDS:
        raise ValueError(f"El pedido debe contener entre 1 y {MAX_CARDS} cartas y fichas.")
    capacity = sheets * 9 if sheets else total
    if (total + capacity - 1) // capacity > MAX_FILES:
        raise ValueError("Demasiados archivos en el pedido.")
    batches, current, used = [], [], 0
    for item in entries:
        remaining = item.card.quantity
        while remaining:
            qty = min(remaining, capacity-used)
            current.append(item.model_copy(update={"card": item.card.model_copy(update={"quantity": qty})}))
            remaining -= qty
            used += qty
            if used == capacity:
                batches.append(current)
                current, used = [], 0
    if current:
        batches.append(current)
    return batches


class PrintShares:
    """Only the project owner may grant a named account print access."""
    def __init__(self, library):
        self.library = library
        self.accounts = library.accounts
        with self.accounts.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS print_shares (
                owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
                recipient TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
                project TEXT NOT NULL, PRIMARY KEY(owner, recipient, project))""")

    def change(self, owner, user_app, data):
        recipient = username_key(data.get("recipient"))
        if recipient == owner or not self.accounts.exists(recipient):
            raise ValueError("El destinatario debe ser otra cuenta existente.")
        ids = data.get("ids")
        if not isinstance(ids, list) or not 0 < len(ids) <= 100 or any(
                not isinstance(pid, str) or not JOB.fullmatch(pid) for pid in ids):
            raise ValueError("Selecciona proyectos válidos.")
        grant = data.get("grant")
        if type(grant) is not bool:
            raise ValueError("Indica si quieres conceder o retirar el permiso.")
        if grant:
            for pid in ids:
                user_app.get(pid)
        with self.accounts.connect() as db:
            for pid in set(ids):
                if grant:
                    db.execute("INSERT OR IGNORE INTO print_shares VALUES (?, ?, ?)", (owner, recipient, pid))
                else:
                    db.execute("DELETE FROM print_shares WHERE owner=? AND recipient=? AND project=?",
                               (owner, recipient, pid))
        return self.list(owner)

    def list(self, owner):
        with self.accounts.connect() as db:
            rows = db.execute("SELECT owner, recipient, project FROM print_shares "
                              "WHERE owner=? OR recipient=? ORDER BY owner, recipient, project",
                              (owner, owner)).fetchall()
        incoming, outgoing = [], []
        for source, recipient, pid in rows:
            try:
                user_app = self.library.get(source)
                summary = user_app.summary(user_app.get(pid))
            except (ValueError, OSError):
                continue
            row = dict(summary, owner=source, recipient=recipient)
            (outgoing if source == owner else incoming).append(row)
        return {"incoming": incoming, "outgoing": outgoing}

    def projects(self, recipient, refs):
        if not isinstance(refs, list) or len(refs) > 100:
            raise ValueError("Selección de proyectos compartidos no válida.")
        selected, seen = [], set()
        with self.accounts.connect() as db:
            for ref in refs:
                if not isinstance(ref, dict):
                    raise ValueError("Referencia compartida no válida.")
                owner, pid = username_key(ref.get("owner")), ref.get("id")
                if not isinstance(pid, str) or not JOB.fullmatch(pid):
                    raise ValueError("Proyecto no válido.")
                if (owner, pid) in seen:
                    continue
                seen.add((owner, pid))
                if not db.execute("SELECT 1 FROM print_shares WHERE owner=? AND recipient=? AND project=?",
                                  (owner, recipient, pid)).fetchone():
                    raise ValueError("El proyecto no está compartido contigo.")
                selected.append(self.library.get(owner).get(pid))
        return selected


class PrintSpool:
    """Files are isolated by requesting account and random job ID.

    Keep a short retry window after the origin completes a transfer; an
    HTTP proxy may finish receiving bytes before the client saves them.
    """
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.active = set()
        self.readers = {}
        self.last_sweep = 0

    def _folder(self, owner, job):
        if not OWNER.fullmatch(owner) or not JOB.fullmatch(job):
            raise ValueError("Pedido no válido.")
        return self.root / owner / job

    def generate(self, owner, user_app, projects, sheets, notify):
        batches = split_entries(combine_projects(projects), sheets)
        job = uuid4().hex
        folder = self._folder(owner, job)
        with self.lock:
            folder.mkdir(parents=True, exist_ok=False)
            self.active.add((owner, job))
        files = []
        try:
            for i, batch in enumerate(batches, 1):
                if shutil.disk_usage(folder).free < 2 * 1024**3:
                    raise ValueError("Espacio insuficiente para generar PDFs temporales (reserva de 2 GiB).")
                filename = f"part-{i:03d}.pdf"
                def progress(stage, done=0, total=0):
                    notify(f"PDF {i}/{len(batches)} · {stage}", done, total)
                # Reuse the renderer directly, not the persistent PDF cache.
                rendered = user_app.exporter._render_soriano(folder, f"part-{i:03d}", batch, progress=progress)
                if len(rendered) != 1:
                    raise RuntimeError("Unexpected print file count")
                path = folder / filename
                rendered[0].replace(path)
                files.append({"url": f"/api/print-files/{job}/{filename}",
                              "name": f"pedido_{job[:8]}_{i:03d}.pdf",
                              "bytes": path.stat().st_size,
                              "cards": sum(item.card.quantity for item in batch)})
            # Start expiry when the complete job becomes downloadable.
            for path in folder.glob("part-*.pdf"):
                path.touch()
            notify("PDF listo para descargar", len(files), len(files))
            return {"files": files, "url": files[0]["url"], "job": job}
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            with self.lock:
                self.active.discard((owner, job))

    @contextmanager
    def download(self, owner, job, filename):
        if not PART.fullmatch(filename):
            raise ValueError("Archivo no válido.")
        folder = self._folder(owner, job)
        key = (owner, job)
        with self.lock:
            path = folder / filename
            if key in self.active or not path.is_file():
                raise ValueError("PDF no disponible. Genera el pedido de nuevo.")
            self.readers[key] = self.readers.get(key, 0) + 1
        try:
            yield path
            # Repeated successful transfers renew only the short retry window.
            (folder / (filename + ".sent")).touch()
        finally:
            with self.lock:
                self.readers[key] -= 1
                if not self.readers[key]:
                    del self.readers[key]

    def delete(self, owner, job):
        folder = self._folder(owner, job)
        with self.lock:
            if (owner, job) in self.active or (owner, job) in self.readers:
                raise ValueError("El pedido está en uso. Reintenta más tarde.")
            if folder.is_dir():
                shutil.rmtree(folder)
        return {"deleted": True}

    def sweep(self, force=False):
        now = time.time()
        with self.lock:
            if not force and now-self.last_sweep < 60:
                return
            self.last_sweep = now
            for owner in self.root.iterdir():
                if not OWNER.fullmatch(owner.name) or not owner.is_dir() or owner.is_symlink():
                    continue
                for folder in owner.iterdir():
                    if (not JOB.fullmatch(folder.name) or not folder.is_dir()
                            or folder.is_symlink() or (owner.name, folder.name) in self.active
                            or (owner.name, folder.name) in self.readers):
                        continue
                    try:
                        for path in folder.iterdir():
                            if not PART.fullmatch(path.name) or not path.is_file():
                                continue
                            marker = folder / (path.name + ".sent")
                            if marker.is_file():
                                expired = now-marker.stat().st_mtime >= DELIVERED_SECONDS
                            else:
                                expired = now-path.stat().st_mtime >= UNDOWNLOADED_SECONDS
                            if expired:
                                path.unlink(missing_ok=True)
                                marker.unlink(missing_ok=True)
                        # Also collect interrupted rendering artifacts after a
                        # restart; never descend outside this dedicated spool.
                        if not any(PART.fullmatch(p.name) for p in folder.iterdir()):
                            if not any(folder.iterdir()) or now-folder.stat().st_mtime >= UNDOWNLOADED_SECONDS:
                                shutil.rmtree(folder)
                    except OSError:
                        log.exception("Could not clean temporary print job")
