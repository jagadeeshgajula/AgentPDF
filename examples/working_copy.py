"""Offline stdio example. Running it authorizes edits solely to its new synthetic fixture."""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from PIL import Image, ImageDraw
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from agentpdf.preview import Viewer
from agentpdf.workspace import Workspace


def harbor(path: Path, dusk: bool) -> None:
    """Two small, locally drawn rasters with matching geometry."""
    sky, sea, hills, pier, sun = (
        ("#FC9E75", "#714F85", "#B65773", "#372955", "#FFE2A3")
        if dusk
        else ("#C8E8EA", "#378C99", "#7DB4B3", "#183E4B", "#FFF3CF")
    )
    with Image.new("RGB", (816, 408), sky) as image:
        draw = ImageDraw.Draw(image)
        x = 580 if dusk else 248
        draw.ellipse((x - 82, 72, x + 82, 236), sun)
        draw.polygon([(0, 128), (134, 180), (177, 161), (360, 240), (0, 240)], hills)
        draw.polygon([(455, 240), (745, 138), (816, 158), (816, 240)], hills)
        draw.rectangle((0, 236, 816, 408), sea)
        for index, half_width in enumerate([72, 35, 58, 26, 16, 24, 10]):
            y = 238 + index * 15
            draw.rectangle((x - half_width, y, x + half_width, y + 4), sun)
        draw.polygon([(0, 194), (78, 211), (177, 285), (0, 285)], pier)
        draw.polygon([(816, 218), (698, 252), (643, 305), (816, 305)], pier)
        draw.polygon([(88, 235), (101, 110), (129, 110), (142, 235)], "#FFF6DD")
        draw.rectangle((92, 100, 138, 117), pier)
        draw.rectangle((105, 72, 125, 99), sun)
        draw.polygon([(89, 72), (115, 48), (141, 72)], pier)
        draw.rectangle((108, 190, 122, 235), pier)
        draw.polygon([(351, 322), (481, 322), (454, 345), (375, 345)], pier)
        draw.polygon([(417, 171), (417, 313), (347, 313)], "#FFF6DD")
        draw.polygon([(426, 203), (426, 313), (479, 313)], sun)
        for left, top in [(44, 346), (205, 367), (342, 373), (625, 351), (700, 370)]:
            draw.rectangle((left, top, left + 80, top + 3), hills)
        image.save(path)


def make_source(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=False)
    dawn = directory / "dawn.png"
    harbor(dawn, dusk=False)
    harbor(directory / "dusk.bmp", dusk=True)
    # Use pixel data so the PDF resource name is independent of the workspace path.
    picture = ImageReader(str(dawn))
    source = directory / "source.pdf"
    canvas = Canvas(str(source), pagesize=(480, 536), invariant=1)
    canvas.setTitle("Tideline field notes")
    for number, title in enumerate(("Harbor at dawn", "Reference view"), start=1):
        canvas.setFillColor(HexColor("#193F4C"))
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(36, 493, "TIDELINE    /    COASTAL FIELD NOTES")
        canvas.setFont("Times-Bold", 44)
        canvas.drawString(34, 423, title)
        canvas.setStrokeColor(HexColor("#318088"))
        canvas.setLineWidth(1)
        canvas.line(36, 475, 444, 475)
        # Both pages refer to the same image XObject.
        canvas.drawImage(picture, 36, 191, width=408, height=204)
        canvas.setFillColor(HexColor("#D6EEEC"))
        canvas.rect(36, 139, 408, 40, fill=1, stroke=0)
        canvas.setFillColor(HexColor("#193F4C"))
        canvas.setFont("Helvetica-Bold", 11)
        canvas.drawString(50, 155, "MORNING WATCH    /    06:10")
        canvas.setFont("Times-Roman", 17)
        canvas.drawString(36, 97, "A single sail passes the breakwater.")
        canvas.setFont("Helvetica", 10)
        canvas.drawString(36, 40, "West Pier    /    Observation station 04")
        canvas.drawRightString(444, 40, f"{number}    /    2")
        canvas.showPage()
    canvas.save()
    return source


