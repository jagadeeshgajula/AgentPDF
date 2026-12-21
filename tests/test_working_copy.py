"""Approved PDF copy operations through both adapters and the live preview's image path."""

import asyncio
import hashlib
import json
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject
from test_interfaces import call, server

from agentpdf.preview import Viewer, raster
from agentpdf.workspace import Workspace


@pytest.fixture
def opened(editable_pdf, invoke):
    inventory = invoke("inspect_elements", path=editable_pdf)
    receipt = invoke(
        "open_working_copy",
        build="guide",
        path=editable_pdf,
        source_sha256=inventory["source_sha256"],
        approved=True,
    )
    assert receipt["revision"] == 1
    assert receipt["source_sha256"] == receipt["pdf_sha256"] == inventory["source_sha256"]
    state = invoke("describe_document", build="guide")
    assert state["sheet"] == inventory["pages"][0]
    assert state["document_kind"] == "working_copy"
    return state


def edit(invoke, revision, op, target=None, *, error=None, page=1, **fields):
    if target is not None:
        fields["element_id"] = f"p1-e{target}"
    return invoke(
        "edit_pdf_element",
        build="guide",
        page=page,
        expected_revision=revision,
        change={"op": op, **fields},
        error=error,
    )


def test_working_copy_source_approval_and_conflicts(root, invoke, editable_pdf):
    sha = invoke("inspect_elements", path=editable_pdf)["source_sha256"]
    args = dict(build="guide", path=editable_pdf, source_sha256=sha)
    invoke("open_working_copy", **args, error="INVALID_ARGUMENT")
    invoke("open_working_copy", **args, approved=False, error="APPROVAL_REQUIRED")
    invoke(
        "open_working_copy",
        **{**args, "source_sha256": "0" * 64},
        approved=True,
        error="SOURCE_CHANGED",
    )
    assert not list(root.glob(".agentpdf-*"))
    invoke("open_working_copy", **args, approved=True)
    invoke("open_working_copy", **args, approved=True, error="ALREADY_EXISTS")
    invoke("new_document", build="guide", error="WORKING_COPY")
    invoke("add_text", build="guide", page=1, text="do not flatten", error="WORKING_COPY")
    invoke("new_document", build="native")
    invoke(
        "edit_pdf_element",
        build="native",
        page=1,
        expected_revision=1,
        change={"op": "remove", "element_id": "p1-e1"},
        error="NOT_WORKING_COPY",
    )
    invoke("export_document", build="guide", output="unverified.pdf", error="INVALID_ARGUMENT")
    invoke(
        "export_document",
        build="guide",
        expected_revision=1,
        output=editable_pdf,
        error="ALREADY_EXISTS",
    )
    receipt = invoke("export_document", build="guide", expected_revision=1, output="first.pdf")
    assert receipt["sha256"] == sha
    assert (root / "first.pdf").read_bytes() == (root / editable_pdf).read_bytes()


@pytest.mark.parametrize(
    "mode,code",
    [
        ("signature", "SIGNED_PDF"),
        ("field", "SIGNED_PDF"),
        ("action", "UNSUPPORTED_DOCUMENT"),
        ("encrypted", "ENCRYPTED_PDF"),
    ],
)
def test_no_copy_of_protected_document(root, invoke, protected_pdf, mode, code):
    path = protected_pdf(mode)
    original = (root / path).read_bytes()
    invoke(
        "open_working_copy",
        build="guide",
        path=path,
        source_sha256=hashlib.sha256(original).hexdigest(),
        approved=True,
        error=code,
    )
    assert not list(root.glob(".agentpdf-*"))
    assert (root / path).read_bytes() == original


