"""Map top-level paint operators to original decoded byte ranges, without reserializing a page."""

import re
from dataclasses import dataclass, field, replace
from io import BytesIO

from pypdf import PageObject
from pypdf.generic import read_object

from .errors import Problem
from .limits import MIB

MAX_OPERATIONS = 20_000
MAX_PAGE_CONTENT = 4 * MIB
MAX_OBJECTS = 512
PATH_START = {b"m", b"l", b"c", b"v", b"y", b"h", b"re"}
PAINT_PATH = {b"f", b"F", b"f*", b"S", b"s", b"B", b"B*", b"b", b"b*"}
SHOW_TEXT = {b"Tj", b"TJ", b"'", b'"'}
PASSIVE = {b"TL", b"Td", b"TD", b"Tm", b"T*", b"w", b"J", b"j", b"M", b"d", b"i", b"ri"}
GAP = re.compile(rb"(?:[\x00\t\n\f\r ]+|%[^\r\n]*)*")
IDENTITY = (1, 0, 0, 1, 0, 0)


@dataclass
class Paint:
    kind: str
    operator: str
    first: int
    last: int
    reason: str | None = None
    font_key: str | None = None
    resource: str | None = None
    opacity: float = 1


@dataclass
class State:
    font: str | None = None
    matrix: tuple = IDENTITY
    reason: str | None = None
    opacity: float = 1
    nonstandard_text: set[bytes] = field(default_factory=set)


