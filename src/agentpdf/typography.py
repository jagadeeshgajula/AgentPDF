"""Shared styles and line composition for editable paragraphs, headers and footers."""

import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib.resources import files
from typing import Annotated, Literal

from pydantic import Field, model_validator
from reportlab.pdfbase.pdfmetrics import getAscentDescent, stringWidth
from reportlab.pdfgen.canvas import Canvas

from .create import fit, printable
from .errors import Problem
from .fontpdf import Cluster, EmbeddedFont, Face, inspect_font
from .models import Asset, Font, FontId, Model

Size = Annotated[float, Field(ge=6, le=144)]
Alignment = Literal["left", "center", "right"]
TextAlignment = Literal[Alignment, "justify"]
LetterSpacing = Annotated[float, Field(ge=-6, le=72)]
LineSpacing = Annotated[float, Field(ge=1, le=5)]
Family = Literal["Helvetica", "Times", "Courier", "Noto Sans Telugu"]
FontLicense = Literal["OFL-1.1", "permitted-by-owner"]
DraftFont = Literal[
    Font,
    "Helvetica-Oblique",
    "Helvetica-BoldOblique",
    "Times-Italic",
    "Times-BoldItalic",
    "Courier-Oblique",
    "Courier-BoldOblique",
    "NotoSansTelugu-Regular",
    "NotoSansTelugu-Bold",
]
# Each row is regular, bold, italic, bold italic. Noto has a weight axis but no italic axis.
FACES = {
    "Helvetica": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"),
    "Times": ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
    "Courier": ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique"),
    "Noto Sans Telugu": ("NotoSansTelugu-Regular", "NotoSansTelugu-Bold"),
}
TELUGU = re.compile(r"[\u0c00-\u0c7f\u200c\u200d]+|[^\u0c00-\u0c7f\u200c\u200d]+")
MAX_FACES = 8


def validate_text(text: str, *, multiline: bool = False) -> str:
    if not text.strip():
        raise Problem("INVALID_ARGUMENT", "Expected nonblank printable text.")
    for index, char in enumerate(text):
        if multiline and char == "\n":
            continue
        if char in "\u200c\u200d" and index and text[index - 1] == "\u0c4d":
            continue
        if not char.isprintable():
            raise Problem("INVALID_ARGUMENT", "Expected printable text without control characters.")
        if unicodedata.bidirectional(char) in {"R", "AL", "AN"}:
            raise Problem("UNSUPPORTED_TEXT", "Draft text currently requires left-to-right script.")
    return text


class TextStyle(Model):
    font: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,63}$")
    font_family: str = Field(default="", max_length=80)
    font_asset: Asset | None = None
    font_id: FontId | None = None
    font_license: FontLicense | None = None
    size_pt: Size
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strikethrough: bool = False
    char_spacing_pt: LetterSpacing = 0
    line_spacing: LineSpacing = 1.3
    align: TextAlignment = "left"
    fallback_fonts: list[str] = Field(default_factory=list, max_length=2)
    simulated_styles: list[Literal["bold", "italic"]] = Field(default_factory=list, max_length=2)

    def select_face(self, name: str):
        for family, faces in FACES.items():
            if name in faces:
                position = faces.index(name)
                self.font = name
                self.font_family = family
                self.bold = position in (1, 3)
                self.italic = position >= 2
                self.font_asset = None
                self.font_id = None
                self.font_license = None
                return
        raise ValueError("Unknown draft face.")

    def resolve_face(self):
        if self.font_asset is None:
            faces = FACES[self.font_family]
            use_italic = self.italic and len(faces) == 4
            self.font = faces[int(self.bold) + 2 * int(use_italic)]

    @model_validator(mode="after")
    def validate_style(self):
        if self.font_id and (
            self.font_asset is None or self.font_id.partition("-")[2] != self.font_asset.sha256
        ):
            raise ValueError("The catalog ID must match the saved font.")
        if (self.font_asset is None) != (self.font_license is None):
            raise ValueError("A custom face requires a license declaration.")
        if not self.font_family and self.font_asset is None:
            # Version 1 paragraphs stored only the exact face name.
            self.select_face(self.font)
        if self.font_asset is None:
            if self.font_family not in FACES:
                raise ValueError("Unknown draft family.")
            self.resolve_face()
        if self.char_spacing_pt < -0.2 * self.size_pt:
            raise ValueError("Character spacing is too tight for this size.")
        return self