def test_update_real_operators_and_verify_shared_image(root, opened, editable_pdf, invoke):
    original = (root / editable_pdf).read_bytes()
    before = PdfReader(BytesIO(original))
    viewer = Viewer(Workspace(root), "guide")
    first = viewer.image(1, "p1", 400)
    result = edit(
        invoke,
        1,
        "update_text",
        1,
        text="Swifts (93%) — •",
        font="Times-Bold",
        origin_x_pt=33,
        baseline_pt=47,
        color="#004466",
        size_pt=22,
    )
    assert result["applied_element"]["font"] == "Times-Bold"
    assert result["applied_element"]["text"] == "Swifts (93%) — •"
    assert result["revision"] == 2 and "change.size_pt" in result["provided_fields"]
    assert viewer.image(1, "p1", 400) == first != viewer.image(2, "p1", 400)
    result = edit(
        invoke,
        2,
        "update_rectangle",
        2,
        left_pt=48,
        height_pt=42,
        color="#FF8800",
        stroke_color="#000000",
    )
    assert result["applied_element"]["frame"]["left_pt"] == 48
    assert result["defaults_used"] == {"change.stroke_width_pt": 1}
    edit(invoke, 3, "update_rectangle", 4, stroke_width_pt=4, stroke_color="#6699CC")
    Image.new("RGBA", (84, 32), (255, 0, 0, 180)).save(root / "red.png")
    replacement = edit(
        invoke, 4, "update_image", 3, path="red.png", left_pt=35, width_pt=100, opacity=0.7
    )
    assert replacement["applied_element"]["width_px"] == 84
    assert replacement["applied_element"]["opacity"] == pytest.approx(0.7)
    edit(invoke, 5, "update_image", 3, top_pt=375)
    edit(invoke, 6, "update_text", 1, text="Swifts (99%)")
    state = invoke("describe_document", build="guide")
    assert state["revision"] == 7
    assert state["sheet"]["elements"][4:] == opened["sheet"]["elements"][4:]
    text = invoke("extract_document", build="guide")["pages"][0]["text"]
    assert "Swifts (99%)" in text and "Birds" not in text
    output = invoke("export_document", build="guide", expected_revision=7, output="new.pdf")
    data = (root / "new.pdf").read_bytes()
    assert hashlib.sha256(data).hexdigest() == output["sha256"] == state["pdf_sha256"]
    assert (root / editable_pdf).read_bytes() == original
    assert (root / ".agentpdf-build-guide/event-0001/document.pdf").read_bytes() == original
    after = PdfReader(BytesIO(data))
    assert after.metadata.title == before.metadata.title
    assert after.pages[1].get_contents().get_data() == before.pages[1].get_contents().get_data()
    assert raster(data, 1, 400) == raster(original, 1, 400)
    assert b"Birds" not in after.pages[0].get_contents().get_data()
    recorded = invoke("inspect_elements", path="new.pdf")["pages"][0]
    assert recorded == state["sheet"]
    with Image.open(BytesIO(first)) as pixels, Image.open(BytesIO(raster(data, 0, 400))) as changed:
        assert pixels.getpixel((76, 390)) != changed.getpixel((76, 390))
        assert (
            pixels.crop((250, 350, 400, 410)).tobytes()
            == changed.crop((250, 350, 400, 410)).tobytes()
        )
        assert (
            pixels.crop((200, 80, 400, 302)).tobytes()
            == changed.crop((200, 80, 400, 302)).tobytes()
        )


def test_removals_additions_and_id_stability(root, opened, invoke, picture):
    for i in range(1, 4):
        result = edit(invoke, i, "remove", i)
        assert result["removed"] and result["applied_element"] is None
    text = edit(
        invoke,
        4,
        "add_text",
        text=r"A (B) \ 50% ET",
        font="Courier",
        size_pt=12,
        origin_x_pt=40,
        baseline_pt=54,
        color="#191919",
    )
    assert text["element_id"] == "p1-e8"
    edit(
        invoke,
        5,
        "add_rectangle",
        left_pt=40,
        top_pt=66,
        width_pt=250,
        height_pt=5,
        color="#DF3100",
    )
    image = edit(
        invoke, 6, "add_image", path=picture, left_pt=40, top_pt=100, width_pt=160, height_pt=60
    )
    assert image["defaults_used"] == {"change.opacity": 1}
    edit(invoke, 7, "update_image", 10, left_pt=50, opacity=0.4)
    edit(invoke, 8, "update_rectangle", 9, color="#759aca")
    edit(invoke, 9, "update_text", 8, size_pt=14)
    invoke("export_document", build="guide", expected_revision=10, output="changed.pdf")
    page = invoke("inspect_elements", path="changed.pdf")["pages"][0]
    assert [obj["id"] for obj in page["elements"]] == [f"p1-e{i}" for i in range(4, 11)]
    assert page["elements"][:4] == opened["sheet"]["elements"][3:]
    assert page["elements"][-2]["color"] == "#759ACA"
    assert page["elements"][-3]["text"] == r"A (B) \ 50% ET"
    assert page["elements"][-1]["frame"]["left_pt"] == 50
    assert b"Birds" not in PdfReader(root / "changed.pdf").pages[0].get_contents().get_data()


