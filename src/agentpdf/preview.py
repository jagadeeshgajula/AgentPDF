"""Private read-only loopback viewer for one build. No PDF bytes reach the browser."""

import json
import math
import re
import secrets
import threading
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from io import BytesIO
from socketserver import TCPServer

import pypdfium2 as pdfium

from .errors import Problem
from .inventory import WorkingCopy
from .journal import BUILD_NAME, MAX_EVENTS, Event, Journal, journal, name
from .limits import MIB
from .pdfio import PDFIUM_LOCK
from .scene import Scene
from .workspace import Workspace

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src blob:; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)
MAX_RASTER_PIXELS = 2_750_000


def metadata(scene: Scene | WorkingCopy) -> list[dict]:
    return [
        {"id": sheet.id, "key": scene.page_key(index), "w": sheet.size[0], "h": sheet.size[1]}
        for index, sheet in enumerate(scene.pages)
    ]


def event_info(event: Event):
    return event.model_dump(
        include={"number", "revision", "operation", "status", "pages", "page_ids", "code", "at_ms"}
    )


def describe(store: Journal, head: Event, after: int) -> dict:
    result = {
        "build": store.build,
        "title": store.build,
        "revision": head.revision,
        "number": head.number,
        "snapshot": head.snapshot,
        "previous": head.previous,
        "pages": [],
        "older": [],
        "events": [event_info(store.event(n)) for n in range(after + 1, head.number + 1)],
    }
    if head.snapshot:
        scene = store.scene(head)
        result.update(title=scene.title, pages=metadata(scene))
    if head.previous:
        result["older"] = metadata(store.scene(store.event(head.previous)))
    return result


def raster(data: bytes, index: int, width: int) -> bytes:
    # PDFium cannot be called concurrently, even for unrelated documents.
    with PDFIUM_LOCK, pdfium.PdfDocument(data) as document:
        page = document[index]
        try:
            w, h = page.get_size()
            scale = min(width / w, math.sqrt(MAX_RASTER_PIXELS / (w * h)))
            if min(w, h) <= 0 or max(w, h) * scale > 3500 or scale <= 0:
                raise ValueError("Invalid page geometry")
            bitmap = page.render(scale=scale, draw_annots=False)
            try:
                output = BytesIO()
                bitmap.to_pil().save(output, format="PNG", compress_level=2)
                return output.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()


class Viewer:
    max_images = 24
    max_bytes = 32 * MIB

    def __init__(self, workspace: Workspace, build: str):
        self.workspace = workspace
        self.build = BUILD_NAME.validate_python(build)
        self.cache: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self.cache_bytes = 0
        self.peak_bytes = 0
        self.peak_images = 0
        self.renders = 0
        self.guard = threading.Lock()

    def state(self, after: int) -> dict | None:
        # Only a missing build is empty. A missing file inside a saved build is an error.
        with self.workspace.directory() as directory:
            try:
                directory.stat(name(self.build))
            except FileNotFoundError:
                if after == 0:
                    return None
                if after != -1:
                    raise ValueError("Build disappeared") from None
                return {
                    "build": self.build,
                    "title": self.build,
                    "number": 0,
                    "revision": 0,
                    "snapshot": 0,
                    "previous": 0,
                    "pages": [],
                    "older": [],
                    "events": [],
                }
        with journal(self.workspace, self.build) as store:
            current = store.latest()
            if after == current:
                return None
            if after > current:
                raise ValueError("Invalid history cursor")
            result = describe(store, store.event(current), max(0, after))
            result["render_cache"] = {
                "peak_bytes": self.peak_bytes,
                "peak_images": self.peak_images,
            }
            return result

    def image(self, snapshot: int, page_id: str, width: int) -> bytes:
        if not 1 <= snapshot <= MAX_EVENTS or not 64 <= width <= 2048:
            raise ValueError("Out of range")
        with self.guard, journal(self.workspace, self.build) as store:
            head = store.event(store.latest())
            if snapshot not in (head.snapshot, head.previous):
                raise ValueError("Stale revision")
            event = store.event(snapshot)
            scene = store.scene(event)
            index = next((i for i, sheet in enumerate(scene.pages) if sheet.id == page_id), None)
            if index is None:
                raise ValueError("Unknown page")
            key = (scene.page_key(index), width)
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            data = raster(store.pdf(event), index, width)
            self.renders += 1
            if len(data) <= self.max_bytes:
                while self.cache and (
                    len(self.cache) >= self.max_images
                    or self.cache_bytes + len(data) > self.max_bytes
                ):
                    self.cache_bytes -= len(self.cache.popitem(last=False)[1])
                self.cache[key] = data
                self.cache_bytes += len(data)
                self.peak_bytes = max(self.peak_bytes, self.cache_bytes)
                self.peak_images = max(self.peak_images, len(self.cache))
            return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # URLs and request headers are private. Never include them in access/error logs.
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code)

    def reply(self, status, body=b"", content_type="text/plain"):
        self.send_response_only(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", content_type)
        self.send_header("Connection", "close")
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        server = self.server
        if self.headers.get_all("Host") != [server.authority]:
            return self.reply(403)
        origins = self.headers.get_all("Origin")
        if origins is not None and origins != ["http://" + server.authority]:
            return self.reply(403)
        context = self.headers.get_all("Sec-Fetch-Site")
        if context is not None and context not in (["same-origin"], ["none"]):
            return self.reply(403)
        if self.path in ASSETS:
            asset, mime = ASSETS[self.path]
            return self.reply(200, files("agentpdf").joinpath("web", asset).read_bytes(), mime)
        headers = self.headers.get_all("Authorization") or []
        if len(headers) != 1 or not secrets.compare_digest(
            headers[0].encode(), ("Bearer " + server.token).encode()
        ):
            return self.reply(401)
        if context is not None and context != ["same-origin"]:
            return self.reply(403)
        try:
            if match := re.fullmatch(r"/state/(-1|[0-9]{1,3})", self.path):
                state = server.viewer.state(int(match[1]))
                if state is None:
                    return self.reply(204)
                return self.reply(200, json.dumps(state).encode(), "application/json")
            if match := re.fullmatch(
                r"/page/([0-9]{1,3})/(p[1-9][0-9]{0,5})/([0-9]{2,4})", self.path
            ):
                image = server.viewer.image(int(match[1]), match[2], int(match[3]))
                return self.reply(200, image, "image/png")
        except (ValueError, FileNotFoundError):
            return self.reply(404)
        except (OSError, Problem, pdfium.PdfiumError, IndexError, ArithmeticError):
            return self.reply(409)
        return self.reply(404)


class PreviewServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, workspace: Workspace, build: str):
        self.viewer = Viewer(workspace, build)
        self.token = secrets.token_urlsafe(32)
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"

    def server_bind(self):
        # Avoid the hostname lookup in HTTPServer.server_bind.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(5)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # A superseded browser fetch commonly closes its socket during rendering.
        pass


def launch(workspace: Workspace, build: str, print_url: bool) -> dict:
    with PreviewServer(workspace, build) as server:
        url = f"http://{server.authority}/#{server.token}"
        details = {"build": build, "status": "listening"}
        if print_url:
            details["url"] = url
        elif not webbrowser.open(url):
            raise Problem("BROWSER_UNAVAILABLE", "Use preview --print-url on this machine.")
        print(json.dumps({"ok": True, "result": details}), flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
    return {"build": build, "status": "closed"}
