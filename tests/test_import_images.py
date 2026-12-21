"""Only synthetic inputs. Network tests stub DNS and HTTP at the appropriate boundary."""

import asyncio
import hashlib
import json
import socket
import ssl
import subprocess
from email.message import Message
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from PIL import Image, features
from test_interfaces import call, server

from agentpdf import images, remote_image
from agentpdf.errors import Problem
from agentpdf.limits import MAX_FILE


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "GIF", "BMP", "WEBP"])
def test_local_import_is_offline_and_reusable(invoke, root, monkeypatch, fmt):
    if fmt == "WEBP" and not features.check("webp"):
        pytest.skip("Missing WebP codec")

    def blocked(*args, **kwargs):
        pytest.fail("Offline image handling attempted network or subprocess access")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    path = root / "source.dat"
    Image.new("RGB", (80, 40), "green").save(path, format=fmt)
    raw = path.read_bytes()
    result = invoke("import_image", path=path.name, output="photo.png")
    assert result["input_format"] == fmt and result["source"] == "workspace"
    saved = (root / "photo.png").read_bytes()
    assert result["sha256"] == hashlib.sha256(saved).hexdigest()
    assert path.read_bytes() == raw
    with Image.open(BytesIO(saved)) as im:
        assert im.format == "PNG" and im.size == (80, 40) and not im.info
    invoke("import_image", path=path.name, output="photo.png", error="ALREADY_EXISTS")
    invoke("new_document", build="album")
    placed = invoke("place_image", build="album", page=1, path=path.name)
    assert placed["applied_images"][0]["asset"]["sha256"] == result["sha256"]
    path.unlink()
    invoke("add_text", build="album", page=1, text="Pines")


def test_orientation_metadata_alpha_and_trailing_data(root, invoke):
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "metadata-marker"
    source = root / "test.png"
    Image.new("RGBA", (12, 8), (20, 40, 60, 123)).save(source, exif=exif)
    source.write_bytes(source.read_bytes() + b"<script>example</script>")
    result = invoke("import_image", path=source.name, output="clean.png")
    assert result["has_alpha"] and (result["width_px"], result["height_px"]) == (8, 12)
    png = (root / "clean.png").read_bytes()
    assert b"metadata-marker" not in png and b"<script>" not in png
    with Image.open(BytesIO(png)) as im:
        assert im.getpixel((0, 0)) == (20, 40, 60, 123) and not im.getexif()


@pytest.mark.parametrize(
    "data,code",
    [
        (b"<svg onload='example'/>", "UNSUPPORTED_IMAGE_FORMAT"),
        (b"<html>", "UNSUPPORTED_IMAGE_FORMAT"),
        (b"%PDF-1.4", "UNSUPPORTED_IMAGE_FORMAT"),
        (b"II*\x00", "UNSUPPORTED_IMAGE_FORMAT"),
        (b"\x89PNG\r\n\x1a\nbroken", "INVALID_IMAGE"),
        (b"RIFFxxxxWEBPVP8Xxxxx\0\0\0\0\xff\xff\xff\xff\xff\xff", "IMAGE_LIMIT"),
    ],
)
def test_reject_active_unsupported_truncated_or_huge(root, invoke, data, code):
    (root / "misleading.png").write_bytes(data)
    invoke("import_image", path="misleading.png", output="bad.png", error=code)
    assert not (root / "bad.png").exists()


def test_limits_and_animation(root, invoke, picture, monkeypatch):
    spec = dict(path="test.dat", output="view.png")
    path = root / spec["path"]
    first = Image.new("RGB", (30, 30), "white")
    second = Image.new("RGB", (30, 30), "black")
    for fmt in ("GIF", "PNG"):
        first.save(path, format=fmt, save_all=True, append_images=[second], duration=500)
        invoke("import_image", **spec, error="UNSUPPORTED_IMAGE_FORMAT")
    with path.open("wb") as stream:
        stream.truncate(MAX_FILE + 1)
    invoke("import_image", **spec, error="FILE_LIMIT")
    monkeypatch.setattr(images, "MAX_PIXELS", 1)
    invoke("import_image", path=picture, output="view.png", error="IMAGE_LIMIT")
    assert not (root / "view.png").exists()


@pytest.mark.parametrize(
    "link",
    [
        "http://example.com/a.png",
        "file:///image.png",
        "data:text/html,example",
        "https://user@example.com/image.png",
        "https://example.com:444/a",
        "https://example.com/x#fragment",
        "https://example.com/\\bad",
        "https://example.com/\r\nx",
        "https://localhost/x",
        "https://printer.local/a",
        "https://127.0.0.1/a",
        "https://2130706433/a",
        "https://0x7f000001/a",
        "https://10.0.0.1/a",
        "https://169.254.169.254/a",
        "https://100.64.0.1/a",
        "https://[::1]/a",
        "https://[::ffff:7f00:1]/a",
        "https://[fe80::1%25en0]/a",
        "https://[64:ff9b::7f00:1]/x",
        "https://[fc00::1]/x",
        "https://224.0.0.1/a",
    ],
)
def test_block_before_network(invoke, root, monkeypatch, link):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("Unexpected fetch"))
    err = invoke(
        "import_image_url", output="bad.png", url=link, allow_remote=True, error="UNSAFE_IMAGE_URL"
    )
    assert link not in json.dumps(err) and not (root / "bad.png").exists()


