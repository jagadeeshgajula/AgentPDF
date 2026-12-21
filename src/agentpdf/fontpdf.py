"""Document-local TrueType subsets for shaped, selectable text."""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass
from io import BytesIO
from itertools import batched

from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from reportlab.lib.rl_accel import fp_str
from reportlab.pdfbase.pdfdoc import (
    BasicFonts,
    PDFArray,
    PDFDictionary,
    PDFStream,
    PDFString,
    PDFZCompress,
)
from reportlab.pdfgen.canvas import Canvas

from .errors import Problem
from .limits import MIB

try:
    import uharfbuzz as hb
except ImportError:
    hb = None

MAX_FONT_BYTES = 4 * MIB
MAX_CLUSTERS = 8192
MAX_CLUSTER_SIZE = 64
REQUIRED_TABLES = {"glyf", "loca", "cmap", "head", "hhea", "hmtx", "maxp", "OS/2", "name"}


def unsupported_font() -> Problem:
    return Problem("UNSUPPORTED_FONT", "Use a valid, static TrueType file with outline glyphs.")


@dataclass(frozen=True)
class Face:
    source: hb.Face
    name: str
    family: str
    bold: bool
    italic: bool
    style: str
    permissions: int


def read_face(data: bytes, *, bundled: bool = False) -> Face:
    """Read bounded, path-free metadata, including faces whose rights prohibit embedding."""
    if hb is None:
        raise Problem("SHAPER_UNAVAILABLE", "Install the pinned uharfbuzz wheel for embedded text.")
    if len(data) > MAX_FONT_BYTES or data[:4] != b"\0\1\0\0":
        raise unsupported_font()
    source = hb.Face(data)
    tables = set(source.table_tags)
    if (
        not REQUIRED_TABLES.issubset(tables)
        or tables.intersection({"SVG ", "COLR", "CBDT", "sbix"})
        or ("fvar" in tables and not bundled)
        or not 1 < source.glyph_count <= 65535
        or not 16 <= source.upem <= 16384
    ):
        raise unsupported_font()
    os2 = source.reference_table("OS/2").data
    if len(os2) < 68:
        raise unsupported_font()
    # Only installable (0) or editable (8) rights, with outline subsetting permitted.
    weight, _, permissions = struct.unpack_from(">HHH", os2, 4)
    flags = struct.unpack_from(">H", os2, 62)[0]
    name = source.get_name(6)
    if not name or not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", name):
        raise unsupported_font()
    family = source.get_name(16) or source.get_name(1) or name
    if not re.fullmatch(r"[\w .-]{1,80}", family) or not family.isprintable():
        family = name
    style = source.get_name(17) or source.get_name(2) or "Unknown"
    if not re.fullmatch(r"[\w .-]{1,80}", style) or not style.isprintable():
        style = "Unknown"
    return Face(
        source,
        name,
        family,
        weight >= 700 or bool(flags & 32),
        bool(flags & 513),
        style,
        permissions,
    )


def inspect_font(data: bytes, *, bundled: bool = False, license_id: str | None = None) -> Face:
    """Require editable embedding with outline subsetting, even for owner-approved files."""
    face = read_face(data, bundled=bundled)
    if face.permissions not in (0, 8):
        raise Problem(
            "FONT_EMBEDDING_RESTRICTED",
            "The font must allow editable embedding and subsetting of its outlines.",
        )
    if license_id == "OFL-1.1":
        notice = " ".join(face.source.get_name(key) or "" for key in (13, 14)).lower()
        if "open font license" not in notice and "openfontlicense.org" not in notice:
            raise Problem(
                "FONT_LICENSE_MISMATCH",
                "The file lacks an Open Font License notice. Confirm the license with its owner.",
            )
    return face


@dataclass(frozen=True)
class Cluster:
    """One logical character group, including any repositioned vowel signs or conjuncts."""

    text: str
    # Original glyph index and HarfBuzz origin within the group, in font units.
    parts: tuple[tuple[int, int, int], ...]
    advance: int


