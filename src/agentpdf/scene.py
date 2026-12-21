"""Versioned document source. All layout coordinates are points from the top left."""

import hashlib
import math
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, model_validator
from reportlab.lib.pagesizes import A3, A4, A5, LEGAL, LETTER, landscape, portrait
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from .create import fit
from .errors import Problem
from .images import decode_image
from .limits import MAX_PAGES, MAX_PIXELS, MAX_TEXT, OutputBuffer
from .models import Asset, Model
from .typography import Alignment, DraftFont, Fonts, Size, TextLayout, TextStyle, validate_text

Build = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Paper = Literal["A3", "A4", "A5", "Letter", "Legal"]
Orientation = Literal["portrait", "landscape"]
Margin = Annotated[float, Field(ge=0, le=360)]
Point = Annotated[float, Field(ge=0, le=14400)]
PageNumber = Annotated[int, Field(ge=1, le=MAX_PAGES)]
PageId = Annotated[str, Field(pattern=r"^p[1-9][0-9]{0,5}$")]
ElementId = Annotated[str, Field(pattern=r"^e[1-9][0-9]{0,5}$")]
Text = Annotated[str, Field(min_length=1, max_length=16384)]
Role = Literal["heading", "subheading", "body"]
Length = Annotated[float, Field(ge=1, le=14400)]
Opacity = Annotated[float, Field(gt=0, le=1)]
Angle = Annotated[float, Field(ge=-360, le=360)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
PAPERS = {"A3": A3, "A4": A4, "A5": A5, "Letter": LETTER, "Legal": LEGAL}


class Paragraph(TextStyle):
    id: ElementId
    kind: Literal["text"] = "text"
    role: Role
    text: Text
    color: Color = "#000000"
    left_pt: Point | None = None
    top_pt: Point | None = None


class ImageFrame(Model):
    width_pt: Length = Field(
        default=144, description="Image width in points. Include the requested width explicitly."
    )
    height_pt: Length | None = Field(
        default=None,
        description="Height limit in pt for a proportional fit. Omit to derive from width. Required when stretching.",
    )
    keep_aspect: bool = Field(
        default=True,
        description="Preserve the source aspect ratio by default. Check the resulting bounds in pt.",
    )
    anchor: Alignment = Field(
        default="left",
        description="Horizontal alignment inside margins. Pass center for a centered photo and omit left_pt. Default left.",
    )
    left_pt: Point | None = Field(
        default=None,
        description="Optional absolute x from page edge. Omit for anchors. Zero is outside any positive margin.",
    )
    top_pt: Point | None = Field(
        default=None,
        description="Absolute y down from page top. Must be at least the margin. Omit for automatic flow.",
    )
    opacity: Opacity = Field(default=1, description="Opacity fraction. 1 is opaque, 0.5 is 50%.")


class ImageBox(Model):
    left_pt: Point
    top_pt: Point
    width_pt: float
    height_pt: float
    pixel_width: int
    pixel_height: int


class ImageClip(Model):
    shape: Literal["rectangle", "circle", "none"]
    inset_pt: Point = Field(default=0, description="Trim this many points from all four sides.")
    left_inset_pt: Point | None = None
    right_inset_pt: Point | None = None
    top_inset_pt: Point | None = None
    bottom_inset_pt: Point | None = None

    @model_validator(mode="after")
    def check_shape(self):
        if self.shape == "none" and any(
            (
                self.inset_pt,
                self.left_inset_pt,
                self.top_inset_pt,
                self.right_inset_pt,
                self.bottom_inset_pt,
            )
        ):
            raise ValueError("Clearing a clip does not take insets.")
        return self

    def apply(self, canvas: Canvas, width: float, height: float):
        """Clip in the upright image's own coordinate system, before its rotation."""
        if self.shape == "none":
            return
        left, right, top, bottom = (
            self.inset_pt if edge is None else edge
            for edge in (
                self.left_inset_pt,
                self.right_inset_pt,
                self.top_inset_pt,
                self.bottom_inset_pt,
            )
        )
        w, h = width - left - right, height - top - bottom
        if min(w, h) < 1:
            raise Problem("INVALID_ARGUMENT", "Leave at least one point in each image dimension.")
        path = canvas.beginPath()
        x, y = left - width / 2, bottom - height / 2
        if self.shape == "circle":
            path.circle(x + w / 2, y + h / 2, min(w, h) / 2)
        else:
            path.rect(x, y, w, h)
        canvas.clipPath(path, stroke=0, fill=0)


class PlacedImage(ImageFrame):
    id: ElementId
    kind: Literal["image"] = "image"
    asset: Asset
    rotation_deg: Angle = 0
    clip: ImageClip = Field(default_factory=lambda: ImageClip(shape="none"))
    # A replacement keeps the original frame even when its artwork has a different ratio.
    frame_ratio: float | None = Field(default=None, gt=0)
    # Recomputed for every render, including layout changes and reflow above the image.
    bounds: ImageBox | None = None


class ShapeFrame(Model):
    shape: Literal["rectangle", "ellipse", "circle"]
    left_pt: Point
    top_pt: Point
    width_pt: Length
    height_pt: Length

    @model_validator(mode="after")
    def circular_bounds(self):
        if self.shape == "circle" and self.width_pt != self.height_pt:
            raise ValueError("A circle requires equal width and height.")
        return self


class Shape(ShapeFrame):
    id: ElementId
    kind: Literal["shape"] = "shape"
    color: Color = "#000000"


Element = Annotated[Paragraph | PlacedImage | Shape, Field(discriminator="kind")]


class LinearGradient(Model):
    start_color: Color
    end_color: Color
    direction: Literal["horizontal", "vertical"] = "horizontal"

    @model_validator(mode="after")
    def distinct_colors(self):
        self.start_color = self.start_color.upper()
        self.end_color = self.end_color.upper()
        if self.start_color == self.end_color:
            raise ValueError("Supply two distinct endpoint colors.")
        return self


class Sheet(Model):
    id: PageId
    paper: Paper
    orientation: Orientation
    margin_pt: Margin
    background: Color | LinearGradient | None = None
    elements: list[Element] = Field(default_factory=list, max_length=128)

    @property
    def size(self) -> tuple[float, float]:
        orient = landscape if self.orientation == "landscape" else portrait
        return orient(PAPERS[self.paper])

    def element(self, element_id: str) -> Element:
        for element in self.elements:
            if element.id == element_id:
                return element
        raise Problem(
            "UNKNOWN_ELEMENT",
            "Check this page's element IDs with describe_document.",
            field="element_id",
        )


class LineStyle(Model):
    font: DraftFont = Field(
        default="Helvetica-Bold", description="Exact built-in face for the repeated line."
    )
    size_pt: Size = Field(
        default=10, description="Type size in pt. The margin must be at least twice this size."
    )
    align: Alignment = Field(
        default="left",
        description="Position between margins. Set center explicitly for a centered line.",
    )
    color: Color = Field(default="#000000", description="RGB #RRGGBB. Default black.")


class RunningText(LineStyle):
    text: str = Field(min_length=1, max_length=256)


class Numbering(LineStyle):
    font: DraftFont = Field(
        default="Helvetica",
        description="Exact built-in face for the page numbers. Default regular Helvetica.",
    )
    align: Alignment = "right"
    show_total: bool = Field(
        default=False,
        description="False prints just the number, starting at 1. True prints 'Page 1 of 3'.",
    )

    def label(self, number: int, count: int) -> str:
        return f"Page {number} of {count}" if self.show_total else str(number)


class WatermarkStyle(Model):
    font: DraftFont = "Helvetica-Bold"
    size_pt: Size = 48
    color: Color = "#000000"
    opacity: Opacity = Field(
        default=0.2, description="Fraction from above zero to 1. Use 0.2 for 20%."
    )
    rotation_deg: Angle = Field(
        default=0, description="Clockwise angle in degrees about the page center."
    )


class Watermark(WatermarkStyle):
    text: str = Field(min_length=1, max_length=256)


class Scene(Model):
    format_version: Literal[1] = 1
    build: Build
    title: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1, le=512)
    next_page: int = Field(ge=2, le=1000000)
    next_element: int = Field(default=1, ge=1, le=1000000)
    pages: list[Sheet] = Field(min_length=1, max_length=MAX_PAGES)
    header: RunningText | None = None
    footer: RunningText | None = None
    page_numbers: Numbering | None = None
    watermark: Watermark | None = None

    def page_key(self, index: int) -> str:
        """Cache by everything that affects the appearance of this sheet."""
        digest = hashlib.sha256(self.pages[index].model_dump_json().encode())
        if self.header:
            digest.update(self.header.model_dump_json().encode())
        if self.footer:
            digest.update(b"footer")
            digest.update(self.footer.model_dump_json().encode())
        if self.page_numbers:
            digest.update(b"number")
            digest.update(self.page_numbers.model_dump_json().encode())
            digest.update(self.page_numbers.label(index + 1, len(self.pages)).encode())
        if self.watermark:
            digest.update(b"watermark")
            digest.update(self.watermark.model_dump_json().encode())
        return digest.hexdigest()

    @model_validator(mode="after")
    def unique_ids(self):
        page_ids = [int(page.id[1:]) for page in self.pages]
        element_ids = [int(e.id[1:]) for page in self.pages for e in page.elements]
        for ids, counter in ((page_ids, self.next_page), (element_ids, self.next_element)):
            if len(ids) != len(set(ids)) or max(ids, default=0) >= counter:
                raise ValueError("Inconsistent identity sequence")
        return self

    def page(self, number: int) -> Sheet:
        if not 1 <= number <= len(self.pages):
            raise Problem(
                "PAGE_RANGE", f"Select an existing page from 1 to {len(self.pages)}.", field="page"
            )
        return self.pages[number - 1]

    def new_element_id(self) -> str:
        element_id = f"e{self.next_element}"
        self.next_element += 1
        return element_id


