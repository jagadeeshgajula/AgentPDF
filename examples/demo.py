"""Scripted interface demo for a new synthetic workspace. Real agent runs live in acceptance/."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters


def document(label):
    return {"pages": [{"blocks": [{"kind": "text", "text": label}]}]}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cli(directory, *args, spec=None, expect=None):
    process = subprocess.run(
        [sys.executable, "-I", "-m", "agentpdf", "--workspace", str(directory), *args],
        input=json.dumps(spec).encode() if spec else None,
        capture_output=True,
        timeout=30,
        check=False,
    )
    result = json.loads(process.stdout)
    assert process.returncode == (2 if expect else 0) and not process.stderr
    assert result.get("error", {}).get("code") == expect, result
    print("CLI", args[0], expect or "OK")
    return result.get("result")


async def run(directory):
    directory.mkdir(parents=True, exist_ok=False)
    for name, word in (("a.pdf", "Alpha"), ("b.pdf", "Bravo")):
        cli(directory, "create", "-", "-o", name, spec=document(word))
    originals = {name: digest(directory / name) for name in ("a.pdf", "b.pdf")}
    cli(directory, "merge", "a.pdf", "b.pdf", "-o", "merged.pdf")
    cli(directory, "reorder", "merged.pdf", "--pages", "2,1", "-o", "reverse.pdf")
    cli(directory, "stamp", "reverse.pdf", "--text", "DRAFT", "-o", "draft.pdf")
    pages = cli(directory, "extract", "draft.pdf")["pages"]
    check_text(pages)
    cli(directory, "inspect", "../outside.pdf", expect="UNSAFE_PATH")

    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "agentpdf.server", "--workspace", str(directory)],
    )
    async with Client(params, read_timeout_seconds=30) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert "trash_preview" in names and not names.intersection({"trash", "restore", "purge"})

        async def call(name, *, expect=None, **arguments):
            response = await client.call_tool(name, arguments)
            data = response.structured_content
            assert data == json.loads(response.content[0].text)
            assert data.get("error", {}).get("code") == expect, data
            assert response.is_error == bool(expect)
            print("MCP", name, expect or "OK")
            return data.get("result")

        for name, word in (("mcp-a.pdf", "Alpha"), ("mcp-b.pdf", "Bravo")):
            await call("create", output=name, document=document(word))
            originals[name] = digest(directory / name)
        await call("merge", inputs=["mcp-a.pdf", "mcp-b.pdf"], output="mcp-merged.pdf")
        await call("reorder", path="mcp-merged.pdf", pages=[2, 1], output="mcp-reverse.pdf")
        await call("stamp", path="mcp-reverse.pdf", text="DRAFT", output="mcp-draft.pdf")
        check_text((await call("extract", path="mcp-draft.pdf"))["pages"])
        assert not (await call("trash_preview", path="mcp-draft.pdf"))["moved"]
        await call("inspect", path="../outside.pdf", expect="UNSAFE_PATH")
        first = await call("new_document", build="library", heading="Library")
        await call(
            "edit_text",
            build="library",
            page=1,
            element_id=first["element_ids"][0],
            font_family="Times",
            size_pt=32,
            italic=True,
            align="center",
        )
        telugu = "తెలుగు పుస్తకం"
        body = await call(
            "add_text",
            build="library",
            page=1,
            text=telugu,
            size_pt=22,
            align="center",
            underline=True,
            color="#116B62",
        )
        assert body["applied_text_styles"][0]["fallback_fonts"] == ["NotoSansTelugu-Regular"]
        saved = await call("export_document", build="library", output="library.pdf")
        assert saved["sha256"] == digest(directory / "library.pdf")
        assert telugu in cli(directory, "extract", "library.pdf")["pages"][0]["text"]
    assert all(original == digest(directory / name) for name, original in originals.items())
    print("PASS. Four original hashes match. Both stamped documents read Bravo, Alpha.")
    print("PASS. The bilingual draft exported through stdio and its Telugu text extracted via CLI.")


def check_text(pages):
    assert [page["page"] for page in pages] == [1, 2]
    for page, label in zip(pages, ("Bravo", "Alpha"), strict=True):
        assert label in page["text"] and "DRAFT" in page["text"]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with normal Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="A new directory for the synthetic demo.")
    asyncio.run(run(parser.parse_args().workspace.absolute()))
