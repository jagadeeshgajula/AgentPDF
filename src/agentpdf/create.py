"""Simple structured pages with flowing text and workspace-only raster images."""

from io import BytesIO
from typing import Annotated, Literal

from PIL import Image
from pydantic import Field
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from .errors import Problem
from .limits import MAX_DIMENSION, MAX_PIXELS, OutputBuffer
from .models import Font, Model, PathName, Request, Saved
from .pdfio import count_pages, save
from .workspace import Workspace


class TextBlock(Model):
    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=16_384)
    font: Font = "Helvetica"
    size_pt: float = Field(default=12, ge=6, le=144)
    left_pt: float = Field(default=72, ge=0, le=MAX_DIMENSION)


class ImageBlock(Model):
    kind: Literal["image"]
    path: PathName
    width_pt: float = Field(default=144, gt=0, le=MAX_DIMENSION)
    left_pt: float = Field(default=72, ge=0, le=MAX_DIMENSION)


Block = Annotated[TextBlock | ImageBlock, Field(discriminator="kind")]


class Page(Model):
    width_pt: float = Field(default=612, ge=72, le=MAX_DIMENSION)
    height_pt: float = Field(default=792, ge=72, le=MAX_DIMENSION)
    top_pt: float = Field(default=72, ge=0, le=MAX_DIMENSION)
    blocks: list[Block] = Field(
        default_factory=list,
        max_length=128,
        description="Use an empty list for a blank page. Each text or image is a separate block.",
    )


class Document(Model):
    title: str = Field(default="", max_length=512)
    author: str = Field(default="", max_length=512)
    pages: list[Page] = Field(min_length=1)


def printable(text: str, *, multiline: bool = False) -> str:
    try:
        text.encode("cp1252")
    except UnicodeEncodeError as exc:
        raise Problem("UNSUPPORTED_TEXT", "Standard fonts require WinAnsi text.") from exc
    if not text.strip() or any(not c.isprintable() and not (multiline and c == "\n") for c in text):
        raise Problem("INVALID_ARGUMENT", "Expected nonblank printable text.")
    return text


def fit() -> Problem:
    return Problem(
        "LAYOUT_OVERFLOW", "Block does not fit. Adjust the page, position or block size."
    )


def draw_text(canvas: Canvas, block: TextBlock, y: float, available: float) -> float:
    text = printable(block.text, multiline=True)
    canvas.setFont(block.font, block.size_pt)
    for line in simpleSplit(text, block.font, block.size_pt, available):
        if stringWidth(line, block.font, block.size_pt) > available or y < block.size_pt * 1.25:
            raise fit()
        canvas.drawString(block.left_pt, y - block.size_pt, line)
        y -= block.size_pt * 1.25
    return y


def decode_image(data: bytes, pixels_left: int) -> Image.Image:
    # Only in-memory, decoded pixels reach ReportLab. It never receives a path or URL.
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
            pixels = image.width * image.height
            if pixels > pixels_left:
                raise Problem("IMAGE_LIMIT", "Images exceed 12 million pixels in total.")
            if getattr(image, "is_animated", False):
                raise Problem("INVALID_IMAGE", "Use a single-frame PNG or JPEG.")
            return image.convert("RGBA")
    except Image.DecompressionBombError as exc:
        raise Problem("IMAGE_LIMIT", "Image exceeds the pixel limit.") from exc
    except (Problem, MemoryError):
        raise
    except Exception as exc:
        raise Problem("INVALID_IMAGE", "Expected a decodable local PNG or JPEG.") from exc


def draw_image(
    canvas: Canvas, block: ImageBlock, data: bytes, y: float, available: float, pixels_left: int
) -> tuple[float, int]:
    with decode_image(data, pixels_left) as decoded:
        height = block.width_pt * decoded.height / decoded.width
        if block.width_pt > available or height > y:
            raise fit()
        canvas.drawImage(
            ImageReader(decoded), block.left_pt, y - height, block.width_pt, height, mask="auto"
        )
        return y - height, pixels_left - decoded.width * decoded.height


class Create(Request):
    """Create a one-shot PDF from document.pages. Use new_document for editable drafts when available. A blank page is {"blocks":[]}. For text use {"blocks":[{"kind":"text","text":"Example"}]}. Default 612 by 792 pt. Check the new output with inspect and extract."""

    result_type = Saved
    document: Document
    output: PathName

    def run(self, workspace: Workspace) -> Saved:
        count_pages(len(self.document.pages))
        data = OutputBuffer()
        canvas = Canvas(data, invariant=1, pageCompression=1)
        canvas.setTitle(self.document.title)
        canvas.setAuthor(self.document.author)
        pixels_left = MAX_PIXELS
        for page in self.document.pages:
            canvas.setPageSize((page.width_pt, page.height_pt))
            y = page.height_pt - page.top_pt
            for block in page.blocks:
                available = page.width_pt - block.left_pt
                if available <= 0:
                    raise fit()
                if isinstance(block, TextBlock):
                    y = draw_text(canvas, block, y, available)
                else:
                    y, pixels_left = draw_image(
                        canvas, block, workspace.read(block.path), y, available, pixels_left
                    )
                y -= 8
            canvas.showPage()
        canvas.save()
        return save(workspace, self.output, data.getvalue(), len(self.document.pages))
