"""Single-use HTTPS worker with a hard parent-enforced deadline, including DNS and decoding."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
from urllib.parse import urlsplit

from .errors import Problem
from .images import ImageInfo, normalize
from .limits import MAX_FILE

TOTAL_SECONDS = 12
SOCKET_SECONDS = 5
BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".arpa",
    ".onion",
    ".invalid",
    ".test",
)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def unsafe_url() -> Problem:
    return Problem(
        "UNSAFE_IMAGE_URL",
        "Use a direct, public HTTPS image on port 443 without credentials or fragments.",
    )


def require_public(address: str) -> None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise unsafe_url() from exc
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified or "%" in address:
        raise unsafe_url()
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip not in ipaddress.IPv6Network("2000::/3") or ip.sixtofour or ip.teredo or ip.ipv4_mapped
    ):
        raise unsafe_url()


def target(url: str) -> tuple[str, str]:
    if not re.fullmatch(r"[!-~]{1,2048}", url) or any(c in url for c in "\\#"):
        raise unsafe_url()
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise unsafe_url() from exc
    if (
        parts.scheme != "https"
        or not host
        or len(host) > 253
        or parts.username is not None
        or port not in (None, 443)
        or parts.netloc.endswith(":")
        or "%" in host
        or host.endswith(BLOCKED_SUFFIXES)
        or parts.path.startswith("//")
    ):
        raise unsafe_url()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (
            len(labels) < 2
            or not labels[-1].isalpha()
            or not all(LABEL.fullmatch(label) for label in labels)
        ):
            raise unsafe_url() from None
    else:
        require_public(str(literal))
    path = parts.path or "/"
    return host, path + ("?" + parts.query if parts.query else "")


def public_address(host: str) -> tuple[int, tuple]:
    # Reject the entire DNS answer on any nonpublic record. Connect to this exact numeric
    # sockaddr, preserving the original hostname for certificate verification, SNI and Host.
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not answers:
        raise unsafe_url()
    for family, _, _, _, addr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6) or addr[1] != 443:
            raise unsafe_url()
        require_public(addr[0])
    family, _, _, _, addr = min(answers, key=lambda a: a[0] != socket.AF_INET)
    return family, addr


class PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self) -> None:
        family, addr = public_address(self.host)
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(SOCKET_SECONDS)
            raw.connect(addr)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def read_body(response: http.client.HTTPResponse) -> bytes:
    if 300 <= response.status < 400:
        raise Problem(
            "IMAGE_REDIRECT", "Redirects are disabled. Request the direct final image URL."
        )
    if response.status != 200:
        raise Problem("IMAGE_HTTP_ERROR", "The image server did not return HTTP 200.")
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise Problem("INVALID_IMAGE", "Encoded HTTP responses are unsupported.")
    media = response.headers.get_content_type()
    if media not in {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/bmp",
        "application/octet-stream",
    }:
        raise Problem("UNSUPPORTED_IMAGE_FORMAT", "Expected a supported raster media type.")
    lengths = response.headers.get_all("Content-Length", [])
    if lengths and (
        len(lengths) != 1
        or not re.fullmatch("[0-9]{1,18}", lengths[0])
        or "Transfer-Encoding" in response.headers
    ):
        raise Problem("IMAGE_HTTP_ERROR", "Invalid image length headers.")
    declared = int(lengths[0]) if lengths else None
    if declared is not None and declared > MAX_FILE:
        raise Problem("FILE_LIMIT", "Remote image exceeds 16 MiB.")
    data = response.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise Problem("FILE_LIMIT", "Remote image exceeds 16 MiB.")
    if declared is not None and len(data) != declared:
        raise Problem("IMAGE_HTTP_ERROR", "Incomplete image transfer.")
    return data


def download(url: str) -> bytes:
    host, path = target(url)
    connection = PinnedHTTPS(
        host, port=443, timeout=SOCKET_SECONDS, context=ssl.create_default_context()
    )
    try:
        connection.request(
            "GET",
            path,
            headers={
                "Accept": "image/png,image/jpeg,image/gif,image/webp,image/bmp",
                "Connection": "close",
            },
        )
        with connection.getresponse() as response:
            return read_body(response)
    except TimeoutError as exc:
        raise Problem("IMAGE_TIMEOUT", "Remote image operation timed out.") from exc
    except ssl.SSLError as exc:
        raise Problem(
            "IMAGE_TLS_ERROR", "Could not establish a verified HTTPS connection."
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Problem("IMAGE_NETWORK_ERROR", "Public image request failed.") from exc
    finally:
        connection.close()


def worker() -> None:
    # No URL in argv, diagnostics, filenames or persisted metadata.
    try:
        url = sys.stdin.buffer.read(2049).decode("ascii")
        info, data = normalize(download(url))
        header = info.model_dump_json()
    except Problem as exc:
        data = b""
        header = json.dumps({"code": exc.code, "message": exc.message})
    sys.stdout.buffer.write(header.encode() + b"\n" + data)


def import_https(url: str) -> tuple[ImageInfo, bytes]:
    target(url)
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "agentpdf.remote_image"],
            input=url.encode("ascii"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TOTAL_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise Problem("IMAGE_TIMEOUT", "Remote image operation exceeded 12 seconds.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Problem(
            "IMAGE_WORKER_ERROR", "Could not run the installed AgentPDF image worker."
        ) from exc
    header, _, data = result.stdout.partition(b"\n")
    metadata = json.loads(header)
    if "code" in metadata:
        raise Problem(metadata["code"], metadata["message"])
    return ImageInfo.model_validate(metadata), data


if __name__ == "__main__":
    worker()
