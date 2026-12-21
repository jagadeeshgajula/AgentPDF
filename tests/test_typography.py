"""Specific regressions in editable typography, embedded subsets and revision replay."""

import json
import shutil
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from pypdf import PdfReader

from agentpdf import fontpdf
from agentpdf.journal import journal
from agentpdf.preview import Viewer, raster
from agentpdf.scene import Paragraph
from agentpdf.workspace import Workspace

FIXTURE = Path(__file__).parents[1] / "acceptance" / "references" / "IBMPlexMono-Regular.ttf"
PARAGRAPH = {"build": "letter", "page": 1, "element_id": "e1"}
TELUGU = "తెలుగు పుస్తకం"


def head(root):
    with journal(Workspace(root), "letter") as store:
        return store.event(store.latest())


def embedded(page):
    fonts = page["/Resources"]["/Font"].get_object()
    result = []
    for ref in fonts.values():
        font = ref.get_object()
        if font["/Subtype"] != "/Type0":
            continue
        descendant = font["/DescendantFonts"][0].get_object()
        assert font["/Encoding"] == "/Identity-H"
        assert b"beginbfchar" in font["/ToUnicode"].get_data()
        assert descendant["/CIDToGIDMap"].get_data()[:2] == b"\0\0"
        data = descendant["/FontDescriptor"]["/FontFile2"].get_data()
        assert data.startswith(b"\0\1\0\0")
        result.append(font["/BaseFont"].split("+")[1])
    return sorted(result)


def test_legacy_face_and_reversible_style_changes(invoke, root):
    old = Paragraph.model_validate(
        {"id": "e1", "role": "heading", "font": "Courier-Bold", "size_pt": 18, "text": "Map"}
    )
    assert old.font_family == "Courier" and old.bold and not old.italic
    invoke("new_document", build="letter", body="First\nSecond")
    before = head(root)
    changes = dict(
        font_family="Times",
        size_pt=20,
        bold=True,
        italic=True,
        underline=True,
        strikethrough=True,
        color="#116B62",
        line_spacing=1.6,
        char_spacing_pt=1.5,
        align="right",
    )
    applied = invoke("edit_text", **PARAGRAPH, **changes)["applied_text_styles"][0]
    assert applied["font"] == "Times-BoldItalic" and applied["id"] == "e1"
    assert changes.items() <= applied.items()
    invoke("export_document", build="letter", output="styled.pdf")
    page = PdfReader(root / "styled.pdf").pages[0]
    ops = page.get_contents().operations
    baselines = [float(args[5]) for args, op in ops if op == b"Tm"]
    assert baselines[0] - baselines[1] == pytest.approx(32, abs=0.001)
    assert [float(args[0]) for args, op in ops if op == b"Tc"] == [1.5, 0, 1.5, 0]
    assert sum(op == b"l" for _, op in ops) == 4
    invoke(
        "edit_text",
        **PARAGRAPH,
        font="Helvetica",
        size_pt=12,
        underline=False,
        strikethrough=False,
        color="#000000",
        line_spacing=1.3,
        char_spacing_pt=0,
        align="left",
    )
    assert head(root).pdf_sha256 == before.pdf_sha256


def test_wrap_justification_and_overflow(invoke, root):
    invoke("new_document", build="letter", paper="Letter")
    result = invoke(
        "add_text",
        build="letter",
        page=1,
        text="aa bb cc dd ee",
        left_pt=476,
        top_pt=180,
        font_family="Courier",
        size_pt=10,
        char_spacing_pt=1,
        align="justify",
    )
    applied = result["applied_text_styles"][0]
    assert (applied["left_pt"], applied["top_pt"]) == (476, 180)
    invoke("export_document", build="letter", output="wrap.pdf")
    page = PdfReader(root / "wrap.pdf").pages[0]
    # 64 available points. Eight letters and spaces take 48 + 7 = 55 pt.
    assert [float(args[0]) for args, op in page.get_contents().operations if op == b"Tw"] == [
        4.5,
        0,
    ]
    before = head(root)
    invoke("edit_text", **PARAGRAPH, char_spacing_pt=60, error="LAYOUT_OVERFLOW")
    invoke("edit_text", **PARAGRAPH, top_pt=695, line_spacing=4, error="LAYOUT_OVERFLOW")
    invoke("edit_text", **PARAGRAPH, char_spacing_pt=-4, error="INVALID_ARGUMENT")
    assert head(root).pdf_sha256 == before.pdf_sha256


@pytest.mark.parametrize("bold", [False, True])
def test_bilingual_fallback_preview_and_export(invoke, root, bold):
    invoke("new_document", build="letter", title=TELUGU, body="Library")
    viewer = Viewer(Workspace(root), "letter")
    before = viewer.image(head(root).snapshot, "p1", 792)
    result = invoke("edit_text", **PARAGRAPH, text="Library " + TELUGU, bold=bold, size_pt=22)
    face = "NotoSansTelugu-Bold" if bold else "NotoSansTelugu-Regular"
    assert result["applied_text_styles"][0]["fallback_fonts"] == [face]
    after = viewer.image(head(root).snapshot, "p1", 792)
    assert before != after
    invoke("export_document", build="letter", output="bilingual.pdf")
    data = (root / "bilingual.pdf").read_bytes()
    assert raster(data, 0, 792) == after
    page = PdfReader(root / "bilingual.pdf").pages[0]
    assert embedded(page) == [face]
    assert "Library" in page.extract_text() and TELUGU in page.extract_text()
    assert TELUGU in invoke("extract_document", build="letter")["pages"][0]["text"]
    good = head(root)
    invoke("edit_text", **PARAGRAPH, text="Unsupported 漢", error="UNSUPPORTED_TEXT")
    assert head(root).snapshot == good.snapshot and viewer.image(good.snapshot, "p1", 792) == after


