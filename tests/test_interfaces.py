"""Black-box tests. Both adapters run as subprocesses with their own Python interpreter."""

import asyncio
import hashlib
import json
import sys

from conftest import document
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from pypdf import PdfWriter

from agentpdf.limits import MAX_REQUEST


def hashes(root):
    return {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in ("a.pdf", "b.pdf")}


def samples(picture):
    first = document("Alpha")
    first["pages"].append({"blocks": [{"kind": "image", "path": picture}]})
    return first, document("Bravo")


def verify_result(pages):
    assert [p["page"] for p in pages] == [1, 2, 3]
    assert "Bravo" in pages[0]["text"] and "Alpha" in pages[1]["text"]
    assert all("DRAFT" in page["text"] for page in pages)


def test_cli_create_merge_reorder_stamp_extract_and_restore(cli, root, picture):
    first, second = samples(picture)
    (root / "input.json").write_text(json.dumps(first), encoding="utf-8-sig")
    cli("create", "input.json", "--output", "a.pdf")
    cli("create", "-", "-o", "b.pdf", stdin=json.dumps(second).encode())
    before = hashes(root)
    assert cli("inspect", "a.pdf")["page_count"] == 2
    warning = cli("extract", "a.pdf", "--pages", "2")["pages"][0]["warnings"][0]
    assert warning["code"] == "POSSIBLE_OCR"
    cli("merge", "a.pdf", "b.pdf", "-o", "merged.pdf")
    cli("reorder", "merged.pdf", "--pages", "3,1,2", "-o", "ordered.pdf")
    cli("stamp", "ordered.pdf", "--text", "DRAFT", "-o", "stamped.pdf")
    verify_result(cli("extract", "stamped.pdf")["pages"])
    assert before == hashes(root)
    original = (root / "stamped.pdf").read_bytes()
    cli("trash", "stamped.pdf", error="CONFIRM_REQUIRED")
    assert (root / "stamped.pdf").read_bytes() == original
    receipt = cli("trash", "stamped.pdf", "--confirm")
    assert receipt["moved"] and not (root / "stamped.pdf").exists()
    cli("restore", receipt["id"], error="CONFIRM_REQUIRED")
    assert not (root / "stamped.pdf").exists()
    result = cli("restore", receipt["id"], "--confirm")
    assert result["restored"] and (root / "stamped.pdf").read_bytes() == original
    assert hashes(root) == before


def test_cli_split_rotate_insert_remove_and_watermark(cli, root, sample):
    assert cli("split", sample, "--output-dir", "p", "--starts", "2")["page_counts"] == [1, 2]
    cli("rotate", sample, "--degrees", "270", "--pages", "1", "-o", "rot.pdf")
    assert cli("inspect", "rot.pdf")["pages"][0]["rotation"] == 270
    cli("insert", "rot.pdf", "p/part-002.pdf", "--before", "2", "--pages", "2", "-o", "add.pdf")
    cli("remove", "add.pdf", "--pages", "1,3,4", "-o", "last.pdf")
    assert "Third" in cli("extract", "last.pdf")["pages"][0]["text"]
    cli("stamp", sample, "--mode", "watermark", "--text", "WM", "--pages", "2", "-o", "wm.pdf")
    assert "WM" in cli("extract", "wm.pdf")["pages"][1]["text"]


def test_cli_rejections_are_json(cli, sample, root):
    outside = root.parent / "outside.pdf"
    original = (root / sample).read_bytes()
    outside.write_bytes(original)
    cli("inspect", "../outside.pdf", error="UNSAFE_PATH")
    cli("extract", str(outside), error="UNSAFE_PATH")
    cli("create", "../input.json", "-o", "out.pdf", error="UNSAFE_PATH")
    cli("rotate", sample, "--degrees", "90", "-o", "../outside.pdf", error="UNSAFE_PATH")
    cli("trash", "../outside.pdf", "--confirm", error="UNSAFE_PATH")
    cli("trash", sample, "--conf", error="INVALID_ARGUMENT")
    cli("purge", sample, error="INVALID_ARGUMENT")
    cli("trash_preview", sample, error="INVALID_ARGUMENT")
    cli("extract", sample, "--pages", "bad", error="INVALID_ARGUMENT")
    cli("create", "-", "-o", "bad.pdf", stdin=b"{", error="INVALID_JSON")
    cli("create", "-", "-o", "bad.pdf", stdin=b"x" * (MAX_REQUEST + 1), error="REQUEST_LIMIT")
    cli("merge", sample, sample, "-o", sample, error="ALREADY_EXISTS")
    assert outside.read_bytes() == original == (root / sample).read_bytes()