class Fonts:
    """One font set per PDF. Neither native fonts nor private assets enter global caches."""

    def __init__(self, read_asset: Callable[[Asset], bytes]):
        self.read_asset = read_asset
        self.faces: dict[str, EmbeddedFont] = {}
        self.noto: Face | None = None

    def add(self, key: str, face: Face, weight: int | None = None) -> EmbeddedFont:
        if len(self.faces) >= MAX_FACES:
            raise Problem("FONT_LIMIT", "Use at most eight embedded faces in one draft.")
        font = EmbeddedFont(face, f"AP{len(self.faces) + 1}", weight=weight)
        self.faces[key] = font
        return font

    def telugu(self, bold: bool) -> EmbeddedFont:
        key = "telugu-bold" if bold else "telugu"
        if key not in self.faces:
            if self.noto is None:
                data = files("agentpdf").joinpath("fonts", "NotoSansTelugu.ttf").read_bytes()
                self.noto = inspect_font(data, bundled=True)
            return self.add(key, self.noto, 700 if bold else 400)
        return self.faces[key]

    def primary(self, style: TextStyle) -> EmbeddedFont | None:
        asset = style.font_asset
        if asset is None:
            return self.telugu(style.bold) if style.font_family == "Noto Sans Telugu" else None
        if asset.sha256 not in self.faces:
            self.add(
                asset.sha256, inspect_font(self.read_asset(asset), license_id=style.font_license)
            )
        font = self.faces[asset.sha256]
        if style.font != font.name or style.font_family != font.face.family:
            raise Problem("INVALID_BUILD", "The saved font does not match its asset.")
        if style.font_id and (style.bold, style.italic) != (font.face.bold, font.face.italic):
            raise Problem("FONT_STYLE_UNAVAILABLE", "Select the exact style ID from list_fonts.")
        if (font.face.bold and not style.bold) or (font.face.italic and not style.italic):
            raise Problem("FONT_STYLE_UNAVAILABLE", "Select a matching regular font file.")
        return font

    def embed(self, canvas: Canvas):
        for face in self.faces.values():
            face.embed(canvas)


@dataclass
class Run:
    text: str
    width: float
    ascent: float
    descent: float
    font: EmbeddedFont | None = None
    groups: tuple[Cluster, ...] = ()
    left_overhang: float = 0
    right_overhang: float = 0


@dataclass
class Line:
    runs: list[Run]
    width: float
    ascent: float
    descent: float
    spaces: int
    left_overhang: float
    right_overhang: float

    @property
    def extent(self) -> float:
        return self.width + self.left_overhang + self.right_overhang


