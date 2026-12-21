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
