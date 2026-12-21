import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from agentpdf.core import OPERATIONS, execute
from agentpdf.errors import respond
from agentpdf.journal import journal, name
from agentpdf.workspace import Directory, Workspace


def latest(root, build="flyer"):
    with journal(Workspace(root), build) as store:
        return store.event(store.latest())


def test_editable_ids_and_layout(root, invoke):
    first = invoke("new_document", build="flyer", heading="Riverside", body="An evening")
    assert [item["size_pt"] for item in first["applied_text_styles"]] == [28, 12]
    assert first["page_ids"] == ["p1"] and first["element_ids"] == ["e1", "e2"]
    second = invoke("add_page", build="flyer", heading="Music", heading_size_pt=21)
    assert second["page_ids"] == ["p2"] and second["element_ids"] == ["e3"]
    invoke("add_page", build="flyer", before=2)
    invoke("reorder_pages", build="flyer", pages=[2, 1, 3])
    deleted = invoke("delete_page", build="flyer", page=1)
    assert deleted["page_order"] == ["p1", "p2"] and deleted["page_ids"] == ["p3"]
    result = invoke("describe_document", build="flyer", page=2)
    assert result["page_ids"] == ["p1", "p2"]
    assert result["sheet"]["elements"][0]["id"] == "e3"
    invoke("set_page_layout", build="flyer", page=2, orientation="landscape")
    invoke("add_text", build="flyer", page=2, text="Gates open", top_pt=250)
    invoke(
        "edit_text",
        build="flyer",
        page=2,
        element_id="e3",
        font="Times-Bold",
        size_pt=25,
        align="center",
        expected_revision=7,
    )
    sheet = invoke("describe_document", build="flyer", page=2)["sheet"]
    heading, body = sheet["elements"]
    assert (heading["font"], heading["size_pt"], heading["id"]) == ("Times-Bold", 25, "e3")
    assert body["id"] == "e4" and body["top_pt"] == 250
    assert latest(root).revision == 8
    saved = invoke("export_document", build="flyer", output="event.pdf")
    assert saved["revision"] == 8 and saved["history_recorded"]
    data = (root / "event.pdf").read_bytes()
    assert saved["sha256"] == hashlib.sha256(data).hexdigest()
    dims = invoke("inspect", path="event.pdf")["pages"]
    assert dims[0]["width_pt"] == pytest.approx(595.276, abs=0.01)
    assert dims[1]["width_pt"] == pytest.approx(841.89, abs=0.01)
    invoke("export_document", build="flyer", output="event.pdf", error="ALREADY_EXISTS")
    assert (root / "event.pdf").read_bytes() == data and latest(root).revision == 8
    invoke("export_document", build="flyer", output="../outside.pdf", error="UNSAFE_PATH")
    assert not (root.parent / "outside.pdf").exists()


@pytest.mark.parametrize(
    "command,options,code",
    [
        ("new_document", {}, "ALREADY_EXISTS"),
        ("add_text", {"text": "A", "page": 1, "expected_revision": 2}, "STALE_REVISION"),
        ("add_text", {"text": "Test", "page": 1, "top_pt": 820}, "LAYOUT_OVERFLOW"),
        ("add_text", {"text": "Test", "page": 1, "left_pt": 20}, "LAYOUT_OVERFLOW"),
        ("edit_text", {"page": 1, "element_id": "e2", "text": "B"}, "UNKNOWN_ELEMENT"),
        ("add_page", {"before": 3}, "PAGE_RANGE"),
        ("delete_page", {"page": 1}, "EMPTY_DOCUMENT"),
        ("set_page_layout", {"page": 1, "margin_pt": 355}, "LAYOUT_OVERFLOW"),
        ("add_text", {"text": "A", "page": 1, "size_pt": 1000}, "INVALID_ARGUMENT"),
        ("reorder_pages", {"pages": [1, 1]}, "DUPLICATE_PAGE"),
        ("export_document", {"output": "x.pdf", "expected_revision": 2}, "STALE_REVISION"),
    ],
)
def test_failed_edit_keeps_snapshot(root, invoke, command, options, code):
    invoke("new_document", build="flyer", heading="One")
    first = latest(root)
    invoke(command, build="flyer", **options, error=code)
    result = latest(root)
    assert result.status == "failed" and result.code == code and result.number == 2
    assert result.revision == first.revision == 1
    assert result.pdf_sha256 == first.pdf_sha256 and result.snapshot == first.snapshot
    assert not (root / "x.pdf").exists()