def test_licensed_font_copied_then_reused_without_original(invoke, root):
    shutil.copyfile(FIXTURE, root / "face.ttf")
    invoke("new_document", build="letter", body="Morning")
    result = invoke("edit_text", **PARAGRAPH, font_path="face.ttf", font_license="OFL-1.1")
    style = result["applied_text_styles"][0]
    assert style["font_family"] == "IBM Plex Mono" and style["font"] == "IBMPlexMono-Regular"
    assert style["font_asset"]["snapshot"] == 2 and style["font_license"] == "OFL-1.1"
    assert (root / "face.ttf").read_bytes() == FIXTURE.read_bytes()
    (root / "face.ttf").unlink()
    before = head(root)
    invoke("edit_text", **PARAGRAPH, text="漢", error="MISSING_GLYPH")
    assert head(root).pdf_sha256 == before.pdf_sha256
    changed = invoke("edit_text", **PARAGRAPH, text="Hello " + TELUGU, bold=True, italic=True)
    assert set(changed["applied_text_styles"][0]["simulated_styles"]) == {"bold", "italic"}
    invoke("export_document", build="letter", output="custom.pdf")
    page = PdfReader(root / "custom.pdf").pages[0]
    assert embedded(page) == ["IBMPlexMono-Regular", "NotoSansTelugu-Bold"]
    assert "Hello" in page.extract_text() and TELUGU in page.extract_text()
    invoke("edit_text", **PARAGRAPH, text="Morning", bold=False, italic=False)
    assert before.pdf_sha256 == head(root).pdf_sha256
    result = invoke("edit_text", **PARAGRAPH, font_family="Courier")
    style = result["applied_text_styles"][0]
    assert style["font_asset"] is None and style["font_license"] is None


def test_noto_as_primary_and_running_text(cli, root):
    def send(name, **kwargs):
        return cli(
            name, "-", stdin=json.dumps({"build": "letter", **kwargs}, ensure_ascii=False).encode()
        )

    send("new_document", heading=TELUGU)
    send("set_header", text=TELUGU)
    send("set_footer", text=TELUGU)
    send("set_watermark", text=TELUGU)
    result = send(
        "edit_text",
        page=1,
        element_id="e1",
        font_family="Noto Sans Telugu",
        bold=False,
        italic=True,
        char_spacing_pt=1,
        align="center",
    )
    style = result["applied_text_styles"][0]
    assert style["font"] == "NotoSansTelugu-Regular"
    assert style["simulated_styles"] == ["italic"] and not style["fallback_fonts"]
    send("export_document", output="running.pdf")
    assert PdfReader(root / "running.pdf").pages[0].extract_text().count(TELUGU) == 4


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"font_family": "Unknown"}, "UNSUPPORTED_FONT"),
        ({"font": "Helvetica", "font_family": "Times"}, "INVALID_ARGUMENT"),
        (
            {"font_path": "face.ttf", "font_license": "OFL-1.1", "font": "Helvetica"},
            "INVALID_ARGUMENT",
        ),
        ({"font_path": "bad.ttf"}, "FONT_LICENSE_REQUIRED"),
        ({"font_path": "bad.ttf", "font_license": "OFL-1.1"}, "UNSUPPORTED_FONT"),
        ({"font_path": "gone.ttf", "font_license": "OFL-1.1"}, "NOT_FOUND"),
        ({"font_path": "../escape.ttf", "font_license": "OFL-1.1"}, "UNSAFE_PATH"),
        ({"font_path": "face.otf", "font_license": "OFL-1.1"}, "UNSUPPORTED_FONT"),
        ({"font_license": "permitted-by-owner"}, "INVALID_ARGUMENT"),
        (
            {"font_path": "denied.ttf", "font_license": "permitted-by-owner"},
            "FONT_EMBEDDING_RESTRICTED",
        ),
        ({"font_path": "other.ttf", "font_license": "OFL-1.1"}, "FONT_LICENSE_MISMATCH"),
    ],
)
def test_bad_font_keeps_last_good(root, invoke, kwargs, code):
    (root / "bad.ttf").write_bytes(b"invalid font")
    if kwargs.get("font_path") == "denied.ttf":
        with TTFont(FIXTURE) as font:
            font["OS/2"].fsType = 2
            font.save(root / "denied.ttf")
    if kwargs.get("font_path") == "other.ttf":
        with TTFont(FIXTURE) as font:
            font["name"].removeNames(nameID=13)
            font["name"].removeNames(nameID=14)
            font.save(root / "other.ttf")
    invoke("new_document", build="letter", body="Before")
    good = head(root)
    error = invoke("edit_text", **PARAGRAPH, **kwargs, error=code)
    assert "Before" not in json.dumps(error)
    after = head(root)
    assert after.code == code and after.snapshot == good.snapshot
    assert after.pdf_sha256 == good.pdf_sha256 and after.scene_sha256 == good.scene_sha256
    assert not list(root.rglob("asset.bin"))


def test_missing_shaper_is_explicit_and_atomic(root, invoke, monkeypatch):
    invoke("new_document", build="letter", body="Before")
    good = head(root)
    monkeypatch.setattr(fontpdf, "hb", None)
    invoke("edit_text", **PARAGRAPH, text=TELUGU, error="SHAPER_UNAVAILABLE")
    assert head(root).pdf_sha256 == good.pdf_sha256