def test_no_consent_or_existing_output_never_connects(invoke, monkeypatch, picture):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("Unexpected fetch"))
    spec = dict(url="https://example.org/test.png", allow_remote=True)
    invoke("import_image_url", url=spec["url"], output="ok.png", error="REMOTE_DISABLED")
    invoke("import_image_url", **spec, output=picture, error="ALREADY_EXISTS")
    invoke("import_image_url", **spec, output="../other.png", error="UNSAFE_PATH")
    invoke("import_image_url", **spec, output="other.jpg", error="INVALID_ARGUMENT")


def test_only_opted_in_stdio_exposes_network_tool(root, picture):
    async def run():
        async with server(root, "--allow-remote-images") as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert tools["import_image_url"].annotations.open_world_hint
            assert not tools["import_image"].annotations.open_world_hint
            await call(
                session,
                "import_image_url",
                url="https://example.org/test.png",
                output="demo.png",
                error="REMOTE_DISABLED",
            )
            result = await call(session, "import_image", path=picture, output="demo.png")
            assert result["width_px"] == 240 and result["format"] == "PNG"

    asyncio.run(run())


def test_dns_mixed_response_and_pinned_numeric_connection(monkeypatch):
    public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
    dns = MagicMock(side_effect=[[public, private], [public], [private]])
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    with pytest.raises(Problem) as err:
        remote_image.public_address("example.org")
    assert err.value.code == "UNSAFE_IMAGE_URL"
    raw = MagicMock()
    monkeypatch.setattr(socket, "socket", lambda *args: raw)
    context = ssl.create_default_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    wrap = MagicMock()
    monkeypatch.setattr(context, "wrap_socket", wrap)
    conn = remote_image.PinnedHTTPS("example.org", context=context)
    conn.connect()
    sock = raw.__enter__.return_value
    sock.connect.assert_called_once_with(public[-1])
    wrap.assert_called_once_with(sock, server_hostname="example.org")
    assert dns.call_count == 2


def response(data=b"", status=200, media="image/png", **headers):
    result = MagicMock(status=status)
    result.headers = Message()
    result.headers["Content-Type"] = media
    for key, value in headers.items():
        result.headers[key] = value
    result.read = BytesIO(data).read
    return result


@pytest.mark.parametrize(
    "reply,code",
    [
        (response(status=302, Location="https://localhost/image"), "IMAGE_REDIRECT"),
        (response(status=307, Location="http://example.org/"), "IMAGE_REDIRECT"),
        (response(status=404), "IMAGE_HTTP_ERROR"),
        (response(media="image/svg+xml"), "UNSUPPORTED_IMAGE_FORMAT"),
        (response(media="text/html"), "UNSUPPORTED_IMAGE_FORMAT"),
        (response(**{"Content-Encoding": "gzip"}), "INVALID_IMAGE"),
        (response(**{"Content-Length": "2"}), "IMAGE_HTTP_ERROR"),
        (response(**{"Content-Length": str(MAX_FILE + 1)}), "FILE_LIMIT"),
    ],
)
def test_fail_closed_on_redirect_or_malformed_response(reply, code):
    with pytest.raises(Problem) as err:
        remote_image.read_body(reply)
    assert err.value.code == code


def test_streamed_size_and_misleading_mime(monkeypatch):
    monkeypatch.setattr(remote_image, "MAX_FILE", 30)
    with pytest.raises(Problem) as err:
        remote_image.read_body(response(b"x" * 31))
    assert err.value.code == "FILE_LIMIT"
    with pytest.raises(Problem) as err:
        images.normalize(remote_image.read_body(response(b"<svg/>")))
    assert err.value.code == "UNSUPPORTED_IMAGE_FORMAT"


def test_worker_budget_and_private_url_stays_out_of_argv(monkeypatch, invoke):
    def timeout(argv, **kwargs):
        assert kwargs["timeout"] == 12 and "example.org" not in str(argv)
        raise subprocess.TimeoutExpired(argv, timeout=12)

    monkeypatch.setattr(subprocess, "run", timeout)
    error = invoke(
        "import_image_url",
        url="https://example.org/x",
        output="result.png",
        allow_remote=True,
        error="IMAGE_TIMEOUT",
    )
    assert "example.org" not in json.dumps(error)