def unicode_map(clusters: dict[Cluster, int]) -> bytes:
    rows = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /AgentPDF-UCS def /CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    for block in batched(clusters.items(), 100):
        rows.append(f"{len(block)} beginbfchar")
        for cluster, cid in block:
            rows.append(f"<{cid:04X}> <{cluster.text.encode('utf-16-be').hex()}>")
        rows.append("endbfchar")
    rows.extend(("endcmap", "CMapName currentdict /CMap defineresource pop", "end end"))
    return "\n".join(rows).encode("ascii")


class EmbeddedFont:
    """Gather only the clusters painted in this document, with no global font registry."""

    def __init__(self, face: Face, resource: str, *, weight: int | None = None):
        self.face = face
        self.resource = resource
        self.weight = weight
        self.font = hb.Font(face.source)
        self.name = face.name
        if weight is not None:
            self.font.set_variations({"wght": weight})
            if weight == 700:
                self.name = "NotoSansTelugu-Bold"
        self.units = face.source.upem
        self.codes: dict[Cluster, int] = {}

    def shape(self, text: str, *, telugu: bool, tracked: bool) -> tuple[Cluster, ...]:
        buffer = hb.Buffer()
        buffer.add_str(text)
        buffer.guess_segment_properties()
        buffer.direction = "ltr"
        buffer.language = "te" if telugu else "en"
        if telugu:
            buffer.script = "Telu"
        features = {"liga": False, "clig": False} if tracked and not telugu else None
        try:
            hb.shape(self.font, buffer, features)
        except (ValueError, RuntimeError) as exc:
            raise unsupported_font() from exc
        infos = buffer.glyph_infos
        offsets = buffer.glyph_positions
        if not infos or len(infos) > len(text) * 8:
            raise unsupported_font()
        groups = []
        index = 0
        while index < len(infos):
            start = infos[index].cluster
            advance = 0
            parts = []
            while index < len(infos) and infos[index].cluster == start:
                glyph = infos[index].codepoint
                if not glyph:
                    raise Problem("MISSING_GLYPH", "The selected face cannot render this text.")
                pos = offsets[index]
                parts.append((glyph, advance + pos.x_offset, pos.y_offset))
                advance += pos.x_advance
                index += 1
            stop = infos[index].cluster if index < len(infos) else len(text)
            if not 0 < stop - start <= MAX_CLUSTER_SIZE or len(parts) > MAX_CLUSTER_SIZE:
                raise Problem("TEXT_LIMIT", "A shaping cluster exceeds the supported size.")
            if not 0 <= advance <= 65535:
                raise unsupported_font()
            groups.append(Cluster(text[start:stop], tuple(parts), advance))
        return tuple(groups)

    def draw(
        self,
        canvas: Canvas,
        groups: tuple[Cluster, ...],
        x: float,
        y: float,
        size: float,
        spacing: float,
        extra: float,
        *,
        slant: bool,
        thicken: bool,
    ):
        codes = [self.codes.setdefault(group, len(self.codes) + 1) for group in groups]
        if len(self.codes) > MAX_CLUSTERS:
            raise Problem("FONT_LIMIT", "A face exceeds 8,192 distinct shaping clusters.")
        # PDF operands here are internal resource IDs, finite numbers and hex CIDs only.
        gap = f"> {fp_str(-extra * 1000 / size)} <" if extra else ""
        encoded = "".join(
            f"{code:04X}" + (gap if group.text == " " else "")
            for code, group in zip(codes, groups, strict=True)
        )
        stroke = f"{fp_str(size * 0.025)} w" if thicken else ""
        mode = 2 if thicken else 0
        canvas.addLiteral(
            f"q {stroke} BT /{self.resource} {fp_str(size)} Tf {mode} Tr {fp_str(spacing)} Tc "
            f"1 0 {fp_str(0.2 if slant else 0)} 1 {fp_str(x, y)} Tm [<{encoded}>] TJ ET Q"
        )

    def subset(self) -> tuple[bytes, list[int], list[int]]:
        """Build a CID-to-glyph map without losing the logical spelling of shaped text."""
        request = hb.SubsetInput()
        request.flags |= hb.SubsetFlags.NO_HINTING | hb.SubsetFlags.NO_LAYOUT_CLOSURE
        request.glyph_set.update({gid for group in self.codes for gid, _, _ in group.parts})
        for table in (b"GSUB", b"GPOS", b"GDEF"):
            request.drop_table_tag_set.add(int.from_bytes(table))
        source = self.face.source
        if self.weight is not None:
            for axis in source.axis_infos:
                location = self.weight if axis.tag == "wght" else axis.default_value
                if not request.pin_axis_location(source, axis.tag, location):
                    raise unsupported_font()
        plan = hb.SubsetPlan(source, request)
        subset = plan.execute()
        mapping = plan.old_to_new_glyph_mapping
        font = TTFont(BytesIO(subset.blob.data), recalcTimestamp=False)
        outlines = font["glyf"]
        names = font.getGlyphOrder()
        glyph_ids = [0]
        # Reuse existing outlines. One compound per multi-glyph cluster lets PDF readers
        # map a single selectable CID to the original Unicode sequence in logical order.
        for cid, group in enumerate(self.codes, 1):
            if len(group.parts) == 1 and group.parts[0][1:] == (0, 0):
                glyph_ids.append(mapping[group.parts[0][0]])
                continue
            pen = TTGlyphPen(outlines)
            for gid, x, y in group.parts:
                if max(abs(x), abs(y)) > 32767:
                    raise unsupported_font()
                pen.addComponent(names[mapping[gid]], (1, 0, 0, 1, x, y))
            glyph = pen.glyph()
            glyph.recalcBounds(outlines)
            name = f"AgentPDF.cluster{cid}"
            if name in outlines or len(outlines) >= 65535:
                raise unsupported_font()
            glyph_ids.append(len(outlines))
            outlines[name] = glyph
            font["hmtx"][name] = (group.advance, glyph.xMin)
        font.setGlyphOrder(outlines.glyphOrder)
        stream = BytesIO()
        font.save(stream)
        head = font["head"]
        bbox = [head.xMin, head.yMin, head.xMax, head.yMax]
        return stream.getvalue(), glyph_ids, bbox

    def embed(self, canvas: Canvas):
        if not self.codes:
            return
        try:
            program, glyph_ids, bbox = self.subset()
        except (MemoryError, RecursionError, Problem):
            raise
        except Exception as exc:
            raise unsupported_font() from exc
        doc = canvas._doc

        def stream(data: bytes, **fields):
            return doc.Reference(PDFStream(PDFDictionary(fields), data, filters=[PDFZCompress]))

        tag = "".join(chr(65 + n % 26) for n in hashlib.sha256(program).digest()[:6])
        name = f"/{tag}+{self.name}"
        metrics = self.font.get_font_extents("ltr")
        scale = 1000 / self.units
        descriptor = PDFDictionary(
            {
                "Type": "/FontDescriptor",
                "FontName": name,
                "Flags": 4 | (64 if self.face.italic else 0),
                "FontBBox": PDFArray([round(n * scale) for n in bbox]),
                "ItalicAngle": -12 if self.face.italic else 0,
                "Ascent": round(metrics.ascender * scale),
                "Descent": round(metrics.descender * scale),
                "CapHeight": round(metrics.ascender * scale),
                "StemV": 120 if self.face.bold or self.weight == 700 else 80,
                "FontFile2": stream(program, Length1=len(program)),
            }
        )
        widths = PDFArray([round(g.advance * scale, 4) for g in self.codes])
        descendant = PDFDictionary(
            {
                "Type": "/Font",
                "Subtype": "/CIDFontType2",
                "BaseFont": name,
                "CIDSystemInfo": PDFDictionary(
                    {
                        "Registry": PDFString("Adobe"),
                        "Ordering": PDFString("Identity"),
                        "Supplement": 0,
                    }
                ),
                "FontDescriptor": doc.Reference(descriptor),
                "CIDToGIDMap": stream(struct.pack(f">{len(glyph_ids)}H", *glyph_ids)),
                "W": PDFArray([1, widths]),
            }
        )
        font = PDFDictionary(
            {
                "Type": "/Font",
                "Subtype": "/Type0",
                "BaseFont": name,
                "Encoding": "/Identity-H",
                "DescendantFonts": PDFArray([doc.Reference(descendant)]),
                "ToUnicode": stream(unicode_map(self.codes)),
            }
        )
        doc.idToObject[BasicFonts][self.resource] = doc.Reference(font)
