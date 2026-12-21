"""Local HTTP server. No framework, bundler, or JavaScript dependencies."""
from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import RLock, BoundedSemaphore, Thread
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from .soriano import Soriano
from .multiuser import UserLibrary
from .accounts import SESSION_SECONDS
from .progress import ProgressRegistry
from .print_jobs import PrintShares, PrintSpool
from .portable import export_collection, import_collection, MAX_UPLOAD

STATIC = Path(__file__).parent / "web"
MAX_BODY = 40 * 1024 * 1024
log = logging.getLogger(__name__)


def run_deck_import(user_app, data, notify, operation):
    results, errors = [], []
    urls = list(dict.fromkeys(data.get("urls", [])))
    lists = data.get("lists", [])
    if not isinstance(lists, list) or len(lists) > 50 or any(not isinstance(row, dict) or not isinstance(row.get("text"), str) or not isinstance(row.get("name"), str) for row in lists):
        raise ValueError("Archivos de listas no válidos (máximo 50).")
    if data.get("text", "").strip():
        lists = [{"text": data["text"], "name": data.get("name", "mazo")}] + lists
    total = len(urls) + len(lists)
    respect = data.get("respect_printing") is True
    def deck_progress(number):
        return lambda stage, done=0, count=0: notify(f"Mazo {number}/{total} · {stage}", done, count)
    for number, url in enumerate(urls, 1):
        try:
            report = {}
            project = user_app.add(url=url, tokens=data.get("tokens", True), report=report,
                respect_printing=respect, progress=deck_progress(number) if operation else None)
            results.append(dict(user_app.summary(project), **report,
                                missing_entries=len(user_app.missing_indexes(project))))
        except Exception as exc:
            errors.append(f"{url}: {exc}")
    for number, row in enumerate(lists, len(urls)+1):
        try:
            report = {}
            project = user_app.add(text=row["text"], name=row["name"][:200],
                              tokens=data.get("tokens", True), report=report, respect_printing=respect,
                              include_sideboard=data.get("include_sideboard") is True,
                              progress=deck_progress(number) if operation else None)
            results.append(dict(user_app.summary(project), **report,
                                missing_entries=len(user_app.missing_indexes(project))))
        except Exception as exc:
            errors.append(f"{row['name']}: {exc}")
    notify("Importación finalizada", len(results)+len(errors), total)
    return {"projects": results, "errors": errors}


def run_heavy(user_app, parts, data, notify, operation):
    if parts == ["api", "import"]:
        return run_deck_import(user_app, data, notify, operation)
    path = user_app.order(data["ids"], progress=notify) if operation else user_app.order(data["ids"])
    notify("PDF listo para descargar", 1, 1)
    return {"url": "/api/pdf/" + path.parent.name}


