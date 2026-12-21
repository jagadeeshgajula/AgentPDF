"""Discovery, exact licensed face selection and copying a draft to another host."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from pypdf import PdfReader

from agentpdf import catalog
from agentpdf.core import OPERATIONS, execute
from agentpdf.workspace import Workspace

FIXTURE = Path(__file__).parents[1] / "acceptance/references/IBMPlexMono-Regular.ttf"
TARGET = dict(build="notes", page=1)


@pytest.fixture
def drop_in(root):
    fonts = root / "fonts"
    fonts.mkdir()
    return shutil.copyfile(FIXTURE, fonts / "unrelated filename.ttf")


def test_drop_in_names_rights_collisions_and_missing_glyphs(root, invoke, drop_in):
    fonts = drop_in.parent
    shutil.copyfile(drop_in, fonts / "same.ttf")
    (fonts / "broken.ttf").write_bytes(b"broken")
    face = TTFont(drop_in)
    face["OS/2"].fsType = 0x100
    face.save(fonts / "blocked.ttf")
    get = dict(source="workspace", text="Hello 漢")
    result = invoke("list_fonts", **get)
    assert result["total"] == 2 and not result["truncated"]
    assert "filename" not in json.dumps(result) and str(root) not in json.dumps(result)
    assert result["skipped"] == {"UNSUPPORTED_FONT": 1}
    allowed, denied = sorted(result["fonts"], key=lambda f: f["embedding"])
    assert all(row["name_collision"] for row in result["fonts"])
    assert allowed["family"] == "IBM Plex Mono" and allowed["style"] == "Regular"
    assert allowed["missing_codepoints"] == ["U+6F22"]
    assert allowed["font_id"] == "workspace-" + hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert denied["embedding"] == "restricted"
    drop_in.rename(fonts / "renamed.ttf")
    assert invoke("list_fonts", **get) == result
    page1 = invoke("list_fonts", **get, limit=1)
    page2 = invoke("list_fonts", **get, limit=1, offset=page1["next_offset"])
    assert page2["next_offset"] is None
    assert page1["fonts"] + page2["fonts"] == result["fonts"]
    invoke("new_document", build="notes")
    req = dict(**TARGET, text="School", font_id=allowed["font_id"])
    invoke("add_text", **req, error="FONT_LICENSE_REQUIRED")
    req["font_license"] = "OFL-1.1"
    invoke("add_text", **req, font_path="same.ttf", error="INVALID_ARGUMENT")
    invoke("add_text", **req, bold=True, error="FONT_STYLE_UNAVAILABLE")
    invoke("add_text", **{**req, "font_id": denied["font_id"]}, error="FONT_EMBEDDING_RESTRICTED")
    result = invoke("add_text", **req)
    applied = result["applied_text_styles"][0]
    assert applied["font_id"] == allowed["font_id"] and not applied["fallback_fonts"]
    assert result["revision"] == 2 and "font_family" not in result["defaults_used"]
    shutil.rmtree(fonts)
    for text in ["漢", "తెలుగు"]:
        invoke("edit_text", **TARGET, text=text, element_id="e1", error="MISSING_GLYPH")
    assert invoke("describe_document", **TARGET)["pdf_sha256"] == result["pdf_sha256"]
    more = invoke("add_text", **{**req, "text": "River"})
    assert more["applied_text_styles"][0]["font_asset"] == applied["font_asset"]
    changed = invoke("edit_text", **TARGET, element_id="e1", font="Times-Roman")
    assert changed["applied_text_styles"][0]["font_id"] is None


def test_installation_is_not_permission_and_draft_reopens_elsewhere(root, invoke, monkeypatch):
    rows = invoke("list_fonts", source="system", family="JetBrains Mono", text="Atlas")["fonts"]
    regular = next((f for f in rows if f["postscript_name"] == "JetBrainsMono-Regular"), None)
    if regular is None:
        pytest.skip("Optional installed OFL test face is absent")
    assert regular["source"] == "system" and regular["missing_codepoints"] == []
    assert str(Path.home()) not in json.dumps(regular)
    invoke("new_document", build="notes")
    req = dict(**TARGET, text="Atlas", font_id=regular["font_id"])
    invoke("add_text", **req, error="FONT_LICENSE_REQUIRED")
    result = invoke("add_text", **req, font_license="OFL-1.1")
    applied = result["applied_text_styles"][0]
    assert applied["font"] == regular["postscript_name"]
    assert applied["font_asset"]["sha256"] == regular["font_id"].split("-")[1]
    new_root = root.parent / "other"
    shutil.copytree(root / ".agentpdf-build-notes", new_root / ".agentpdf-build-notes")
    monkeypatch.setattr(catalog, "system_roots", lambda: [])
    execute(
        Workspace(new_root), OPERATIONS["edit_text"], dict(**TARGET, element_id="e1", text="Map")
    )
    execute(
        Workspace(new_root), OPERATIONS["export_document"], dict(build="notes", output="map.pdf")
    )
    page = PdfReader(new_root / "map.pdf").pages[0]
    assert page.extract_text().strip() == "Map"
    fonts = [ref.get_object() for ref in page["/Resources"]["/Font"].values()]
    embedded = [font for font in fonts if font["/Subtype"] == "/Type0"]
    assert len(embedded) == 1 and embedded[0]["/BaseFont"].endswith("+JetBrainsMono-Regular")
    assert (
        embedded[0]["/DescendantFonts"][0].get_object()["/FontDescriptor"]["/FontFile2"].get_data()
    )


def test_discovery_does_not_follow_links_or_substitute_stale_id(invoke, root, drop_in, monkeypatch):
    outside = root.parent / "system"
    outside.mkdir()
    shutil.copyfile(FIXTURE, outside / "same.ttf")
    monkeypatch.setattr(catalog, "system_roots", lambda: [outside])
    rows = invoke("list_fonts")["fonts"]
    assert {row["source"] for row in rows} == {"workspace", "system"}
    assert rows[0]["font_id"] != rows[1]["font_id"] and all(row["name_collision"] for row in rows)
    key = invoke("list_fonts", source="workspace")["fonts"][0]["font_id"]
    drop_in.write_bytes(b"changed")
    invoke("new_document", build="notes")
    invoke(
        "add_text",
        **TARGET,
        font_id=key,
        text="Map",
        font_license="OFL-1.1",
        error="FONT_NOT_FOUND",
    )
    try:
        (drop_in.parent / "link.ttf").symlink_to(outside / "same.ttf")
    except OSError:
        pytest.skip("Host lacks symlink permission")
    result = invoke("list_fonts", source="workspace")
    assert result["fonts"] == [] and result["skipped"]["UNSAFE_PATH"] == 1