@dataclass
class Program:
    data: bytes
    operations: list
    spans: list[tuple[int, int]] = field(default_factory=list)
    paints: list[Paint] = field(default_factory=list)
    issues: set[str] = field(default_factory=set)
    unsupported_operators: set[str] = field(default_factory=set)

    def locate(self) -> None:
        """Only accept byte spans when a second token walk agrees with pypdf's operation list."""
        stream = BytesIO(self.data)

        def skip_gap() -> int:
            pos = GAP.match(self.data, stream.tell()).end()
            stream.seek(pos)
            return pos

        for args, op in self.operations:
            if op == b"INLINE IMAGE":
                self.issues.add("INLINE_IMAGE")
                self.unsupported_operators.add("BI")
                return
            start = skip_gap()
            for _ in args:
                skip_gap()
                read_object(stream, None)
            skip_gap()
            if stream.read(len(op)) != op:
                self.issues.add("UNMAPPED_OPERATORS")
                return
            self.spans.append((start, stream.tell()))
        if skip_gap() != len(self.data):
            self.issues.add("UNMAPPED_OPERATORS")

    def read_state(self, page: PageObject) -> None:
        state = State()
        stack = []
        path_start = None
        text = None
        for index, (args, op) in enumerate(self.operations):
            if op == b"q":
                stack.append(replace(state, nonstandard_text=state.nonstandard_text.copy()))
            elif op == b"Q":
                if not stack:
                    self.issues.add("UNBALANCED_GRAPHICS")
                    return
                state = stack.pop()
            elif op == b"cm":
                a, b, c, d, e, f = map(float, args)
                if b or c or a <= 0 or d <= 0:
                    state.reason = "UNSUPPORTED_TRANSFORM"
                sx, _, _, sy, x, y = state.matrix
                state.matrix = (a * sx, 0, 0, d * sy, x + e * sx, y + f * sy)
            elif op == b"gs":
                styles = page["/Resources"]["/ExtGState"]
                style = styles[args[0]]
                if set(style) - {"/Type", "/ca"}:
                    state.reason = "UNSUPPORTED_GRAPHICS_STATE"
                elif "/ca" in style:
                    state.opacity = float(style["/ca"])
            elif op in (b"W", b"W*"):
                state.reason = "CLIPPED_CONTENT"
            elif op in (b"g", b"G", b"rg", b"RG"):
                pass
            elif op in (b"k", b"K", b"sc", b"SC", b"scn", b"SCN", b"cs", b"CS"):
                state.reason = "UNSUPPORTED_COLOR_SPACE"
            elif op == b"Tf":
                state.font = str(args[0])
            elif op in (b"Tc", b"Tw", b"Ts", b"Tz", b"Tr"):
                if float(args[0]) == (100 if op == b"Tz" else 0):
                    state.nonstandard_text.discard(op)
                else:
                    state.nonstandard_text.add(op)
                if op == b"Tr" and float(args[0]) >= 4:
                    state.reason = "CLIPPED_CONTENT"
            elif op == b"BT":
                if text is not None:
                    self.issues.add("UNBALANCED_TEXT")
                text = []
            elif op == b"ET":
                if text is None:
                    self.issues.add("UNBALANCED_TEXT")
                elif len(text) > 1:
                    for paint in text:
                        paint.reason = "MULTI_RUN_TEXT"
                text = None
            elif op in SHOW_TEXT:
                reason = state.reason
                if op != b"Tj" or len(args) != 1:
                    reason = "UNSUPPORTED_TEXT_OPERATOR"
                    self.unsupported_operators.add(op.decode())
                elif state.matrix != IDENTITY or state.nonstandard_text:
                    reason = "UNSUPPORTED_TEXT_STATE"
                paint = Paint(
                    "text",
                    op.decode(),
                    index,
                    index,
                    reason,
                    font_key=state.font,
                    opacity=state.opacity,
                )
                self.paints.append(paint)
                if text is None:
                    self.issues.add("UNBALANCED_TEXT")
                else:
                    text.append(paint)
            elif op in PATH_START:
                if path_start is None:
                    path_start = index
            elif op == b"n":
                path_start = None
            elif op in PAINT_PATH:
                kind = "path"
                if path_start == index - 1 and self.operations[index - 1][1] == b"re":
                    kind = "rectangle"
                elif (
                    op == b"S"
                    and path_start == index - 2
                    and self.operations[index - 2][1] == b"m"
                    and self.operations[index - 1][1] == b"l"
                ):
                    kind = "line"
                reason = state.reason
                if kind == "path":
                    reason = "UNSUPPORTED_VECTOR_PATH"
                elif state.matrix != IDENTITY:
                    reason = "UNSUPPORTED_TRANSFORM"
                self.paints.append(
                    Paint(
                        kind,
                        op.decode(),
                        path_start if path_start is not None else index,
                        index,
                        reason,
                        opacity=state.opacity,
                    )
                )
                path_start = None
            elif op == b"Do":
                resource = str(args[0])
                obj = page["/Resources"]["/XObject"][resource]
                if obj.get("/Subtype") == "/Image":
                    reason = state.reason
                    if "/ImageMask" in obj or "/OC" in obj:
                        reason = "UNSUPPORTED_IMAGE_MASK"
                    self.paints.append(
                        Paint(
                            "image",
                            "Do",
                            index,
                            index,
                            reason,
                            resource=resource,
                            opacity=state.opacity,
                        )
                    )
                else:
                    self.paints.append(Paint("form", "Do", index, index, "FORM_XOBJECT"))
            elif op == b"sh":
                self.paints.append(Paint("shading", "sh", index, index, "SHADING"))
            elif op not in PASSIVE:
                self.issues.add("UNSUPPORTED_OPERATOR")
                if len(self.unsupported_operators) < 32:
                    self.unsupported_operators.add(op[:32].decode("ascii", errors="replace"))
        if stack or path_start is not None:
            self.issues.add("UNBALANCED_GRAPHICS")
        if text is not None:
            self.issues.add("UNBALANCED_TEXT")


def page_program(page: PageObject) -> Program:
    stream = page.get_contents()
    if stream is None:
        return Program(b"", [])
    data = stream.get_data()
    if len(data) > MAX_PAGE_CONTENT:
        raise Problem("CONTENT_LIMIT", "Page content exceeds 4 MiB decoded.")
    operations = stream.operations
    if len(operations) > MAX_OPERATIONS:
        raise Problem("CONTENT_LIMIT", "Page exceeds 20,000 content operations.")
    program = Program(data, operations)
    program.locate()
    if not program.issues:
        program.read_state(page)
    return program