class TextLayout:
    """Measure and draw with the same face, shaping, character spacing and word breaks."""

    def __init__(self, fonts: Fonts, style: TextStyle):
        self.fonts = fonts
        self.style = style
        self.primary = fonts.primary(style)
        style.fallback_fonts = []
        style.simulated_styles = []

    def run(self, text: str) -> Run:
        style = self.style
        size = style.size_pt
        spacing = style.char_spacing_pt
        telugu = "\u0c00" <= text[0] <= "\u0c7f"
        font = self.primary
        if (
            telugu
            and not style.font_id
            and (
                font is None
                or any(
                    c not in "\u200c\u200d" and not font.font.get_nominal_glyph(ord(c))
                    for c in text
                )
            )
        ):
            font = self.fonts.telugu(style.bold)
            if font.name not in style.fallback_fonts:
                style.fallback_fonts.append(font.name)
        if font is None:
            if text.strip():
                printable(text)
            width = stringWidth(text, style.font, size) + (len(text) - 1) * spacing
            ascent, descent = getAscentDescent(style.font, size)
            return Run(text, width, ascent, -descent)
        groups = font.shape(text, telugu=telugu, tracked=bool(spacing))
        scale = size / font.units
        width = sum(group.advance for group in groups) * scale + (len(groups) - 1) * spacing
        ascent = descent = 0
        cursor = left = 0
        right = width
        shear = 0.2 if style.italic and not font.face.italic else 0
        stroke = size * 0.0125 if style.bold and not (font.face.bold or font.weight == 700) else 0
        for group in groups:
            for glyph, dx, dy in group.parts:
                extents = font.font.get_glyph_extents(glyph)
                if extents:
                    top = dy + extents.y_bearing
                    bottom = top + extents.height
                    ascent = max(ascent, top)
                    descent = max(descent, -bottom)
                    x = dx + extents.x_bearing
                    left = min(left, cursor + (x + shear * bottom) * scale - stroke)
                    right = max(right, cursor + (x + extents.width + shear * top) * scale + stroke)
            cursor += group.advance * scale + spacing
        return Run(
            text,
            width,
            ascent * scale + stroke,
            descent * scale + stroke,
            font,
            groups,
            -left,
            right - width,
        )

    def line(self, text: str) -> Line:
        runs = [self.run(part) for part in TELUGU.findall(text)]
        width = sum(run.width for run in runs) + max(0, len(runs) - 1) * self.style.char_spacing_pt
        ascent = max((run.ascent for run in runs), default=0)
        descent = max((run.descent for run in runs), default=0)
        return Line(
            runs,
            width,
            ascent,
            descent,
            text.count(" "),
            runs[0].left_overhang if runs else 0,
            runs[-1].right_overhang if runs else 0,
        )

    def wrap(self, text: str, available: float) -> Iterator[tuple[Line, bool]]:
        """Only wrap between words. An oversized word rejects the whole revision."""
        validate_text(text, multiline=True)
        gap = self.line(" ").width + 2 * self.style.char_spacing_pt
        for block in text.split("\n"):
            words = []
            width = 0
            for word in block.split():
                measured = self.line(word)
                if (
                    words
                    and width + gap + measured.width + measured.right_overhang > available + 0.001
                ):
                    yield self.line(" ".join(words)), True
                    words = []
                    width = 0
                width += measured.width + (gap if words else measured.left_overhang)
                if width + measured.right_overhang > available + 0.001:
                    raise fit()
                words.append(word)
            yield self.line(" ".join(words)), False

    def draw(self, canvas: Canvas, line: Line, x: float, y: float, *, extra: float = 0):
        style = self.style
        size = style.size_pt
        spacing = style.char_spacing_pt
        cursor = x
        for run in line.runs:
            if run.font is None:
                canvas.setFont(style.font, size)
                canvas.drawString(cursor, y, run.text, charSpace=spacing, wordSpace=extra)
            else:
                slant = style.italic and not run.font.face.italic
                thicken = style.bold and not (run.font.face.bold or run.font.weight == 700)
                if slant and "italic" not in style.simulated_styles:
                    style.simulated_styles.append("italic")
                if thicken and "bold" not in style.simulated_styles:
                    style.simulated_styles.append("bold")
                run.font.draw(
                    canvas,
                    run.groups,
                    cursor,
                    y,
                    size,
                    spacing,
                    extra,
                    slant=slant,
                    thicken=thicken,
                )
            cursor += run.width + spacing + extra * run.text.count(" ")
        if line.width and (style.underline or style.strikethrough):
            right = x + line.width + extra * line.spaces
            canvas.saveState()
            canvas.setLineWidth(max(0.5, size / 20))
            if style.underline:
                position = y - max(size * 0.12, line.descent + size * 0.04)
                canvas.line(x, position, right, position)
            if style.strikethrough:
                position = y + size * 0.3
                canvas.line(x, position, right, position)
            canvas.restoreState()