def test_edit_rollback_for_invalid_target_geometry_and_style(root, opened, invoke):
    edit(invoke, 2, "remove", 1, error="STALE_REVISION")
    edit(invoke, 1, "remove", 1, page=2, error="UNKNOWN_ELEMENT")
    edit(invoke, 1, "remove", 5, error="UNSUPPORTED_ELEMENT")
    edit(invoke, 1, "update_image", 1, width_pt=10, error="WRONG_ELEMENT_TYPE")
    edit(invoke, 1, "update_text", 1, error="NO_CHANGE")
    edit(invoke, 1, "update_text", 1, text="పక్షి", error="UNSUPPORTED_TEXT")
    edit(invoke, 1, "update_text", 1, text="Long title", origin_x_pt=395, error="LAYOUT_OVERFLOW")
    edit(invoke, 1, "update_rectangle", 2, stroke_width_pt=6, error="INVALID_ARGUMENT")
    edit(invoke, 1, "update_image", 3, path="../bad.png", error="UNSAFE_PATH")
    invoke(
        "export_document",
        build="guide",
        expected_revision=2,
        output="stale.pdf",
        error="STALE_REVISION",
    )
    assert not (root / "stale.pdf").exists()
    assert invoke("describe_document", build="guide") == opened
    edit(invoke, 1, "remove", 2)
    edit(invoke, 1, "remove", 1, error="STALE_REVISION")
    edit(invoke, 2, "remove", 2, error="UNKNOWN_ELEMENT")


def test_shared_page_contents_are_not_replaced_in_place(root, editable_pdf, invoke):
    writer = PdfWriter(clone_from=PdfReader(root / editable_pdf))
    a, b = writer.pages
    b[NameObject("/Contents")] = a.raw_get("/Contents")
    b[NameObject("/Resources")] = writer._add_object(a["/Resources"])
    writer.write(root / "shared.pdf")
    before = (root / "shared.pdf").read_bytes()
    invoke(
        "open_working_copy",
        build="guide",
        path="shared.pdf",
        approved=True,
        source_sha256=hashlib.sha256(before).hexdigest(),
    )
    edit(invoke, 1, "update_text", 1, text="Page one")
    invoke("export_document", build="guide", expected_revision=2, output="separate.pdf")
    after = (root / "separate.pdf").read_bytes()
    assert raster(before, 0, 400) != raster(after, 0, 400)
    assert raster(before, 1, 400) == raster(after, 1, 400)


def test_mcp_schemas_readback_and_cli_export(root, editable_pdf, cli):
    async def run():
        async with server(root) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert tools["inspect_elements"].annotations.read_only_hint
            assert not tools["open_working_copy"].annotations.read_only_hint
            schema = tools["edit_pdf_element"].input_schema
            assert "expected_revision" in schema["required"]
            assert len(schema["properties"]["change"]["oneOf"]) == 9
            info = await call(session, "inspect_elements", path=editable_pdf)
            receipt = await call(
                session,
                "open_working_copy",
                build="guide",
                path=editable_pdf,
                approved=True,
                source_sha256=info["source_sha256"],
            )
            await call(
                session,
                "edit_pdf_element",
                build="guide",
                page=1,
                expected_revision=receipt["revision"],
                change=dict(op="update_text", element_id="p1-e1", text="Nightjar"),
            )
            state = await call(session, "describe_document", build="guide", page=1)
            assert state["sheet"]["elements"][0]["text"] == "Nightjar"
            return state["revision"]

    revision = asyncio.run(run())
    args = dict(build="guide", expected_revision=revision, output="bird.pdf")
    receipt = cli("export_document", "-", stdin=json.dumps(args).encode())
    assert receipt["revision"] == 2
    assert "Nightjar" in cli("extract", "bird.pdf")["pages"][0]["text"]


def test_restyle_preserves_repeated_spaces_from_text_operand(root, invoke):
    from reportlab.pdfgen.canvas import Canvas

    title = "TIDELINE    /    COASTAL FIELD NOTES"
    drawing = Canvas(str(root / "spacing.pdf"), pagesize=(480, 536))
    drawing.setFont("Helvetica-Bold", 10)
    drawing.drawString(36, 493, title)
    drawing.save()
    info = invoke("inspect_elements", path="spacing.pdf")
    (text,) = info["pages"][0]["elements"]
    assert text["editable"] and text["text"] == title
    invoke(
        "open_working_copy",
        build="guide",
        path="spacing.pdf",
        approved=True,
        source_sha256=info["source_sha256"],
    )
    change = edit(invoke, 1, "update_text", 1, color="#382859")
    assert change["applied_element"]["text"] == title
    invoke("export_document", build="guide", expected_revision=2, output="restyled.pdf")
    assert PdfReader(root / "restyled.pdf").pages[0].extract_text().strip() == title


