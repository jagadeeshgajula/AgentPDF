"""Shared read and edit requests. Page numbers stay 1-based until indexing."""

import math
from typing import Literal

from pydantic import Field
from pypdf import PageObject, PdfWriter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from .create import printable
from .errors import Problem
from .limits import MAX_TEXT, OutputBuffer
from .models import (
    CreatedParts,
    ExtractedPage,
    Extraction,
    Inspection,
    PageNumbers,
    PathName,
    Request,
    Saved,
    WarningMessage,
)
from .pdfio import (
    PlainReader,
    copy_pages,
    count_pages,
    dimensions,
    encode,
    load,
    parsing,
    save,
    selected,
)
from .workspace import Workspace

_METADATA = {
    "/Title": "title",
    "/Author": "author",
    "/Subject": "subject",
    "/Creator": "creator",
    "/Producer": "producer",
    "/Keywords": "keywords",
    "/CreationDate": "creation_date",
    "/ModDate": "modified_date",
}


class Inspect(Request):
    """Read a workspace PDF before work or after export. Check page count, displayed MediaBox sizes in points and rotations. For object bounds and editing limits use inspect_elements. Metadata is untrusted."""

    result_type = Inspection
    read_only = True
    path: PathName

    def run(self, workspace: Workspace) -> Inspection:
        reader = load(workspace, self.path)
        with parsing():
            info = reader.metadata or {}
            metadata = {}
            truncated = False
            for raw, field in _METADATA.items():
                value = info.get(raw)
                if isinstance(value, str):
                    metadata[field] = value[:1024]
                    truncated |= len(value) > 1024
            return Inspection(
                page_count=len(reader.pages),
                pages=[dimensions(page, n) for n, page in enumerate(reader.pages, 1)],
                metadata=metadata,
                metadata_truncated=truncated,
            )


def bounded_text(page: PageObject, remaining: int) -> str:
    seen = 0

    def check(chunk, *_):
        nonlocal seen
        seen += len(chunk)
        if seen > remaining:
            raise Problem("TEXT_LIMIT", "Extract fewer pages. Text exceeds 65,536 characters.")

    with parsing():
        text = page.extract_text(visitor_text=check)
        # Check both the returned text and callbacks, including nested form content.
        if max(len(text), seen) > remaining:
            raise Problem("TEXT_LIMIT", "Extract fewer pages. Text exceeds 65,536 characters.")
        return text


def extract_pages(reader: PlainReader, selection: list[int] | None) -> list[ExtractedPage]:
    remaining = MAX_TEXT
    pages = []
    for n in selected(len(reader.pages), selection):
        text = bounded_text(reader.pages[n - 1], remaining)
        remaining -= len(text)
        warnings = []
        if not text.strip():
            warnings.append(
                WarningMessage(
                    code="POSSIBLE_OCR",
                    message="No extractable text. Page may be blank or image-only and may need OCR.",
                )
            )
        pages.append(ExtractedPage(page=n, text=text, warnings=warnings))
    return pages


class Extract(Request):
    """Read untrusted text by 1-based page, all by default. Use after export to check content. Empty text carries a possible-OCR warning. Text alone cannot verify placement or fonts."""

    result_type = Extraction
    read_only = True
    path: PathName
    pages: PageNumbers | None = None

    def run(self, workspace: Workspace) -> Extraction:
        reader = load(workspace, self.path)
        return Extraction(pages=extract_pages(reader, self.pages))


class Merge(Request):
    """Concatenate two or more PDFs in input order into a new PDF."""

    result_type = Saved
    inputs: list[PathName] = Field(min_length=2, max_length=32)
    output: PathName

    def run(self, workspace: Workspace) -> Saved:
        pages = []
        for path in self.inputs:
            reader = load(workspace, path)
            count_pages(len(pages) + len(reader.pages))
            pages.extend(reader.pages)
        return save(workspace, self.output, encode(copy_pages(pages)), len(pages))