def server(root, *options) -> Client:
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "agentpdf.server", "--workspace", str(root), *options],
        ),
        read_timeout_seconds=30,
    )


async def call(session: Client, name: str, *, error=None, **arguments):
    response = await session.call_tool(name, arguments)
    data = response.structured_content
    assert data == json.loads(response.content[0].text)
    if error:
        assert response.is_error and data["ok"] is False and data["error"]["code"] == error, data
        return data["error"]
    assert not response.is_error and data["ok"] is True, data
    return data["result"]


def test_private_text_stays_out_of_logs_and_errors(root, cli, capfd):
    marker = "Synthetic private document marker"
    cli("new_document", "-", stdin=json.dumps({"build": "private", "body": marker}).encode())
    invalid = {"build": "private", "text": marker + "\nsecond line"}
    error = cli("set_header", "-", stdin=json.dumps(invalid).encode(), error="INVALID_ARGUMENT")
    assert marker not in json.dumps(error)

    async def run():
        async with server(root) as session:
            result = await call(session, "set_header", error="INVALID_ARGUMENT", **invalid)
            assert marker not in json.dumps(result)
            text = await call(session, "extract_document", build="private")
            assert marker in text["pages"][0]["text"]

    asyncio.run(run())
    out, err = capfd.readouterr()
    assert marker not in out + err
    events = list((root / ".agentpdf-build-private").glob("event-*/event.json"))
    assert len(events) == 3
    assert all(marker not in entry.read_text(encoding="utf-8") for entry in events)


def test_typography_discovery_and_cli_readback(root, cli):
    async def run():
        async with server(root) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            for name in ("add_text", "edit_text"):
                fields = tools[name].input_schema["properties"]
                assert {
                    "font",
                    "font_family",
                    "font_path",
                    "font_id",
                    "font_license",
                    "color",
                    "bold",
                    "italic",
                    "underline",
                    "strikethrough",
                    "align",
                    "size_pt",
                    "line_spacing",
                    "char_spacing_pt",
                } <= fields.keys()
            await call(session, "new_document", build="type", heading="Library")
            result = await call(
                session,
                "edit_text",
                build="type",
                page=1,
                element_id="e1",
                text="Library తెలుగు",
                size_pt=24,
                italic=True,
                underline=True,
            )
            return result["applied_text_styles"][0]

    applied = asyncio.run(run())
    assert applied["font"] == "Helvetica-BoldOblique"
    assert applied["fallback_fonts"] == ["NotoSansTelugu-Bold"]
    paragraph = cli("describe_document", "-", stdin=b'{"build":"type"}')["sheet"]["elements"][0]
    assert paragraph["text"] == "Library తెలుగు"
    assert {key: paragraph[key] for key in applied} == applied