def check_inset(left: float, top: float, margin: float):
    if min(left, top) < margin - 0.0001:
        raise Problem(
            "LAYOUT_OVERFLOW",
            f"Absolute left_pt and top_pt must each be at least {margin:g} pt on this sheet. "
            "Omit explicit offsets to use the margin and automatic flow.",
        )


def rgb(color: str) -> tuple[float, float, float]:
    red, green, blue = bytes.fromhex(color[1:])
    return red / 255, green / 255, blue / 255


def draw_background(canvas: Canvas, sheet: Sheet):
    background = sheet.background
    if isinstance(background, LinearGradient):
        width, height = sheet.size
        bounds = (0, height, 0, 0) if background.direction == "vertical" else (0, 0, width, 0)
        canvas.linearGradient(*bounds, [rgb(background.start_color), rgb(background.end_color)])
    elif background is not None:
        canvas.setFillColorRGB(*rgb(background))
        canvas.rect(0, 0, *sheet.size, stroke=0, fill=1)


def draw_watermark(canvas: Canvas, sheet: Sheet, mark: Watermark, fonts: Fonts):
    layout = TextLayout(fonts, TextStyle(font=mark.font, size_pt=mark.size_pt))
    line = layout.line(validate_text(mark.text))
    width, height = sheet.size
    baseline = (line.descent - line.ascent) / 2
    # Allow for accent marks, descenders and small glyph overhangs when rotating.
    span = line.extent + 0.25 * mark.size_pt
    line_height = max(1.6 * mark.size_pt, line.ascent + line.descent)
    angle = math.radians(mark.rotation_deg)
    cosine, sine = abs(math.cos(angle)), abs(math.sin(angle))
    if (
        span * cosine + line_height * sine > width - 2 * sheet.margin_pt
        or span * sine + line_height * cosine > height - 2 * sheet.margin_pt
    ):
        raise Problem(
            "LAYOUT_OVERFLOW", "Shorten the watermark or reduce its size to fit the margins."
        )
    canvas.saveState()
    canvas.translate(width / 2, height / 2)
    canvas.rotate(-mark.rotation_deg)
    canvas.setFillColorRGB(*rgb(mark.color))
    canvas.setFillAlpha(mark.opacity)
    layout.draw(canvas, line, -line.extent / 2 + line.left_overhang, baseline)
    canvas.restoreState()