def test_stroked_line_is_updated_added_and_removed(root, invoke):
    from reportlab.pdfgen.canvas import Canvas

    drawing = Canvas(str(root / "drawing.pdf"), pagesize=(400, 500), pdfVersion=(1, 7))
    drawing.setStrokeColorRGB(1, 0, 0)
    drawing.setLineWidth(2)
    drawing.line(27, 420, 372, 420)
    drawing.save()
    info = invoke("inspect_elements", path="drawing.pdf")
    original = info["pages"][0]["elements"][0]
    assert original["kind"] == "line" and original["stroke_color"] == "#FF0000"
    assert original["segment"] == dict(start_x_pt=27, start_y_pt=80, end_x_pt=372, end_y_pt=80)
    invoke(
        "open_working_copy",
        build="guide",
        path="drawing.pdf",
        approved=True,
        source_sha256=info["source_sha256"],
    )
    points = dict(start_x_pt=72, start_y_pt=125, end_x_pt=337, end_y_pt=291)
    changed = edit(
        invoke, 1, "update_line", 1, stroke_color="#002233", stroke_width_pt=4, segment=points
    )
    assert changed["applied_element"]["segment"] == points
    assert changed["applied_element"]["stroke_color"] == "#002233"
    edit(
        invoke,
        2,
        "add_line",
        segment=original["segment"],
        stroke_color="#443399",
        stroke_width_pt=2,
    )
    edit(invoke, 3, "remove", 1)
    invoke("export_document", build="guide", expected_revision=4, output="out.pdf")
    assert (root / "out.pdf").read_bytes().startswith(b"%PDF-1.7")
    (line,) = invoke("inspect_elements", path="out.pdf")["pages"][0]["elements"]
    assert line["id"] == "p1-e2" and line["segment"] == original["segment"]


def test_add_to_blank_and_verify_transparency_version(root, invoke):
    writer = PdfWriter()
    writer.add_blank_page(width=320, height=400)
    writer.write(root / "blank.pdf")
    before = invoke("inspect_elements", path="blank.pdf")
    assert before["pages"][0]["classification"] == "blank"
    invoke(
        "open_working_copy",
        build="guide",
        path="blank.pdf",
        approved=True,
        source_sha256=before["source_sha256"],
    )
    Image.new("RGBA", (80, 40), (180, 45, 65, 99)).save(root / "alpha.png")
    edit(invoke, 1, "add_image", path="alpha.png", left_pt=20, top_pt=25, width_pt=80, height_pt=40)
    invoke("export_document", build="guide", expected_revision=2, output="alpha.pdf")
    reader = PdfReader(root / "alpha.pdf")
    assert reader.pdf_header >= "%PDF-1.4"
    (image,) = reader.pages[0]["/Resources"]["/XObject"].values()
    assert image.get_object()["/SMask"].get_data() == bytes([99]) * 80 * 40


def test_failed_post_edit_check_never_commits(root, opened, invoke, monkeypatch):
    from agentpdf import working_copy

    original = working_copy.rewrite

    def misreported(*args):
        data, key, expected = original(*args)
        expected.text = "A different result"
        return data, key, expected

    monkeypatch.setattr(working_copy, "rewrite", misreported)
    edit(invoke, 1, "update_text", 1, text="Revised", error="EDIT_VERIFICATION_FAILED")
    assert invoke("describe_document", build="guide") == opened
    assert not (root / ".agentpdf-build-guide/event-0002/document.pdf").exists()


def test_multiple_text_runs_clip_and_inline_images_are_read_only(root, invoke):
    from reportlab.pdfgen.canvas import Canvas

    drawing = Canvas(str(root / "limited.pdf"), pagesize=(400, 500))
    drawing.addLiteral("BT /F1 12 Tf 10 410 Td (First) Tj 0 -25 Td (Second) Tj ET")
    drawing.addLiteral("q 10 80 20 40 re W n 0 80 200 40 re f Q")
    drawing.showPage()
    drawing.drawInlineImage(Image.new("RGB", (8, 6), "teal"), 20, 40)
    drawing.save()
    one = invoke("inspect_elements", path="limited.pdf")["pages"][0]
    assert not any(el["editable"] for el in one["elements"])
    assert {"MULTI_RUN_TEXT", "CLIPPED_CONTENT"} <= set(one["issues"])
    two = invoke("inspect_elements", path="limited.pdf", page=2)["pages"][0]
    assert not two["can_add"] and "INLINE_IMAGE" in two["issues"]
    assert two["elements"][0]["kind"] == "image" and not two["elements"][0]["editable"]