def test_extract_current_snapshot_after_edits_and_failure(root, invoke):
    invoke("new_document", build="flyer", heading="Superseded")
    invoke("edit_text", build="flyer", page=1, element_id="e1", text="Current")
    invoke("add_page", build="flyer", before=1)
    invoke("delete_page", build="flyer", page=3, error="PAGE_RANGE")
    head = latest(root)
    result = invoke("extract_document", build="flyer", pages=[2, 1])
    assert result["untrusted_content"] and result["revision"] == head.revision == 3
    assert result["pdf_sha256"] == head.pdf_sha256 and result["page_count"] == 2
    assert [(p["page"], p["text"].strip()) for p in result["pages"]] == [(2, "Current"), (1, "")]
    assert result["pages"][1]["warnings"][0]["code"] == "POSSIBLE_OCR"
    invoke("extract_document", build="flyer", pages=[2, 2], error="DUPLICATE_PAGE")
    invoke("extract_document", build="flyer", pages=[3], error="PAGE_RANGE")
    assert latest(root) == head
    invoke("export_document", build="flyer", output="proof.pdf")
    assert result["pages"] == invoke("extract", path="proof.pdf", pages=[2, 1])["pages"]


def test_no_partial_commit_on_failed_publish(root, invoke, monkeypatch):
    invoke("new_document", build="flyer", heading="One")
    move = Directory.move

    def fail(self, leaf, target, dest):
        if dest == "event-0002":
            raise OSError
        move(self, leaf, target, dest)

    monkeypatch.setattr(Directory, "move", fail)
    invoke("add_page", build="flyer", error="IO_ERROR")
    assert latest(root).revision == 1
    assert {f.name for f in (root / name("flyer")).iterdir()} == {"writer", "event-0001"}


def test_concurrent_writers_only_one_wins(root, invoke):
    invoke("new_document", build="flyer")

    def attempt(i):
        args = {"build": "flyer", "expected_revision": 1, "heading": f"Title {i}"}
        return respond(lambda: execute(Workspace(root), OPERATIONS["add_page"], args))

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(attempt, range(4)))
    assert sum(row["ok"] for row in results) == 1
    assert all(
        row["ok"] or row["error"]["code"] in {"BUILD_BUSY", "STALE_REVISION"} for row in results
    )
    assert latest(root).revision == 2


def test_draft_confinement_and_validation(root, invoke):
    for build in ("../other", "Bad", "C:\\build", "/tmp", ".agentpdf-trash", "x" * 41):
        invoke("new_document", build=build, error="INVALID_ARGUMENT")
    assert list(root.iterdir()) == []
    invoke("new_document", build="flyer")
    invoke("inspect", path=name("flyer") + "/event-0001/document.pdf", error="UNSAFE_PATH")
    private = root / name("flyer") / "event-0001"
    (private / "document.pdf").write_bytes(b"changed")
    invoke("extract_document", build="flyer", error="INVALID_BUILD")
    invoke("export_document", build="flyer", output="x.pdf", error="INVALID_BUILD")
    assert not (root / "x.pdf").exists()


def test_deterministic_cli_exports(root, cli):
    for build in ("draft1", "draft2"):
        request = {"build": build, "paper": "Letter", "heading": "Test", "title": "Title"}
        cli("new_document", "-", stdin=json.dumps(request).encode())
        export = {"build": build, "output": f"{build}.pdf"}
        cli("export_document", "-", stdin=json.dumps(export).encode())
    assert (root / "draft1.pdf").read_bytes() == (root / "draft2.pdf").read_bytes()