def handler_for(app, secure_cookie=True):
    multi = isinstance(app, UserLibrary)
    # Concurrent UI image reads; serialize stateful operations and mutations.
    state_lock = RLock()
    operations = ProgressRegistry()
    preview_slots = BoundedSemaphore(min(8, app.workers))
    # Bound queued work and staged uploads. Keep the existing single mutation
    # lock, so concurrent jobs cannot corrupt the shared JSON/image bank.
    job_slots = BoundedSemaphore(4)
    shares = PrintShares(app) if multi else None
    spool_root = (app.bulk_dir or app.root / "output") if multi else app.bulk_dir
    spool = PrintSpool(spool_root / "print-spool")

    def run_operation(owner, user_app, parts, data, notify, operation):
        if parts == ["api", "order"] and data.get("temporary") is True:
            ids = data.get("ids", [])
            if not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(pid, str) for pid in ids):
                raise ValueError("Selección de proyectos no válida.")
            projects = [user_app.get(pid) for pid in dict.fromkeys(ids)]
            refs = data.get("shared", [])
            if refs:
                if not shares:
                    raise ValueError("Compartir pedidos requiere varias cuentas.")
                projects.extend(shares.projects(owner, refs))
            return spool.generate(owner, user_app, projects, data.get("sheets_per_pdf", 0), notify)
        return run_heavy(user_app, parts, data, notify, operation)


    def launch_job(owner, identifier, user_app, work, cleanup=None):
        def run():
            result, error = None, None
            try:
                with state_lock, (user_app.request_lock if multi else nullcontext()):
                    result = work()
            except (ValueError, OSError, KeyError, TypeError) as exc:
                error = str(exc)
            except Exception:
                log.exception("Background operation failed")
                error = "Error interno. Consulta la terminal."
            finally:
                try:
                    if cleanup:
                        cleanup()
                except Exception:
                    log.exception("Background operation cleanup failed")
                finally:
                    operations.complete(owner, identifier, result=result, error=error)
                    job_slots.release()
        Thread(target=run, daemon=True, name="proxyforge-job").start()

    class Handler(BaseHTTPRequestHandler):
        @staticmethod
        def sweep_prints():
            try:
                spool.sweep()
            except OSError:
                log.exception("Temporary print spool sweep failed")

        def session_token(self):
            return app.accounts.cookie_token(self.headers.get("Cookie")) if multi else None

        def authorize(self):
            if not multi:
                self.app = app
                self.username = "local"
                return True
            name = app.accounts.user(self.session_token())
            if not name:
                self.json({"error": "Inicia sesión."}, 401)
                return False
            self.username = name
            self.app = app.get(name)
            return True

        def cookie(self, token="", expires=0):
            value = f"proxyforge_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={expires}"
            return value + ("; Secure" if secure_cookie else "")

        def send_bytes(self, data, kind, status=200, cookie=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(data)

        def json(self, data, status=200, cookie=None):
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status, cookie)

        def file(self, path, download=False):
            if not path.is_file():
                raise ValueError("Archivo no encontrado.")
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if download:
                filename = download if isinstance(download, str) else "pedido_soriano.pdf"
                self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
            self.end_headers()
            with path.open("rb") as f:
                while chunk := f.read(1024 * 1024):
                    self.wfile.write(chunk)

        def preview(self, path, trimmed=False):
            self.send_bytes(self.app.previews.jpeg(path, trimmed), "image/jpeg")

        def do_GET(self):
            path = urlsplit(self.path).path
            parts = path.strip("/").split("/")
            if path in ("/", "/app.js", "/style.css", "/login.js"):
                if path == "/":
                    logged_in = not multi or app.accounts.user(self.session_token())
                    self.file(STATIC / ("index.html" if logged_in else "login.html"))
                else:
                    self.file(STATIC / parts[0])
                return
            if not self.authorize():
                return
            if len(parts) == 3 and parts[:2] == ["api", "progress"]:
                value = operations.get(self.username, parts[2])
                self.json(value or {"error": "Operación no encontrada."}, 200 if value else 404)
                return
            if ((len(parts) == 6 and parts[:2] == ["api", "projects"] and parts[3] == "image")
                    or parts[:2] in (["api", "shared-art"], ["api", "pdf"], ["api", "print-files"])):
                with preview_slots:
                    self._get()
            else:
                with (self.app.request_lock if multi else state_lock):
                    self._get()

        def _get(self):
            try:
                url = urlsplit(self.path)
                parts = url.path.strip("/").split("/")
                query = parse_qs(url.query)
                if parts == ["api", "me"]:
                    self.json({"username": self.username, "multiuser": multi})
                elif multi and parts == ["api", "print-shares"]:
                    self.json(shares.list(self.username))
                elif len(parts) == 4 and parts[:2] == ["api", "print-files"]:
                    with spool.download(self.username, parts[2], parts[3]) as path:
                        self.file(path, download=f"pedido_{parts[2][:8]}_{parts[3][5:]}")
                elif multi and len(parts) == 3 and parts[:2] == ["api", "shared-art"]:
                    record = app.bank.get(parts[2])
                    self.preview(Path(record["path"]), trimmed=True)
                elif multi and len(parts) == 5 and parts[:2] == ["api", "projects"] and parts[3] == "shared-arts":
                    self.json(self.app.public_options(self.app.get(parts[2]), int(parts[4]),
                              query.get("face", ["front"])[0]))
                elif multi and parts == ["api", "custom-token-bank"]:
                    self.json(self.app.token_bank_options())
                elif multi and len(parts) == 5 and parts[:2] == ["api", "custom-token-bank"]:
                    self.preview(self.app.token_bank_image(parts[2], parts[3], parts[4]), trimmed=True)
                elif len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "common-back":
                    self.preview(self.app.get(parts[2]).common_back)
                elif parts == ["api", "collection", "export"]:
                    with TemporaryDirectory(dir=self.app.transfer_dir) as directory:
                        path = Path(directory) / "proxyforge-collection.zip"
                        export_collection(self.app, path, full=query.get("full", ["0"])[0] == "1")
                        self.file(path, download="proxyforge-collection.zip")
                elif parts == ["api", "projects"]:
                    self.json([self.app.summary(p) for p in self.app.store.list()])
                elif parts == ["api", "preferences"]:
                    self.json(self.app.preferences)
                elif parts == ["api", "art-style"]:
                    self.json(self.app.art_style)
                elif parts == ["api", "backs"]:
                    self.json(self.app.backs())
                elif len(parts) == 3 and parts[:2] == ["api", "projects"]:
                    self.json(self.app.detail(self.app.get(parts[2])))
                elif len(parts) == 5 and parts[:2] == ["api", "projects"] and parts[3] == "arts":
                    self.json(self.app.art_options(self.app.get(parts[2]), int(parts[4]),
                                              query.get("q", [""])[0], query.get("offset", ["0"])[0],
                                              query.get("face", ["front"])[0], query.get("fresh", ["0"])[0] == "1"))
                elif len(parts) == 6 and parts[:2] == ["api", "projects"] and parts[3] == "image":
                    item = self.app.index(self.app.get(parts[2]), int(parts[4]))
                    if parts[5] not in ("front", "back"):
                        raise ValueError("Cara no válida.")
                    self.preview(item.front_path if parts[5] == "front" else item.back_path,
                                 trimmed=query.get("trim", ["0"])[0] == "1")
                elif len(parts) == 3 and parts[:2] == ["api", "pdf"]:
                    self.file(self.app.order_path(parts[2]), download=True)
                else:
                    self.json({"error": "Ruta no encontrada."}, 404)
            except (ValueError, OSError, IndexError, KeyError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                log.exception("GET failed")
                self.json({"error": "Error interno. Consulta la terminal."}, 500)

        def do_POST(self):
            if urlsplit(self.path).path == "/api/collection/import":
                self._import_collection()
            else:
                self._post()

        def _receive_zip(self, path, size, notify):
            remaining = size
            with path.open("wb") as target:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("Transferencia incompleta.")
                    target.write(chunk)
                    remaining -= len(chunk)
                    notify("Recibiendo colección", size-remaining, size)

        def _import_collection(self):
            operation = None
            staged = None
            reserved = False
            try:
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                    self.json({"error": "Origen no autorizado."}, 403)
                    return
                if not self.authorize():
                    return
                if not multi:
                    raise ValueError("La importación portable requiere el modo multiusuario.")
                if self.headers.get_content_type() != "application/zip":
                    raise ValueError("Se requiere un archivo ZIP.")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_UPLOAD:
                    raise ValueError("Paquete vacío o superior a 2 GiB.")
                identifier = self.headers.get("X-ProxyForge-Operation")
                background = self.headers.get("X-ProxyForge-Async") == "1"
                if background and not identifier:
                    raise ValueError("Identificador de operación requerido.")
                notify = operations.begin(self.username, identifier, "Importando colección")
                operation = identifier
                settings = parse_qs(urlsplit(self.path).query).get("settings", ["1"])[0] == "1"
                if background:
                    if not job_slots.acquire(blocking=False):
                        self.json({"error": "Demasiadas operaciones en curso. Inténtalo más tarde."}, 429)
                        return
                    reserved = True
                    user_app = self.app
                    staged = TemporaryDirectory(dir=user_app.transfer_dir)
                    path = Path(staged.name) / "upload.zip"
                    self._receive_zip(path, size, notify)
                    notify("En cola")
                    launch_job(self.username, identifier, user_app,
                               lambda: import_collection(user_app, path, restore_settings=settings, progress=notify),
                               cleanup=staged.cleanup)
                    # Ownership of staging and the slot now belongs to the job.
                    staged, reserved, operation = None, False, None
                    self.json({"operation": identifier}, 202)
                    return
                with state_lock, self.app.request_lock:
                    with TemporaryDirectory(dir=self.app.transfer_dir) as directory:
                        path = Path(directory) / "upload.zip"
                        self._receive_zip(path, size, notify)
                        report = import_collection(self.app, path, restore_settings=settings, progress=notify)
                        self.json(report)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                log.exception("Collection import failed")
                self.json({"error": "Error importando la colección. Consulta la terminal."}, 500)
            finally:
                try:
                    if staged is not None:
                        staged.cleanup()
                finally:
                    if reserved:
                        job_slots.release()
                    if operation:
                        operations.finish(self.username, operation)


        def _post(self):
            operation = None
            try:
                # The local app accepts JSON only; cross-origin browser forms
                # cannot mutate the project library.
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Se requiere JSON.")
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                    self.json({"error": "Origen no autorizado."}, 403)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    raise ValueError("Solicitud vacía o demasiado grande.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Solicitud no válida.")
                parts = urlsplit(self.path).path.strip("/").split("/")
                if multi and parts == ["api", "login"]:
                    token = app.accounts.login(data.get("username"), data.get("password"), self.client_address[0])
                    if not token:
                        self.json({"error": "Usuario o contraseña incorrectos."}, 401)
                    else:
                        self.json({"ok": True}, cookie=self.cookie(token, SESSION_SECONDS))
                    return
                if multi and parts == ["api", "logout"]:
                    app.accounts.logout(self.session_token())
                    self.json({"ok": True}, cookie=self.cookie())
                    return
                if not self.authorize():
                    return
                if parts in (["api", "import"], ["api", "order"]):
                    identifier = data.get("operation")
                    background = self.headers.get("X-ProxyForge-Async") == "1"
                    if background and not identifier:
                        raise ValueError("Identificador de operación requerido.")
                    notify = operations.begin(self.username, identifier, "Importando mazos" if parts[-1] == "import" else "Generando PDF")
                    operation = identifier
                    if background:
                        if not job_slots.acquire(blocking=False):
                            self.json({"error": "Demasiadas operaciones en curso. Inténtalo más tarde."}, 429)
                            return
                        user_app, owner = self.app, self.username
                        try:
                            launch_job(owner, identifier, user_app,
                                       lambda: run_operation(owner, user_app, parts, data, notify, identifier))
                        except BaseException:
                            job_slots.release()
                            raise
                        operation = None
                        self.json({"operation": identifier}, 202)
                        return
                # Serialize heavy mutations globally to bound RAM/API usage; other
                # users can still browse their own projects and download PDFs.
                with state_lock, (self.app.request_lock if multi else nullcontext()):
                    if parts == ["api", "print-shares"] and multi:
                        self.json(shares.change(self.username, self.app, data))
                    elif parts == ["api", "print-files", "delete"]:
                        self.json(spool.delete(self.username, data["job"]))
                    elif parts == ["api", "preferences"]:
                        self.json(self.app.set_preferences(data))
                    elif parts == ["api", "art-style"]:
                        self.json(self.app.set_style_preference(data))
                    elif parts == ["api", "import"]:
                        self.json(run_operation(self.username, self.app, parts, data, notify, operation))
                    elif multi and parts == ["api", "custom-token-bank", "share"]:
                        if data.get("confirm") is not True:
                            raise ValueError("Confirma que quieres compartir la ficha.")
                        self.json(self.app.share_bank_token(data["id"]))
                    elif parts == ["api", "custom-project"]:
                        raise ValueError("Añade las fichas personalizadas directamente desde un mazo.")
                    elif parts == ["api", "order"]:
                        self.json(run_operation(self.username, self.app, parts, data, notify, operation))
                    elif len(parts) >= 3 and parts[:2] == ["api", "projects"]:
                        p = self.app.get(parts[2])
                        if len(parts) == 3:
                            p = self.app.change(p, data)
                        elif parts[3:] == ["remove"]:
                            if data.get("confirm") is not True:
                                raise ValueError("Confirma la eliminación del proyecto.")
                            self.json(self.app.remove_project(p.id))
                            return
                        elif parts[3:] == ["retry"]:
                            p = self.app.retry(p)
                        elif len(parts) == 5 and parts[3] == "art-style":
                            self.json(self.app.set_art_style(p, int(parts[4]), data["art"], data.get("face", "front")))
                            return
                        elif parts[3:] == ["replace-style"]:
                            if data.get("confirm") is not True:
                                raise ValueError("Confirma la sustitución de artes existentes.")
                            self.json(self.app.replace_style_batch(p, data["indexes"], allow_similar=data.get("allow_similar") is True))
                            return
                        elif parts[3:] == ["review-languages"]:
                            self.json(self.app.review_languages(p, data["indexes"]))
                            return
                        elif parts[3:] == ["scan-batch"]:
                            self.json(self.app.scan_batch(p, data["indexes"], fresh=bool(data.get("fresh")), best=bool(data.get("best")), reset=bool(data.get("reset"))))
                            return
                        elif len(parts) == 5 and parts[3] == "scan":
                            p = self.app.scan_card(p, int(parts[4]), fresh=bool(data.get("fresh")), best=bool(data.get("best")))
                        elif multi and parts[3:] == ["share-token"]:
                            if data.get("confirm") is not True:
                                raise ValueError("Confirma que quieres compartir la ficha.")
                            self.json(self.app.share_project_token(p, data["index"]))
                            return
                        elif multi and parts[3:] == ["bank-token"]:
                            p = self.app.add_bank_token(p, data)
                        elif parts[3:] == ["custom-tokens"]:
                            p = self.app.add_custom_token(p, data)
                        elif parts[3:] == ["reduce-tokens"]:
                            if data.get("confirm") is not True:
                                raise ValueError("Confirma el ajuste de cantidades.")
                            p = self.app.reduce_token_reserves(p)
                        elif parts[3:] == ["token-list"]:
                            if data.get("confirm") is not True:
                                raise ValueError("Confirma el cambio de la lista de fichas.")
                            p = self.app.replace_token_list(p, data["text"])
                        elif parts[3:] == ["tokens"]:
                            p = self.app.add_token(p, data["name"], data.get("back", ""), data["quantity"])
                        elif len(parts) == 5 and parts[3] == "cards":
                            p = self.app.change_card(p, int(parts[4]), data)
                        else:
                            self.json({"error": "Ruta no encontrada."}, 404)
                            return
                        self.json(self.app.detail(p))
                    else:
                        self.json({"error": "Ruta no encontrada."}, 404)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                log.exception("POST failed")
                self.json({"error": "Error interno. Consulta la terminal."}, 500)
            finally:
                if operation:
                    operations.finish(self.username, operation)
    return Handler


def main():
    parser = argparse.ArgumentParser(description="Magic · Soriano")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    multi = os.environ.get("PROXYFORGE_MULTIUSER", "0") == "1"
    app = UserLibrary(args.root) if multi else Soriano(args.root)
    if multi and not app.accounts.count():
        log.warning("No accounts configured. Provision with python -m src.accounts add USERNAME")
    secure_cookie = os.environ.get("PROXYFORGE_SECURE_COOKIE", "1") != "0"
    # Handler serializes mutable state; image requests can overlap.
    handler = handler_for(app, secure_cookie=secure_cookie)
    with ThreadingHTTPServer((args.host, args.port), handler) as server:
        server.service_actions = handler.sweep_prints
        print(f"Magic · Soriano: http://localhost:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
