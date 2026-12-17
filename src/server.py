"""Local HTTP server. No framework, bundler, or JavaScript dependencies."""
from __future__ import annotations

import argparse
import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image
import io

from .soriano import Soriano
from .exporter import _source_bleed_mm
from .padding import analyze_padding

STATIC = Path(__file__).parent / "web"
MAX_BODY = 40 * 1024 * 1024
log = logging.getLogger(__name__)


def handler_for(app):
    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, data, kind, status=200):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def json(self, data, status=200):
            self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def file(self, path, download=False):
            if not path.is_file():
                raise ValueError("Archivo no encontrado.")
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            if download:
                self.send_header("Content-Disposition", 'attachment; filename="pedido_soriano.pdf"')
            self.end_headers()
            with path.open("rb") as f:
                while chunk := f.read(1024 * 1024):
                    self.wfile.write(chunk)

        def preview(self, path, trimmed=False):
            if not path or not path.is_file():
                raise ValueError("Imagen no encontrada.")
            with Image.open(path) as source:
                im = source
                if trimmed:
                    bleed = _source_bleed_mm(path)
                    zoom = analyze_padding(path, bleed).zoom
                    w, h = im.size
                    fw = 63 / ((63 + 2 * bleed) * zoom)
                    fh = 88 / ((88 + 2 * bleed) * zoom)
                    im = im.crop((round(w*(1-fw)/2), round(h*(1-fh)/2),
                                  round(w*(1+fw)/2), round(h*(1+fh)/2)))
                im.thumbnail((380, 530))
                buffer = io.BytesIO()
                im.convert("RGB").save(buffer, "JPEG", quality=88)
            self.send_bytes(buffer.getvalue(), "image/jpeg")

        def do_GET(self):
            try:
                url = urlsplit(self.path)
                parts = url.path.strip("/").split("/")
                query = parse_qs(url.query)
                if url.path in ("/", "/app.js", "/style.css"):
                    self.file(STATIC / ("index.html" if url.path == "/" else parts[0]))
                elif parts == ["api", "projects"]:
                    self.json([app.summary(p) for p in app.store.list()])
                elif parts == ["api", "art-style"]:
                    self.json(app.art_style)
                elif parts == ["api", "backs"]:
                    self.json(app.backs())
                elif len(parts) == 3 and parts[:2] == ["api", "projects"]:
                    self.json(app.detail(app.get(parts[2])))
                elif len(parts) == 5 and parts[:2] == ["api", "projects"] and parts[3] == "arts":
                    self.json(app.art_options(app.get(parts[2]), int(parts[4]),
                                              query.get("q", [""])[0], query.get("offset", ["0"])[0],
                                              query.get("face", ["front"])[0], query.get("fresh", ["0"])[0] == "1"))
                elif len(parts) == 6 and parts[:2] == ["api", "projects"] and parts[3] == "image":
                    item = app.index(app.get(parts[2]), int(parts[4]))
                    if parts[5] not in ("front", "back"):
                        raise ValueError("Cara no válida.")
                    self.preview(item.front_path if parts[5] == "front" else item.back_path,
                                 trimmed=query.get("trim", ["0"])[0] == "1")
                elif len(parts) == 3 and parts[:2] == ["api", "pdf"]:
                    self.file(app.order_path(parts[2]), download=True)
                else:
                    self.json({"error": "Ruta no encontrada."}, 404)
            except (ValueError, OSError, IndexError, KeyError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                log.exception("GET failed")
                self.json({"error": "Error interno. Consulta la terminal."}, 500)

        def do_POST(self):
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
                if parts == ["api", "import"]:
                    results, errors = [], []
                    urls = data.get("urls", [])
                    for url in dict.fromkeys(urls):
                        try:
                            report = {}
                            project = app.add(url=url, tokens=data.get("tokens", True), report=report)
                            results.append(dict(app.summary(project), **report))
                        except Exception as exc:
                            errors.append(f"{url}: {exc}")
                    if data.get("text", "").strip():
                        try:
                            report = {}
                            project = app.add(text=data["text"], name=data.get("name", "mazo"),
                                              tokens=data.get("tokens", True), report=report)
                            results.append(dict(app.summary(project), **report))
                        except Exception as exc:
                            errors.append(str(exc))
                    self.json({"projects": results, "errors": errors})
                elif parts == ["api", "custom-project"]:
                    self.json(app.detail(app.create_token_project(data.get("name", ""))), 201)
                elif parts == ["api", "order"]:
                    path = app.order(data["ids"])
                    self.json({"url": "/api/pdf/" + path.parent.name})
                elif len(parts) >= 3 and parts[:2] == ["api", "projects"]:
                    p = app.get(parts[2])
                    if len(parts) == 3:
                        p = app.change(p, data)
                    elif parts[3:] == ["remove"]:
                        if data.get("confirm") is not True:
                            raise ValueError("Confirma la eliminación del proyecto.")
                        self.json(app.remove_project(p.id))
                        return
                    elif parts[3:] == ["retry"]:
                        p = app.retry(p)
                    elif len(parts) == 5 and parts[3] == "art-style":
                        self.json(app.set_art_style(p, int(parts[4]), data["art"], data.get("face", "front")))
                        return
                    elif parts[3:] == ["replace-style"]:
                        if data.get("confirm") is not True:
                            raise ValueError("Confirma la sustitución de artes existentes.")
                        self.json(app.replace_style_batch(p, data["indexes"], allow_similar=data.get("allow_similar") is True))
                        return
                    elif parts[3:] == ["scan-batch"]:
                        self.json(app.scan_batch(p, data["indexes"], fresh=bool(data.get("fresh")), best=bool(data.get("best")), reset=bool(data.get("reset"))))
                        return
                    elif len(parts) == 5 and parts[3] == "scan":
                        p = app.scan_card(p, int(parts[4]), fresh=bool(data.get("fresh")), best=bool(data.get("best")))
                    elif parts[3:] == ["custom-tokens"]:
                        p = app.add_custom_token(p, data)
                    elif parts[3:] == ["reduce-tokens"]:
                        if data.get("confirm") is not True:
                            raise ValueError("Confirma el ajuste de cantidades.")
                        p = app.reduce_token_reserves(p)
                    elif parts[3:] == ["token-list"]:
                        if data.get("confirm") is not True:
                            raise ValueError("Confirma el cambio de la lista de fichas.")
                        p = app.replace_token_list(p, data["text"])
                    elif parts[3:] == ["tokens"]:
                        p = app.add_token(p, data["name"], data.get("back", ""), data["quantity"])
                    elif len(parts) == 5 and parts[3] == "cards":
                        p = app.change_card(p, int(parts[4]), data)
                    else:
                        self.json({"error": "Ruta no encontrada."}, 404)
                        return
                    self.json(app.detail(p))
                else:
                    self.json({"error": "Ruta no encontrada."}, 404)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                log.exception("POST failed")
                self.json({"error": "Error interno. Consulta la terminal."}, 500)
    return Handler


def main():
    parser = argparse.ArgumentParser(description="Magic · Soriano")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    app = Soriano(args.root)
    # Sequential access avoids races in the artwork cache and project writes.
    with HTTPServer((args.host, args.port), handler_for(app)) as server:
        print(f"Magic · Soriano: http://localhost:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
