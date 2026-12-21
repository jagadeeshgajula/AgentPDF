"""Typed, source-level changes to one verified page object, preserving paint order."""

from io import BytesIO
from typing import Annotated, Literal

from pydantic import Field
from pypdf import PageObject, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
)

from .create import printable
from .errors import Problem
from .images import decode_image
from .inventory import ID_KEY, Box, ObjectId, PdfElement, PdfSheet, Segment, StandardFont
from .limits import MAX_DIMENSION, MAX_PIXELS
from .models import Model, PathName
from .pdf_program import MAX_OBJECTS, Paint, Program, page_program
from .pdfio import PlainReader, encode, parsing
from .scene import Color, Opacity, Point, rgb
from .workspace import Workspace

Span = Annotated[float, Field(gt=0, le=MAX_DIMENSION)]
Stroke = Annotated[float, Field(ge=0, le=512)]
TypeSize = Annotated[float, Field(ge=1, le=512)]
SingleLine = Annotated[
    str,
    Field(
        min_length=1,
        max_length=4096,
        description="One printable WinAnsi line. No automatic wrapping.",
    ),
]


class Target(Model):
    element_id: ObjectId = Field(
        description="Editable pN-eN ID on this sheet from describe_document."
    )


class UpdateText(Target):
    op: Literal["update_text"]
    text: SingleLine | None = None
    font: StandardFont | None = None
    size_pt: TypeSize | None = None
    color: Color | None = None
    origin_x_pt: Point | None = None
    baseline_pt: Point | None = None


class AddText(Model):
    op: Literal["add_text"]
    text: SingleLine
    font: StandardFont
    size_pt: TypeSize
    color: Color
    origin_x_pt: Point
    baseline_pt: Point = Field(description="Text baseline in points down from the page top.")


class Frame(Model):
    left_pt: Point
    top_pt: Point
    width_pt: Span
    height_pt: Span


class AdjustFrame(Target):
    left_pt: Point | None = None
    top_pt: Point | None = None
    width_pt: Span | None = None
    height_pt: Span | None = None


class AddRectangle(Frame):
    op: Literal["add_rectangle"]
    color: Color
    stroke_color: Color | None = None
    stroke_width_pt: Stroke | None = None


class UpdateRectangle(AdjustFrame):
    op: Literal["update_rectangle"]
    color: Color | None = Field(
        default=None, description="Fill color. Omit to retain the previous fill."
    )
    stroke_color: Color | None = None
    stroke_width_pt: Stroke | None = None


class AddLine(Model):
    op: Literal["add_line"]
    segment: Segment
    stroke_color: Color
    stroke_width_pt: Stroke


class UpdateLine(Target):
    op: Literal["update_line"]
    segment: Segment | None = None
    stroke_color: Color | None = None
    stroke_width_pt: Stroke | None = None


class AddImage(Frame):
    op: Literal["add_image"]
    path: PathName = Field(
        description="Local raster, stretched to this exact frame. For approved URLs use import_image_url first."
    )
    opacity: Opacity = 1


class UpdateImage(AdjustFrame):
    op: Literal["update_image"]
    path: PathName | None = Field(
        default=None,
        description="Optional new local artwork. Only this placement changes. Fits the exact frame.",
    )
    opacity: Opacity | None = None


class Remove(Target):
    op: Literal["remove"]


Change = Annotated[
    AddText
    | UpdateText
    | AddRectangle
    | UpdateRectangle
    | AddLine
    | UpdateLine
    | AddImage
    | UpdateImage
    | Remove,
    Field(
        discriminator="op",
        description="Apply exactly one object change. All positions in points from top left. Removal is not secure redaction.",
    ),
]


def num(value: float) -> str:
    # PDF numbers have no exponent syntax.
    return f"{value:.9f}".rstrip("0").rstrip(".") or "0"


def rgb_command(color: str, operator: str) -> str:
    return " ".join(num(v) for v in rgb(color)) + " " + operator


def resource_name(name: str) -> str:
    # An existing resource name is file data and may contain escaped PDF delimiters.
    buffer = BytesIO()
    NameObject(name).write_to_stream(buffer)
    return buffer.getvalue().decode("ascii")


def image_stream(writer: PdfWriter, image):
    stream = DecodedStreamObject()
    stream.set_data(image.tobytes())
    stream.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(image.width),
            NameObject("/Height"): NumberObject(image.height),
            NameObject("/ColorSpace"): NameObject(
                "/DeviceGray" if image.mode == "L" else "/DeviceRGB"
            ),
            NameObject("/BitsPerComponent"): NumberObject(8),
        }
    )
    return writer._add_object(stream.flate_encode())


