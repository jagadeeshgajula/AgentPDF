"""Bounded, in-memory PDF parsing and copying. Never pass a user filename to pypdf."""

import math
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from io import BytesIO

from pypdf import PageObject, PdfReader, PdfWriter, apply_configuration
from pypdf.errors import FileNotDecryptedError, LimitReachedError, ParseError, PdfReadError

from .errors import Problem
from .limits import MAX_DIMENSION, MAX_FILE, MAX_PAGES, MIB, OutputBuffer
from .models import Dimensions, Saved
from .workspace import Workspace

# The viewer and object inspector share PDFium, which must be used serially.
PDFIUM_LOCK = threading.Lock()


class PlainReader(PdfReader):
    # pypdf 7.4.2 calls this hook even for password=None to try the empty password.
    # Reject at trailer detection, before any password verification or decryption.
    def _handle_encryption(self, password: str | bytes | None) -> None:
        raise Problem(
            "ENCRYPTED_PDF",
            "Encryption detected. Password requirement unknown. Supply an authorized unencrypted PDF.",
        )


@contextmanager
def parsing() -> Iterator[None]:
    """Keep parser failures separate from filesystem errors and user validation."""
    try:
        yield
    except (Problem, MemoryError, RecursionError, PermissionError):
        raise
    except LimitReachedError as exc:
        raise Problem("RESOURCE_LIMIT", "PDF exceeds the parser's resource limits.") from exc
    except FileNotDecryptedError as exc:
        raise Problem(
            "PASSWORD_REQUIRED",
            "Reader reported protected content. Supply an authorized unencrypted PDF.",
        ) from exc
    except (PdfReadError, ParseError, ValueError, KeyError, IndexError) as exc:
        raise Problem("MALFORMED_PDF", "Could not parse this PDF or its page contents.") from exc
    except Exception as exc:
        raise Problem(
            "PDF_PROCESSING_ERROR", "PDF processing failed. The cause is unverified."
        ) from exc


def parser_limits():
    return apply_configuration(
        maximum_declared_stream_length=MAX_FILE,
        array_based_stream_maximum_output_length=MAX_FILE,
        lzw_maximum_output_length=MAX_FILE,
        run_length_maximum_output_length=MAX_FILE,
        zlib_maximum_output_length=MAX_FILE,
        brotli_maximum_output_length=MAX_FILE,
        ascii85_maximum_output_length=MAX_FILE,
        image_maximum_buffer_size=MAX_FILE,
        stream_decoding_work_maximum_length=64 * MIB,
        stream_parsing_work_maximum_count=250_000,
        page_tree_maximum_entries=4 * MAX_PAGES,
        page_tree_maximum_page_entries=8 * MAX_PAGES,
        xform_maximum_invocations_per_extraction=500,
        disable_legacy_handling=True,
        jbig2dec_binary=None,
    )


def count_pages(n: int) -> None:
    if n > MAX_PAGES:
        raise Problem("PAGE_LIMIT", f"A PDF may contain at most {MAX_PAGES} pages.")
    if n < 1:
        raise Problem("EMPTY_DOCUMENT", "A PDF must contain at least one page.")


def dimensions(page: PageObject, index: int) -> Dimensions:
    unit = float(page.user_unit)
    width = float(page.mediabox.width) * unit
    height = float(page.mediabox.height) * unit
    rotation = page.rotation % 360
    if rotation % 90 or not all(math.isfinite(d) and d > 0 for d in (width, height, unit)):
        raise Problem("MALFORMED_PDF", "Invalid page geometry or rotation.")
    if max(width, height) > MAX_DIMENSION:
        raise Problem("PAGE_SIZE_LIMIT", f"Maximum page dimension is {MAX_DIMENSION} points.")
    if rotation in (90, 270):
        width, height = height, width
    return Dimensions(page=index, width_pt=width, height_pt=height, rotation=rotation)


def load(workspace: Workspace, path: str) -> PlainReader:
    return read_pdf(workspace.read(path))


def read_pdf(data: bytes) -> PlainReader:
    """Parse an already bounded file or an immutable journal snapshot."""
    with parsing():
        reader = PlainReader(
            BytesIO(data),
            strict=True,
            xref_stream_maximum_entries=100_000,
            xref_rebuild_maximum_entries=100_000,
        )
        if reader.is_encrypted:
            raise Problem("ENCRYPTED_PDF", "Encrypted PDFs are unsupported.")
        declared = int(reader.root_object["/Pages"]["/Count"])
        if declared > MAX_PAGES:
            count_pages(declared)
        actual = len(reader.pages)
        if actual > MAX_PAGES:
            count_pages(actual)
        if actual == 0 or declared != actual:
            raise Problem("MALFORMED_PDF", "Invalid page tree or page count.")
        for index, page in enumerate(reader.pages, 1):
            dimensions(page, index)
        return reader


def selected(total: int, pages: list[int] | None) -> list[int]:
    if pages is None:
        return list(range(1, total + 1))
    if any(p < 1 or p > total for p in pages):
        raise Problem("PAGE_RANGE", f"Page numbers must be between 1 and {total}.")
    if len(pages) != len(set(pages)):
        raise Problem("DUPLICATE_PAGE", "Specify each page only once.")
    return pages


def copy_pages(pages: Sequence[PageObject]) -> PdfWriter:
    count_pages(len(pages))
    writer = PdfWriter()
    with parsing():
        for page in pages:
            # Page copies deliberately omit actions, annotations and file attachments.
            writer.add_page(page, excluded_keys=("/Annots", "/AA", "/B", "/AF", "/PresSteps"))
    return writer


def encode(writer: PdfWriter) -> bytes:
    data = OutputBuffer()
    with parsing():
        writer.write(data)
    return data.getvalue()


def save(workspace: Workspace, output: str, data: bytes, count: int) -> Saved:
    workspace.write_pdf(output, data)
    return Saved(output=output, page_count=count, bytes=len(data))