def draw_margin_text(
    canvas: Canvas,
    sheet: Sheet,
    line: RunningText,
    fonts: Fonts,
    *,
    top: bool,
    occupied: tuple[float, float] | None = None,
) -> tuple[float, float]:
    layout = TextLayout(fonts, TextStyle(font=line.font, size_pt=line.size_pt))
    shaped = layout.line(validate_text(line.text))
    width, height = sheet.size
    margin = sheet.margin_pt
    extent = shaped.extent
    remaining = width - 2 * margin - extent
    if remaining < 0 or margin < max(line.size_pt * 2, shaped.ascent + shaped.descent):
        raise Problem(
            "LAYOUT_OVERFLOW",
            "Shorten the margin text or allow a margin of at least twice its font size.",
        )
    left = margin + {"left": 0, "center": remaining / 2, "right": remaining}[line.align]
    right = left + extent
    if occupied and left < occupied[1] + 4 and right + 4 > occupied[0]:
        raise Problem(
            "LAYOUT_OVERFLOW",
            "Leave at least four points between the footer and page number. Change alignment or shorten the footer.",
        )
    midpoint = height - margin / 2 if top else margin / 2
    baseline = midpoint - min(line.size_pt * 0.35, margin / 2 - shaped.descent)
    canvas.setFillColorRGB(*rgb(line.color))
    layout.draw(canvas, shaped, left + shaped.left_overhang, baseline)
    return left, right