def changes(sheet):
    def identity(kind, text=None):
        (match,) = [
            item
            for item in sheet["elements"]
            if item["kind"] == kind and item["text"] == text and item["editable"]
        ]
        return match["id"]

    return [
        dict(
            op="update_text",
            element_id=identity("text", "Harbor at dawn"),
            text="Harbor at dusk",
            font="Times-Bold",
            color="#382859",
        ),
        dict(op="update_rectangle", element_id=identity("rectangle"), color="#FEE0D1"),
        dict(
            op="update_line", element_id=identity("line"), stroke_color="#B65773", stroke_width_pt=2
        ),
        dict(op="update_image", element_id=identity("image"), path="dusk.png"),
        dict(op="remove", element_id=identity("text", "MORNING WATCH    /    06:10")),
        dict(
            op="add_text",
            text="EVENING WATCH    /    18:35",
            origin_x_pt=50,
            baseline_pt=381,
            font="Helvetica-Bold",
            size_pt=11,
            color="#382859",
        ),
    ]


async def run(directory: Path) -> None:
    source = make_source(directory)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    viewer = Viewer(Workspace(directory), "harbor")
    params = StdioServerParameters(
        command=sys.executable, args=["-I", "-m", "agentpdf.server", "--workspace", str(directory)]
    )
    async with Client(params, read_timeout_seconds=30) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert "import_image_url" not in tools
        assert "change" in tools["edit_pdf_element"].input_schema["required"]

        async def call(name, **arguments):
            result = (await client.call_tool(name, arguments)).structured_content
            if not result["ok"]:
                detail = await client.call_tool(
                    "get_operation", {"operation_id": result["operation_id"]}
                )
                raise RuntimeError(detail.structured_content["result"])
            return result["result"]

        before = await call("inspect_elements", path=source.name, page=1)
        reference = await call("inspect_elements", path=source.name, page=2)
        assert not before["blockers"] and before["source_sha256"] == digest
        plan = changes(before["pages"][0])
        imported = await call("import_image", path="dusk.bmp", output="dusk.png")
        assert (
            imported["sha256"] == hashlib.sha256((directory / "dusk.png").read_bytes()).hexdigest()
        )
        copy = await call(
            "open_working_copy",
            path=source.name,
            build="harbor",
            source_sha256=digest,
            approved=True,
        )
        assert copy["pdf_sha256"] == digest and copy["revision"] == 1
        (directory / "before.png").write_bytes(viewer.image(1, "p1", 960))
        original_page_two = viewer.image(1, "p2", 960)
        receipts = []
        for change in plan:
            current = await call("describe_document", build="harbor", page=1)
            receipt = await call(
                "edit_pdf_element",
                build="harbor",
                page=1,
                expected_revision=current["revision"],
                change=change,
            )
            assert receipt["revision"] == current["revision"] + 1
            assert not receipt["null_fields"] and not receipt["defaults_used"]
            assert all(f"change.{key}" in receipt["provided_fields"] for key in change)
            assert receipt["removed"] == (change["op"] == "remove")
            if not receipt["removed"]:
                assert receipt["applied_element"]["id"] == receipt["element_id"]
            if "element_id" in change:
                assert receipt["element_id"] == change["element_id"]
            receipts.append(receipt)

        final = await call("describe_document", build="harbor", page=1)
        second = await call("describe_document", build="harbor", page=2)
        assert second["sheet"] == reference["pages"][0]
        snapshot = viewer.state(0)["snapshot"]
        (directory / "after.png").write_bytes(viewer.image(snapshot, "p1", 960))
        assert viewer.image(snapshot, "p2", 960) == original_page_two
        export = await call(
            "export_document",
            build="harbor",
            expected_revision=final["revision"],
            output="harbor-edited.pdf",
        )
        output = directory / export["output"]
        assert (
            export["sha256"]
            == final["pdf_sha256"]
            == hashlib.sha256(output.read_bytes()).hexdigest()
        )
        assert (await call("inspect", path=output.name))["page_count"] == 2
        after = await call("inspect_elements", path=output.name, page=1)
        assert after["pages"][0] == final["sheet"]
        assert (await call("inspect_elements", path=output.name, page=2))["pages"] == reference[
            "pages"
        ]
        extracted = await call("extract", path=output.name)
        first_text = extracted["pages"][0]["text"]
        assert "Harbor at dusk" in first_text and "EVENING WATCH" in first_text
        assert "Harbor at dawn" not in first_text and "MORNING WATCH" not in first_text
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        evidence = dict(
            before=before,
            imported=imported,
            edits=receipts,
            after=after,
            export=export,
            extraction=extracted,
            page_two_pixels_identical=True,
        )
        (directory / "readback.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        print(
            f"PASS. {len(receipts)} edits at revision {final['revision']}. Original hash and page 2 match."
        )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with normal Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="A new directory for the synthetic example.")
    asyncio.run(run(parser.parse_args().workspace.absolute()))
