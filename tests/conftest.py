"""Only synthetic documents in private test workspaces."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from agentpdf.core import OPERATIONS, execute
from agentpdf.errors import respond
from agentpdf.workspace import Workspace


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "workspace with spaces"
    path.mkdir()
    return path


def document(*texts: str) -> dict:
    return {
        "title": "Survey",
        "author": "Test team",
        "pages": [{"blocks": [{"kind": "text", "text": line}]} for line in texts],
    }


@pytest.fixture
def invoke(root):
    def call(name: str, *, error=None, **kwargs):
        result = respond(lambda: execute(Workspace(root), OPERATIONS[name], kwargs))
        if error:
            assert not result["ok"] and result["error"]["code"] == error, result
            return result["error"]
        assert result["ok"], result
        return result["result"]

    return call


@pytest.fixture
def sample(invoke):
    invoke("create", document=document("First", "Second", "Third"), output="sample.pdf")
    return "sample.pdf"


@pytest.fixture
def picture(root):
    Image.new("RGB", (240, 90), color=(52, 90, 140)).save(root / "badge.png")
    return "badge.png"


@pytest.fixture
def cli(root):
    def run(*args: str, stdin: bytes = b"", error: str | None = None):
        proc = subprocess.run(
            [sys.executable, "-m", "agentpdf", "--workspace", str(root), *args],
            input=stdin,
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == (2 if error else 0), (proc.stdout, proc.stderr)
        assert not proc.stderr, proc.stderr
        assert len(proc.stdout.splitlines()) == 1
        response = json.loads(proc.stdout)
        if error:
            assert response["ok"] is False and response["error"]["code"] == error, response
            return response["error"]
        assert response["ok"] is True, response
        return response["result"]

    return run


@pytest.fixture
def editable_pdf(root, picture):
    from reportlab.pdfgen.canvas import Canvas

    path = root / "field.pdf"
    c = Canvas(str(path), pagesize=(400, 500), invariant=1)
    c.setTitle("Field guide")
    c.setFillColorRGB(0.2, 0.3, 0.4)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(25, 445, "Birds (83%) — •")
    c.rect(20, 350, 60, 40, stroke=0, fill=1)
    c.drawImage(str(root / picture), 30, 100, 120, 45)
    c.setStrokeColorRGB(0, 0, 1)
    c.setLineWidth(2)
    c.rect(30, 250, 90, 30, stroke=1, fill=0)
    c.circle(285, 320, 26, stroke=1, fill=1)
    c.drawString(30, 220, "Keep me")
    # Same XObject as the first occurrence, with a different placement.
    c.drawImage(str(root / picture), 260, 100, 120, 45)
    c.showPage()
    c.drawString(32, 400, "Another page")
    c.showPage()
    c.save()
    return path.name


@pytest.fixture
def protected_pdf(root):
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

    def make(mode):
        writer = PdfWriter()
        writer.add_blank_page(width=400, height=500)
        if mode == "encrypted":
            writer.encrypt("")
        elif mode == "action":
            writer.root_object[NameObject("/OpenAction")] = ArrayObject(
                [writer.pages[0].indirect_reference, NameObject("/Fit")]
            )
        else:
            signature = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Sig"),
                    NameObject("/ByteRange"): ArrayObject([NumberObject(i) for i in (0, 1, 2, 3)]),
                }
            )
            field = DictionaryObject({NameObject("/FT"): NameObject("/Sig")})
            if mode == "signature":
                field[NameObject("/V")] = writer._add_object(signature)
            writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
                {NameObject("/Fields"): ArrayObject([writer._add_object(field)])}
            )
        filename = f"{mode}.pdf"
        writer.write(root / filename)
        return filename

    return make