def draw_paragraph(
    canvas: Canvas, sheet: Sheet, item: Paragraph, cursor: float, fonts: Fonts
) -> float:
    width, height = sheet.size
    margin = sheet.margin_pt
    left = margin if item.left_pt is None else item.left_pt
    top = cursor if item.top_pt is None else item.top_pt
    available = width - left - margin
    check_inset(left, top, margin)
    if available <= 0:
        raise fit()
    layout = TextLayout(fonts, item)
    leading = item.size_pt * item.line_spacing
    end = top
    canvas.saveState()
    canvas.setFillColorRGB(*rgb(item.color))
    canvas.setStrokeColorRGB(*rgb(item.color))
    for index, (line, wrapped) in enumerate(layout.wrap(item.text, available)):
        remaining = available - line.extent
        if remaining < -0.001:
            raise fit()
        offset = {"left": 0, "justify": 0, "right": remaining, "center": remaining / 2}[item.align]
        extra = (
            remaining / line.spaces if item.align == "justify" and wrapped and line.spaces else 0
        )
        baseline = top + item.size_pt + index * leading
        descent = line.descent
        if item.underline:
            descent = max(0.12 * item.size_pt, descent + 0.04 * item.size_pt) + max(
                0.25, item.size_pt / 40
            )
        end = max(end, top + (index + 1) * leading, baseline + descent)
        if baseline - line.ascent < margin - 0.001 or end > height - margin + 0.001:
            raise fit()
        layout.draw(
            canvas, line, left + offset + line.left_overhang, height - baseline, extra=extra
        )
    canvas.restoreState()
    return max(cursor, end + 10)


def check_frame(sheet: Sheet, left: float, top: float, width: float, height: float):
    margin = sheet.margin_pt
    check_inset(left, top, margin)
    if (
        left + width > sheet.size[0] - margin + 0.0001
        or top + height > sheet.size[1] - margin + 0.0001
    ):
        raise fit()


def draw_shape(canvas: Canvas, sheet: Sheet, item: Shape, cursor: float) -> float:
    left, top, width, height = item.left_pt, item.top_pt, item.width_pt, item.height_pt
    check_frame(sheet, left, top, width, height)
    bottom = sheet.size[1] - top - height
    canvas.setFillColorRGB(*rgb(item.color))
    if item.shape == "rectangle":
        canvas.rect(left, bottom, width, height, stroke=0, fill=1)
    else:
        canvas.ellipse(left, bottom, left + width, bottom + height, stroke=0, fill=1)
    return max(cursor, top + height + 10)


def image_size(item: PlacedImage, pixels: tuple[int, int]) -> tuple[float, float]:
    width, height = item.width_pt, item.height_pt
    if item.keep_aspect:
        ratio = item.frame_ratio or pixels[0] / pixels[1]
        if height is not None and height * ratio < width:
            width = height * ratio
        else:
            height = width / ratio
    elif height is None:
        raise Problem("INVALID_ARGUMENT", "Supply height_pt to stretch an image.")
    return width, height