class Resources:
    """Copy dictionaries before adding references. Other pages can share the originals."""

    def __init__(self, writer: PdfWriter, page: PageObject):
        self.writer = writer
        self.values = (
            DictionaryObject(page["/Resources"]) if "/Resources" in page else DictionaryObject()
        )
        page[NameObject("/Resources")] = self.values

    def add(self, category: str, ref) -> str:
        group = (
            DictionaryObject(self.values[category])
            if category in self.values
            else DictionaryObject()
        )
        name = NameObject(f"/AP{len(group)}")
        while name in group:
            name = NameObject(name + "x")
        group[name] = ref
        self.values[NameObject(category)] = group
        return str(name)

    def font(self, name: str) -> str:
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/" + name),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            }
        )
        return self.add("/Font", self.writer._add_object(font))

    def image(self, data: bytes, item: PdfElement) -> str:
        with decode_image(data, MAX_PIXELS) as image, image.convert("RGB") as pixels:
            item.width_px, item.height_px = image.size
            ref = image_stream(self.writer, pixels)
            with image.getchannel("A") as alpha:
                if alpha.getextrema()[0] < 255:
                    self.writer.pdf_header = max(self.writer.pdf_header, "%PDF-1.4")
                    ref.get_object()[NameObject("/SMask")] = image_stream(self.writer, alpha)
        return self.add("/XObject", ref)

    def opacity(self, value: float) -> str:
        self.writer.pdf_header = max(self.writer.pdf_header, "%PDF-1.4")
        state = DictionaryObject(
            {NameObject("/Type"): NameObject("/ExtGState"), NameObject("/ca"): FloatObject(value)}
        )
        return self.add("/ExtGState", state)


def text_command(resources: Resources, item: PdfElement, page_height: float) -> bytes:
    raw = printable(item.text).encode("cp1252")
    font = resources.font(item.font)
    color = rgb_command(item.color, "rg")
    x, y = num(item.origin_x_pt), num(page_height - item.baseline_pt)
    # Hex encoding keeps arbitrary parentheses, percent signs and backslashes inert.
    return f"q {color} BT {font} {num(item.size_pt)} Tf 1 0 0 1 {x} {y} Tm <{raw.hex()}> Tj ET Q".encode(
        "ascii"
    )


def vector_command(item: PdfElement, page_height: float) -> bytes:
    commands = ["q"]
    if item.color:
        commands.append(rgb_command(item.color, "rg"))
    if item.stroke_color:
        commands.append(rgb_command(item.stroke_color, "RG"))
        commands.append(f"{num(item.stroke_width_pt)} w")
    if item.segment:
        line = item.segment
        commands.append(f"{num(line.start_x_pt)} {num(page_height - line.start_y_pt)} m")
        commands.append(f"{num(line.end_x_pt)} {num(page_height - line.end_y_pt)} l")
    else:
        frame = item.frame
        rect = (
            frame.left_pt,
            page_height - frame.top_pt - frame.height_pt,
            frame.width_pt,
            frame.height_pt,
        )
        commands.append(" ".join(map(num, rect)) + " re")
    if item.stroke_color:
        commands.append("B" if item.color else "S")
    else:
        commands.append("f")
    commands.append("Q")
    return " ".join(commands).encode("ascii")


def image_command(
    resources: Resources,
    item: PdfElement,
    height: float,
    old: PdfElement | None,
    paint: Paint | None,
    data: bytes | None,
) -> bytes:
    frame = item.frame
    if data is None:
        name = resource_name(paint.resource)
    else:
        name = resources.image(data, item)
    previous_opacity = old.opacity if old else 1
    state = f"{resources.opacity(item.opacity)} gs" if item.opacity != previous_opacity else ""
    # Do draws a unit square under the existing CTM. Express the new frame relative to
    # that square instead of changing a cm that might be shared with later objects.
    x = frame.left_pt
    y = height - frame.top_pt - frame.height_pt
    w, h = frame.width_pt, frame.height_pt
    if old:
        prior = old.frame
        x = (x - prior.left_pt) / prior.width_pt
        y = (y - (height - prior.top_pt - prior.height_pt)) / prior.height_pt
        w /= prior.width_pt
        h /= prior.height_pt
    return f"q {state} {num(w)} 0 0 {num(h)} {num(x)} {num(y)} cm {name} Do Q".encode("ascii")