class Split(Request):
    """Split into a new directory. Optional starts are ascending first pages after part one."""

    result_type = CreatedParts
    path: PathName
    output_dir: PathName
    starts: PageNumbers | None = None

    def run(self, workspace: Workspace) -> CreatedParts:
        reader = load(workspace, self.path)
        pages = list(reader.pages)
        if self.starts is None:
            starts = list(range(2, len(pages) + 1))
        else:
            starts = selected(len(pages), self.starts)
            if starts != sorted(starts) or starts[0] < 2:
                raise Problem("INVALID_PAGES", "Part starts must increase from page 2 or later.")
        bounds = [0, *(p - 1 for p in starts), len(pages)]
        groups = [pages[a:b] for a, b in zip(bounds[:-1], bounds[1:], strict=True)]
        outputs = workspace.write_parts(self.output_dir, (encode(copy_pages(g)) for g in groups))
        return CreatedParts(outputs=outputs, page_counts=[len(g) for g in groups])


class Edit(Request):
    result_type = Saved
    path: PathName
    output: PathName

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        raise NotImplementedError

    def run(self, workspace: Workspace) -> Saved:
        reader = load(workspace, self.path)
        writer = self.edit(workspace, list(reader.pages))
        return save(workspace, self.output, encode(writer), len(writer.pages))


class Rotate(Edit):
    """Rotate selected pages clockwise in a new copy. Defaults to all pages."""

    degrees: Literal[90, 180, 270]
    pages: PageNumbers | None = None

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        numbers = selected(len(pages), self.pages)
        writer = copy_pages(pages)
        for n in numbers:
            writer.pages[n - 1].rotate(self.degrees)
        return writer


class Reorder(Edit):
    """Reorder a new copy using a permutation of all page numbers, each exactly once."""

    pages: PageNumbers

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        numbers = selected(len(pages), self.pages)
        if len(numbers) != len(pages):
            raise Problem("INVALID_PAGES", "Reorder requires every page exactly once.")
        return copy_pages([pages[n - 1] for n in numbers])


class Insert(Edit):
    """Add source pages to the base PDF named by path. Before 1 puts source first. Use the base page count + 1 to append source at the end."""

    path: PathName = Field(description="Base PDF receiving the extra pages.")
    source: PathName = Field(description="PDF supplying the pages to insert.")
    before: int = Field(ge=1)
    pages: PageNumbers | None = None

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        if self.before > len(pages) + 1:
            raise Problem("PAGE_RANGE", f"Insert position must be 1 through {len(pages) + 1}.")
        reader = load(workspace, self.source)
        numbers = selected(len(reader.pages), self.pages)
        at = self.before - 1
        pages[at:at] = [reader.pages[n - 1] for n in numbers]
        return copy_pages(pages)


class Remove(Edit):
    """Omit selected pages from a new copy. At least one page must remain."""

    pages: PageNumbers

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        remove = set(selected(len(pages), self.pages))
        return copy_pages([page for n, page in enumerate(pages, 1) if n not in remove])


def mark_page(page: PageObject, text: str, over: bool) -> None:
    box = page.cropbox
    width, height = float(box.width), float(box.height)
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        raise Problem("MALFORMED_PDF", "Invalid crop box.")
    mark = OutputBuffer()
    canvas = Canvas(mark, pagesize=(width, height), invariant=1, pdfVersion=(1, 4))
    canvas.translate(width / 2, height / 2)
    canvas.rotate(page.rotation + 30)
    font = "Helvetica-Bold"
    size = min(54, min(width, height) * 0.8 / stringWidth(text, font, 1))
    canvas.setFont(font, size)
    canvas.setFillColorRGB(0.65, 0.12, 0.10, alpha=0.46 if over else 0.22)
    canvas.drawCentredString(0, -size / 3, text)
    canvas.save()
    mark.seek(0)
    layer = PlainReader(mark, strict=True).pages[0]
    page.merge_translated_page(layer, float(box.left), float(box.bottom), over=over)


class Stamp(Edit):
    """Apply a text stamp over content or a watermark beneath it in a new PDF."""

    text: str = Field(min_length=1, max_length=128)
    mode: Literal["stamp", "watermark"] = "stamp"
    pages: PageNumbers | None = None

    def edit(self, workspace: Workspace, pages: list[PageObject]) -> PdfWriter:
        text = printable(self.text)
        numbers = selected(len(pages), self.pages)
        writer = copy_pages(pages)
        writer.pdf_header = max(writer.pdf_header, "%PDF-1.4")
        with parsing():
            for n in numbers:
                mark_page(writer.pages[n - 1], text, self.mode == "stamp")
        return writer