def image_box(
    sheet: Sheet,
    item: PlacedImage,
    cursor: float,
    pixels: tuple[int, int],
    size: tuple[float, float],
) -> ImageBox:
    """Resolve anchors against the entire rotated image, including its outermost corners."""
    if item.left_pt is not None and item.anchor != "left":
        raise Problem("INVALID_ARGUMENT", "Use left_pt or a center/right anchor separately.")
    page_width = sheet.size[0]
    margin = sheet.margin_pt
    radians = math.radians(item.rotation_deg)
    cosine, sine = abs(math.cos(radians)), abs(math.sin(radians))
    width = round(size[0] * cosine + size[1] * sine, 8)
    height = round(size[0] * sine + size[1] * cosine, 8)
    left = item.left_pt
    if left is None:
        left = {
            "left": margin,
            "center": (page_width - width) / 2,
            "right": page_width - margin - width,
        }[item.anchor]
    top = cursor if item.top_pt is None else item.top_pt
    check_frame(sheet, left, top, width, height)
    return ImageBox(
        left_pt=left,
        top_pt=top,
        width_pt=width,
        height_pt=height,
        pixel_width=pixels[0],
        pixel_height=pixels[1],
    )


def draw_picture(
    canvas: Canvas, sheet: Sheet, item: PlacedImage, cursor: float, data: bytes, pixels_left: int
) -> tuple[float, int]:
    with decode_image(data, pixels_left) as image:
        width, height = image_size(item, image.size)
        box = image_box(sheet, item, cursor, image.size, (width, height))
        item.bounds = box
        canvas.saveState()
        canvas.setFillAlpha(item.opacity)
        canvas.translate(
            box.left_pt + box.width_pt / 2,
            sheet.size[1] - box.top_pt - box.height_pt / 2,
        )
        canvas.rotate(-item.rotation_deg)
        item.clip.apply(canvas, width, height)
        if item.frame_ratio is not None and item.keep_aspect:
            scale = min(width / image.width, height / image.height)
            width, height = image.width * scale, image.height * scale
        canvas.drawImage(ImageReader(image), -width / 2, -height / 2, width, height, mask="auto")
        canvas.restoreState()
        return max(
            cursor, box.top_pt + box.height_pt + 10
        ), pixels_left - image.width * image.height


def render(scene: Scene, read_asset: Callable[[Asset], bytes]) -> bytes:
    """Render every page to a single immutable PDF. Raster work happens only on demand."""
    text_length = sum(
        len(e.text) for page in scene.pages for e in page.elements if isinstance(e, Paragraph)
    )
    for line in (scene.header, scene.footer, scene.watermark):
        if line:
            text_length += len(scene.pages) * len(line.text)
    if scene.page_numbers:
        count = len(scene.pages)
        text_length += sum(len(scene.page_numbers.label(n, count)) for n in range(1, count + 1))
    if text_length > MAX_TEXT:
        raise Problem("TEXT_LIMIT", "The document exceeds 65,536 text characters.")
    data = OutputBuffer()
    canvas = Canvas(data, invariant=1, pageCompression=1, pdfVersion=(1, 4))
    canvas.setTitle(validate_text(scene.title))
    canvas.setAuthor("AgentPDF")
    fonts = Fonts(read_asset)
    pixels_left = MAX_PIXELS
    for number, sheet in enumerate(scene.pages, 1):
        if min(sheet.size) - 2 * sheet.margin_pt < 12:
            raise Problem("LAYOUT_OVERFLOW", "Margins leave too little room on the page.")
        canvas.setPageSize(sheet.size)
        draw_background(canvas, sheet)
        if scene.watermark:
            draw_watermark(canvas, sheet, scene.watermark, fonts)
        if scene.header:
            draw_margin_text(canvas, sheet, scene.header, fonts, top=True)
        cursor = sheet.margin_pt
        for item in sheet.elements:
            if isinstance(item, Paragraph):
                cursor = draw_paragraph(canvas, sheet, item, cursor, fonts)
            elif isinstance(item, Shape):
                cursor = draw_shape(canvas, sheet, item, cursor)
            else:
                cursor, pixels_left = draw_picture(
                    canvas, sheet, item, cursor, read_asset(item.asset), pixels_left
                )
        occupied = None
        if scene.footer:
            occupied = draw_margin_text(canvas, sheet, scene.footer, fonts, top=False)
        if scene.page_numbers:
            options = scene.page_numbers
            label = RunningText(
                text=options.label(number, len(scene.pages)),
                **options.model_dump(exclude={"show_total"}),
            )
            draw_margin_text(canvas, sheet, label, fonts, top=False, occupied=occupied)
        canvas.showPage()
    fonts.embed(canvas)
    canvas.save()
    return data.getvalue()
