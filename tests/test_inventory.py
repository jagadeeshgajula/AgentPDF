"""Report geometric evidence and decline ambiguous content at object or document level."""

import hashlib
import shutil
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas


def test_mixed_inventory_is_stable_and_read_only(root, invoke, cli, editable_pdf):
    original = (root / editable_pdf).read_bytes()
    inventory = invoke("inspect_elements", path=editable_pdf)
    assert inventory == cli("inspect_elements", editable_pdf, "--page", "1")
    assert inventory["source_sha256"] == hashlib.sha256(original).hexdigest()
    assert inventory["page_count"] == 2 and not inventory["blockers"]
    sheet = inventory["pages"][0]
    assert sheet["classification"] == "mixed" and sheet["can_add"]
    assert sheet["media_box"] == sheet["crop_box"] == [0, 0, 400, 500]
    assert [item["id"] for item in sheet["elements"]] == [f"p1-e{i}" for i in range(1, 8)]
    text, box, image, border, circle, other, repeated = sheet["elements"]
    assert text["text"] == "Birds (83%) — •" and text["font"] == "Helvetica-Bold"
    assert text["size_pt"] == 18 and text["baseline_pt"] == 55 and text["origin_x_pt"] == 25
    assert text["editable"] and text["bounds"]["top_pt"] < 55
    assert box["bounds"] == box["frame"] == dict(left_pt=20, top_pt=110, width_pt=60, height_pt=40)
    assert box["editable"] and box["kind"] == "rectangle"
    assert image["width_px"] == repeated["width_px"] == 240 and image["editable"]
    assert image["bounds"]["top_pt"] == 355 and repeated["bounds"]["left_pt"] == 260
    assert border["stroke_color"] == "#0000FF" and border["stroke_width_pt"] == 2
    assert not circle["editable"] and circle["unsupported"] == "UNSUPPORTED_VECTOR_PATH"
    assert other["editable"] and other["text"] == "Keep me"
    second = invoke("inspect_elements", path=editable_pdf, page=2)["pages"][0]
    assert second["elements"][0]["id"] == "p2-e1" and second["classification"] == "text"
    invoke("inspect_elements", path=editable_pdf, page=3, error="PAGE_RANGE")
    assert (root / editable_pdf).read_bytes() == original and not list(root.glob(".agentpdf-*"))


def test_scanned_and_outlined_are_hints_not_editable_text(root, invoke, picture):
    c = Canvas(str(root / "art.pdf"), pagesize=(400, 500))
    c.drawImage(str(root / picture), 0, 0, 400, 500)
    c.showPage()
    # A closed block letter L drawn only as outlines.
    path = c.beginPath()
    path.moveTo(40, 200)
    for x, y in [(50, 200), (50, 110), (85, 110), (85, 100), (40, 100)]:
        path.lineTo(x, y)
    path.close()
    c.drawPath(path, stroke=0, fill=1)
    c.showPage()
    c.save()
    scan = invoke("inspect_elements", path="art.pdf", page=1)["pages"][0]
    assert (
        scan["classification"] == "raster_only" and "POSSIBLE_SCAN_OR_FLATTENED" in scan["issues"]
    )
    assert scan["elements"][0]["kind"] == "image" and not scan["elements"][0]["text"]
    outlines = invoke("inspect_elements", path="art.pdf", page=2)["pages"][0]
    assert "POSSIBLE_OUTLINED_TEXT" in outlines["issues"]
    assert outlines["elements"][0]["kind"] == "path" and not outlines["elements"][0]["editable"]


def test_unsupported_operator_and_form_inventories(root, invoke):
    c = Canvas(str(root / "operators.pdf"), pagesize=(400, 500))
    c.addLiteral("BT /F1 12 Tf 1 0 0 1 10 400 Tm [(First) 12 (name)] TJ ET")
    c.drawString(40, 220, "ordinary")
    c.showPage()
    c.beginForm("art", 0, 0, 44, 20)
    c.drawString(1, 2, "Nested")
    c.endForm()
    c.doForm("art")
    c.showPage()
    c.addLiteral("BX xx EX")
    c.drawString(20, 240, "Other")
    c.save()
    one, two, three = [
        invoke("inspect_elements", path="operators.pdf", page=i)["pages"][0] for i in (1, 2, 3)
    ]
    assert one["unsupported_operators"] == ["TJ"]
    assert one["elements"][0]["unsupported"] == "UNSUPPORTED_TEXT_OPERATOR"
    assert one["elements"][1]["editable"]
    assert "FORM_XOBJECT" in two["issues"] and two["elements"][0]["kind"] == "form"
    assert not three["can_add"] and not three["elements"][0]["editable"]
    assert "xx" in three["unsupported_operators"] and "UNSUPPORTED_OPERATOR" in three["issues"]


def test_embedded_font_is_reported_read_only(root, invoke):
    src = Path(__file__).parents[1] / "acceptance/references/IBMPlexMono-Regular.ttf"
    shutil.copyfile(src, root / "face.ttf")
    invoke("new_document", build="embedded")
    invoke(
        "add_text",
        build="embedded",
        page=1,
        text="Tern",
        font_path="face.ttf",
        font_license="OFL-1.1",
    )
    invoke("export_document", build="embedded", output="embedded.pdf")
    sheet = invoke("inspect_elements", path="embedded.pdf")["pages"][0]
    assert "UNSUPPORTED_FONT" in sheet["issues"]
    assert sheet["elements"][0]["text"] == "Tern" and not sheet["elements"][0]["editable"]


@pytest.mark.parametrize(
    "mode,code",
    [
        ("signature", "SIGNATURE_PRESENT"),
        ("field", "SIGNATURE_FIELD"),
        ("action", "ACTIONS_OR_ATTACHMENTS"),
        ("encrypted", "ENCRYPTED_PDF"),
    ],
)
def test_protection_before_edit(root, invoke, protected_pdf, mode, code):
    path = protected_pdf(mode)
    original = (root / path).read_bytes()
    if mode == "encrypted":
        invoke("inspect_elements", path=path, error=code)
    else:
        result = invoke("inspect_elements", path=path)
        assert code in result["blockers"] and not result["pages"][0]["can_add"]
    assert (root / path).read_bytes() == original


def test_rotated_page_bounds_in_display_coordinates(root, invoke, editable_pdf):
    writer = PdfWriter(clone_from=PdfReader(root / editable_pdf))
    writer.pages[0].rotate(90)
    writer.write(root / "turn.pdf")
    page = invoke("inspect_elements", path="turn.pdf")["pages"][0]
    assert page["rotation"] == 90 and page["width_pt"] == 500 and page["height_pt"] == 400
    assert not page["can_add"] and "UNSUPPORTED_GEOMETRY" in page["issues"]
    assert page["elements"][1]["bounds"] == dict(left_pt=350, top_pt=20, width_pt=40, height_pt=60)