def test_real_stdio_mcp_all_tools_and_preview_only(root, picture):
    async def run():
        async with server(root) as session:
            assert session.server_info.name == "AgentPDF"
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert set(tools) == {
                "get_operation",
                "list_fonts",
                "create",
                "inspect",
                "inspect_elements",
                "open_working_copy",
                "edit_pdf_element",
                "extract",
                "merge",
                "split",
                "rotate",
                "reorder",
                "insert",
                "remove",
                "stamp",
                "review_heading",
                "trash_preview",
                "new_document",
                "add_page",
                "delete_page",
                "reorder_pages",
                "set_page_layout",
                "add_text",
                "add_shape",
                "set_color",
                "set_background",
                "set_gradient",
                "set_header",
                "set_footer",
                "set_page_numbers",
                "set_watermark",
                "edit_text",
                "describe_document",
                "extract_document",
                "import_image",
                "place_image",
                "edit_image",
                "clip_image",
                "replace_image",
                "export_document",
            }
            for tool in tools.values():
                assert tool.input_schema["additionalProperties"] is False
                assert "workspace" not in tool.input_schema["properties"]
                assert tool.output_schema["properties"]["ok"]["const"] is True
                assert tool.annotations.open_world_hint is False
            assert tools["trash_preview"].annotations.read_only_hint
            assert tools["get_operation"].annotations.read_only_hint
            assert tools["list_fonts"].annotations.read_only_hint
            assert tools["extract_document"].annotations.read_only_hint
            first, second = samples(picture)
            await call(session, "create", document=first, output="a.pdf")
            await call(session, "create", document=second, output="b.pdf")
            before = hashes(root)
            report = await call(
                session, "review_heading", path="a.pdf", heading="Alpha", font="Helvetica"
            )
            assert report["status"] == "PASS" and report["observed"]["left_margin_pt"] == 72
            data = await call(session, "inspect", path="a.pdf")
            assert data["page_count"] == 2 and data["metadata"]["title"] == "Survey"
            data = await call(session, "extract", path="a.pdf", pages=[2])
            assert data["pages"][0]["warnings"][0]["code"] == "POSSIBLE_OCR"
            await call(session, "merge", inputs=["a.pdf", "b.pdf"], output="merged.pdf")
            await call(session, "reorder", path="merged.pdf", pages=[3, 1, 2], output="ordered.pdf")
            await call(session, "stamp", path="ordered.pdf", text="DRAFT", output="stamped.pdf")
            verify_result((await call(session, "extract", path="stamped.pdf"))["pages"])
            parts = await call(session, "split", path="stamped.pdf", output_dir="parts")
            assert parts["page_counts"] == [1, 1, 1]
            await call(session, "rotate", path="a.pdf", pages=[2], degrees=180, output="rot.pdf")
            assert (await call(session, "inspect", path="rot.pdf"))["pages"][1]["rotation"] == 180
            await call(
                session, "insert", path="a.pdf", source="b.pdf", before=2, output="added.pdf"
            )
            await call(session, "remove", path="added.pdf", pages=[1, 3], output="one.pdf")
            assert "Bravo" in (await call(session, "extract", path="one.pdf"))["pages"][0]["text"]
            paths = set(root.iterdir())
            preview = await call(session, "trash_preview", path="a.pdf")
            assert preview["preview_only"] and not preview["moved"] and preview["bytes"] > 0
            for tool in ("trash", "restore", "purge", "shell", "fetch"):
                await call(session, tool, path="a.pdf", error="UNKNOWN_TOOL")
            await call(
                session, "trash_preview", path="a.pdf", confirm=True, error="INVALID_ARGUMENT"
            )
            assert paths == set(root.iterdir())
            assert hashes(root) == before

    asyncio.run(run())


def test_real_stdio_mcp_rejections_and_recovery(root, sample):
    outside = root.parent / "outside.pdf"
    outside.write_bytes((root / sample).read_bytes())
    (root / "bad.pdf").write_bytes(b"invalid")
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=200)
    writer.encrypt("synthetic")
    writer.write(root / "encrypted.pdf")

    async def run():
        async with server(root) as session:
            for path in ("../outside.pdf", str(outside), r"C:\bad.pdf", r"\\host\file.pdf"):
                await call(session, "inspect", path=path, error="UNSAFE_PATH")
                await call(session, "trash_preview", path=path, error="UNSAFE_PATH")
            await call(session, "inspect", path=sample, workspace="..", error="INVALID_ARGUMENT")
            await call(session, "inspect", path="bad.pdf", error="MALFORMED_PDF")
            await call(session, "inspect", path="encrypted.pdf", error="ENCRYPTED_PDF")
            await call(
                session, "create", document=document("a"), output="../bad.pdf", error="UNSAFE_PATH"
            )
            await call(
                session, "create", document=document("a"), output=sample, error="ALREADY_EXISTS"
            )
            await call(session, "extract", path=sample, pages=["1"], error="INVALID_ARGUMENT")
            await call(session, "extract", path=sample, pages=[5], error="PAGE_RANGE")
            assert (await call(session, "inspect", path=sample))["page_count"] == 3

    asyncio.run(run())
    assert not (root.parent / "bad.pdf").exists()
    assert outside.read_bytes() == (root / sample).read_bytes()
