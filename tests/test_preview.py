"""Loopback API and on-demand raster checks. The real browser gate is separate."""

import gzip
import json
import threading
from http.client import HTTPConnection
from importlib.resources import files
from io import BytesIO

import pytest
from PIL import Image

from agentpdf.preview import ASSETS, PreviewServer, Viewer
from agentpdf.workspace import Workspace


@pytest.fixture
def preview(root):
    with PreviewServer(Workspace(root), "show") as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)


def fetch(server, path, method="GET", auth=True, **headers):
    http = HTTPConnection(server.authority, timeout=4)
    if auth:
        headers["Authorization"] = "Bearer " + server.token
    try:
        http.request(method, path, headers=headers)
        response = http.getresponse()
        return response.status, response.headers, response.read()
    finally:
        http.close()


def test_local_static_only_and_authenticated_data(preview, root, capsys):
    assert preview.server_address[0] == "127.0.0.1"
    size = 0
    for path, (asset, mime) in ASSETS.items():
        code, headers, data = fetch(preview, path, auth=False)
        assert code == 200 and headers["Content-Type"] == mime
        assert headers["Cache-Control"] == "no-store" and headers["X-Frame-Options"] == "DENY"
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert preview.token.encode() not in data
        assert data == files("agentpdf").joinpath("web", asset).read_bytes()
        size += len(gzip.compress(data))
    assert size <= 100 * 1024
    assert fetch(preview, "/state/-1", auth=False)[0] == 401
    assert fetch(preview, "/page/1/p1/64", auth=False, Authorization="Bearer wrong")[0] == 401
    assert fetch(preview, "/state/-1", Host="localhost")[0] == 403
    assert fetch(preview, "/", Origin="null")[0] == 403
    assert fetch(preview, "/state/-1", Origin="https://example.invalid")[0] == 403
    assert fetch(preview, "/state/-1", **{"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert fetch(preview, "/state/-1", Origin="http://" + preview.authority)[0] == 200
    assert fetch(preview, "/state/-1", method="POST")[0] in (405, 501)
    assert json.loads(fetch(preview, "/state/-1")[2])["pages"] == []
    assert fetch(preview, "/state/0")[0] == 204
    assert not list(root.iterdir())
    for path in (
        "/../file",
        "/state/0?path=anything",
        "/document.pdf",
        "/page/1/p1/5000",
        "/app.js/..",
    ):
        assert fetch(preview, path)[0] == 404
    assert capsys.readouterr().err == ""


def test_preview_tracks_revision_pixels_history_and_failure(preview, invoke):
    invoke("new_document", build="show", heading="Sensitive sample")
    invoke("new_document", build="other", heading="Another build")
    response = fetch(preview, "/state/0")[2]
    assert b"Sensitive sample" not in response and b"Another build" not in response
    first = json.loads(response)
    assert first["snapshot"] == 1 and first["pages"][0]["id"] == "p1"
    assert preview.viewer.renders == 0
    status, headers, data = fetch(preview, "/page/1/p1/160")
    assert status == 200 and headers["Content-Type"] == "image/png"
    assert Image.open(BytesIO(data)).width == 160
    invoke("add_page", build="show", before=1, heading="Other text")
    second = json.loads(fetch(preview, "/state/1")[2])
    assert second["pages"][1] == first["pages"][0] == second["older"][0]
    assert fetch(preview, "/page/2/p1/160")[2] == data
    assert preview.viewer.renders == 1
    assert fetch(preview, "/page/1/p2/160")[0] == 404
    invoke("edit_text", build="show", page=2, element_id="e1", size_pt=15)
    assert fetch(preview, "/page/1/p1/160")[0] == 404
    assert fetch(preview, "/page/2/p1/160")[2] == data
    new = fetch(preview, "/page/3/p1/160")[2]
    assert data != new and new.startswith(b"\x89PNG")
    invoke("add_text", build="show", page=2, text="Test", top_pt=830, error="LAYOUT_OVERFLOW")
    rejected = json.loads(fetch(preview, "/state/3")[2])
    assert rejected["events"][0]["code"] == "LAYOUT_OVERFLOW"
    assert (rejected["snapshot"], rejected["previous"]) == (3, 2)
    assert fetch(preview, "/page/3/p1/160")[2] == new
    invoke("export_document", build="show", output="final.pdf")
    assert json.loads(fetch(preview, "/state/4")[2])["events"][0]["status"] == "exported"


def test_header_invalidates_all_page_keys_and_keeps_compare(root, invoke):
    invoke("new_document", build="many", page_count=2)
    viewer = Viewer(Workspace(root), "many")
    before = viewer.state(-1)["pages"]
    old = viewer.image(1, "p2", 320)
    invoke("set_header", build="many", text="News")
    state = viewer.state(-1)
    assert before == state["older"]
    assert all(a["key"] != b["key"] for a, b in zip(before, state["pages"], strict=True))
    assert viewer.image(2, "p2", 320) != old
    assert viewer.image(1, "p2", 320) == old
    invoke("set_header", build="many", text=None)
    assert viewer.state(-1)["pages"] == before and viewer.image(3, "p2", 320) == old
    invoke("set_footer", build="many", text="News")
    assert viewer.state(-1)["pages"] != state["pages"]
    assert viewer.image(4, "p2", 320) != old


@pytest.mark.parametrize("total", [False, True])
def test_numbering_refreshes_only_affected_sheet_pixels(root, invoke, total):
    invoke("new_document", build="book", page_count=2)
    viewer = Viewer(Workspace(root), "book")
    invoke("set_page_numbers", build="book", show_total=total)
    original = viewer.image(2, "p1", 512)
    added = invoke("add_page", build="book", before=2)
    assert added["page_ids"] == (["p3", "p1", "p2"] if total else ["p3", "p2"])
    after = viewer.image(3, "p1", 512)
    assert (after != original) is total
    invoke("reorder_pages", build="book", pages=[3, 2, 1])
    assert viewer.image(4, "p1", 512) != after == viewer.image(3, "p1", 512)
    removed = invoke("delete_page", build="book", page=2)
    assert removed["page_ids"] == (["p3", "p2", "p1"] if total else ["p3", "p1"])
    assert viewer.image(5, "p1", 512) != viewer.image(4, "p1", 512)


def test_watermark_rerenders_every_page_and_clear_restores_cache(root, invoke):
    invoke("new_document", build="book", page_count=2)
    viewer = Viewer(Workspace(root), "book")
    original = viewer.state(-1)["pages"]
    picture = viewer.image(1, "p2", 320)
    invoke("set_watermark", build="book", text="SAMPLE")
    for before, after in zip(original, viewer.state(-1)["pages"], strict=True):
        assert before["id"] == after["id"] and before["key"] != after["key"]
    assert viewer.image(2, "p2", 320) != picture
    invoke("set_watermark", build="book", text=None)
    assert viewer.state(-1)["pages"] == original
    assert viewer.image(3, "p2", 320) == picture


def test_hundred_page_preview_is_lazy_and_bounded(root, invoke):
    invoke("new_document", build="many", page_count=100)
    viewer = Viewer(Workspace(root), "many")
    assert len(viewer.state(-1)["pages"]) == 100 and viewer.renders == 0
    viewer.max_images = 3
    for i in range(1, 10):
        viewer.image(1, f"p{i}", 200)
        assert len(viewer.cache) <= 3
    assert viewer.renders == 9
    assert viewer.state(-1)["render_cache"] == {"peak_images": 3, "peak_bytes": viewer.peak_bytes}
    viewer.max_bytes = viewer.cache_bytes
    viewer.image(1, "p25", 260)
    assert viewer.cache_bytes <= viewer.max_bytes and len(viewer.cache) < 3