def updated(change: Change, key: str, old: PdfElement | None) -> PdfElement | None:
    if isinstance(change, Remove):
        return None
    kind = change.op.split("_", 1)[1]
    if old and old.kind != kind:
        raise Problem("WRONG_ELEMENT_TYPE", "Match the change to the inspected object kind.")
    values = change.model_dump(exclude={"op", "path", "element_id"}, exclude_none=True)
    if kind in ("rectangle", "image"):
        dims = {field: values.pop(field) for field in Box.model_fields if field in values}
        values["frame"] = old.frame.model_copy(update=dims) if old else Box(**dims)
    if isinstance(change, (AddLine, UpdateLine)) and change.segment:
        segment = change.segment
        if segment.start_x_pt == segment.end_x_pt and segment.start_y_pt == segment.end_y_pt:
            raise Problem("INVALID_ARGUMENT", "A line requires two distinct endpoints.")
        values["segment"] = segment
    if old:
        item = old.model_copy(update=values)
    else:
        empty = Box(left_pt=0, top_pt=0, width_pt=0, height_pt=0)
        item = PdfElement(id=key, kind=kind, bounds=empty, **values)
    if item.stroke_color and item.stroke_width_pt is None:
        item.stroke_width_pt = 1
    if item.stroke_width_pt is not None and not item.stroke_color:
        raise Problem("INVALID_ARGUMENT", "A stroke width requires a stroke color.")
    if item == old and not getattr(change, "path", None):
        raise Problem("NO_CHANGE", "Supply at least one changed value.")
    return item


def splice(program: Program, paint: Paint | None, new: bytes) -> bytes:
    if paint is None:
        # A page can end with a nonidentity transform or color. Restore initial state first.
        return b"q\n" + program.data + b"\nQ\n" + new + b"\n"
    start = program.spans[paint.first][0]
    end = program.spans[paint.last][1]
    if new and paint.kind == "text":
        # End the original single-show text object, paint in isolation, and resume
        # its state for the trailing operators. No old string or covering patch remains.
        new = b"ET\n" + new + b"\nBT"
    return program.data[:start] + b"\n" + new + b"\n" + program.data[end:]


def rewrite(
    reader: PlainReader, sheet: PdfSheet, change: Change, workspace: Workspace
) -> tuple[bytes, str, PdfElement | None]:
    ids = [item.id for item in sheet.elements]
    next_id = sheet.next_id
    index = None
    old = None
    if isinstance(change, Target):
        key = change.element_id
        if key not in ids:
            raise Problem(
                "UNKNOWN_ELEMENT",
                "Read the pN-eN IDs on this page again.",
                field="change.element_id",
            )
        index = ids.index(key)
        old = sheet.elements[index]
        if not old.editable:
            raise Problem(
                "UNSUPPORTED_ELEMENT", "This object is read-only. Check its unsupported reason."
            )
        if isinstance(change, Remove):
            ids.pop(index)
    else:
        if not sheet.can_add:
            raise Problem("UNSUPPORTED_PAGE", "This page cannot accept new objects.")
        if len(ids) >= MAX_OBJECTS or next_id >= 999999:
            raise Problem("CONTENT_LIMIT", "No remaining object capacity on this page.")
        key = f"{sheet.id}-e{next_id}"
        ids.append(key)
        next_id += 1

    item = updated(change, key, old)
    image = (
        workspace.read(change.path)
        if isinstance(change, (AddImage, UpdateImage)) and change.path
        else None
    )
    with parsing():
        program = page_program(reader.pages[sheet.page - 1])
        paint = program.paints[index] if index is not None else None
        writer = PdfWriter(clone_from=reader, keep_initial_header=True)
        page = writer.pages[sheet.page - 1]
        resources = Resources(writer, page)
        if item is None:
            command = b""
        elif item.kind == "text":
            command = text_command(resources, item, sheet.height_pt)
        elif item.kind in ("rectangle", "line"):
            command = vector_command(item, sheet.height_pt)
        else:
            command = image_command(resources, item, sheet.height_pt, old, paint, image)
        content = DecodedStreamObject()
        content.set_data(splice(program, paint, command))
        # Never replace an indirect stream in place. It may also belong to a second page.
        page[NameObject("/Contents")] = writer._add_object(content.flate_encode())
        page[NameObject(ID_KEY)] = ArrayObject(
            [NumberObject(next_id), *(NumberObject(i.split("-e")[1]) for i in ids)]
        )
        writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
        return encode(writer), key, item
