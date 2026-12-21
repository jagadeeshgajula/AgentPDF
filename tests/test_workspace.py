import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import document

from agentpdf.errors import Problem, respond
from agentpdf.trash import restore, trash
from agentpdf.workspace import TRASH, Directory, Workspace, check_link, parts


@pytest.mark.parametrize(
    "name",
    [
        "/etc/outside.pdf",
        "../outside.pdf",
        "sub/../file.pdf",
        r"sub\..\file.pdf",
        ".",
        r"C:\folder\out.pdf",
        "C:out.pdf",
        r"\root.pdf",
        r"\\server\share\out.pdf",
        r"\\?\C:\out.pdf",
        "a//b.pdf",
        "folder./file.pdf",
        "file.pdf:ads",
        "NUL.pdf",
        "COM1.pdf",
        "lpt².PDF",
        "con .jpg",
        "PRN",
        "folder /out.pdf",
        ".agentpdf-trash/receipt.json",
        ".AGENTPDF-TRASH/file",
        "AGENTP~1/file.pdf",
        "file\x00.pdf",
        "https://example.invalid/test.pdf",
        "file:///test.pdf",
    ],
)
def test_cross_platform_rejections(name):
    with pytest.raises(Problem) as error:
        parts(name)
    assert error.value.code == "UNSAFE_PATH"


def test_simulated_reparse_flag():
    with pytest.raises(Problem, match="without links"):
        check_link(SimpleNamespace(st_mode=0o040755, st_file_attributes=0x400))


def test_outside_escape_on_input_output_split_image_and_trash(invoke, root, sample):
    outside = root.parent / "outside.pdf"
    outside.write_bytes((root / sample).read_bytes())
    expected = outside.read_bytes()
    for path in (str(outside), "../outside.pdf", r"..\outside.pdf", str(root / sample)):
        invoke("inspect", path=path, error="UNSAFE_PATH")
        invoke("create", document=document("abc"), output=path, error="UNSAFE_PATH")
        invoke("split", path=sample, output_dir=path, error="UNSAFE_PATH")
        image = {"pages": [{"blocks": [{"kind": "image", "path": path}]}]}
        invoke("create", document=image, output="new.pdf", error="UNSAFE_PATH")
        with pytest.raises(Problem):
            trash(Workspace(root), path)
    assert outside.read_bytes() == expected
    assert not (root / "new.pdf").exists()


def test_relative_paths_with_spaces_and_non_ascii(invoke, root):
    (root / "sub folder").mkdir()
    invoke("create", document=document("Ok"), output="sub folder/été.pdf")
    assert invoke("inspect", path=r"sub folder\été.pdf")["page_count"] == 1


def test_symlink_inputs_outputs_parents_and_trash(root, sample, invoke):
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "old.pdf").write_bytes((root / sample).read_bytes())
    try:
        (root / "folder").symlink_to(outside, target_is_directory=True)
        (root / "file.pdf").symlink_to(outside / "old.pdf")
        (root / "broken.pdf").symlink_to(outside / "none.pdf")
        (root / TRASH).symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            pytest.skip("Windows file symlink privileges unavailable")
        raise
    with pytest.raises(Problem):
        Workspace(root / "folder")
    for path in ("file.pdf", "broken.pdf", "folder/old.pdf"):
        invoke("inspect", path=path, error="UNSAFE_PATH")
        invoke("create", document=document("bad"), output=path, error="UNSAFE_PATH")
    invoke("create", document=document("bad"), output="folder/new.pdf", error="UNSAFE_PATH")
    with pytest.raises(Problem):
        trash(Workspace(root), sample)
    assert sorted(p.name for p in outside.iterdir()) == ["old.pdf"]
    assert (root / sample).exists()


@pytest.mark.skipif(os.name != "nt", reason="Requires a real Windows NTFS junction")
def test_windows_junction_on_real_filesystem(root, sample, invoke):
    outside = root.parent / "real"
    outside.mkdir()
    (outside / sample).write_bytes((root / sample).read_bytes())
    junction = root / "junction"
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)], check=True)
    assert junction.is_junction()
    invoke("inspect", path=f"junction/{sample}", error="UNSAFE_PATH")
    invoke("create", document=document("bad"), output="junction/new.pdf", error="UNSAFE_PATH")
    with pytest.raises(Problem):
        Workspace(junction)
    assert not (outside / "new.pdf").exists()


def test_hard_link_rejected(root, sample, invoke):
    link = root / "linked.pdf"
    os.link(root / sample, link)
    invoke("inspect", path="linked.pdf", error="UNSAFE_PATH")
    with pytest.raises(Problem):
        trash(Workspace(root), "linked.pdf")


def test_existing_output_never_replaced(root, invoke, sample):
    before = (root / sample).read_bytes()
    invoke("rotate", path=sample, degrees=90, output=sample, error="ALREADY_EXISTS")
    invoke("create", document=document("new"), output=sample, error="ALREADY_EXISTS")
    invoke("create", document=document("new"), output="script.cmd", error="INVALID_ARGUMENT")
    assert (root / sample).read_bytes() == before


def test_concurrent_publish_has_exactly_one_complete_winner(root):
    def attempt(n):
        data = bytes([n]) * 100_000

        def publish():
            Workspace(root).write_pdf("winner.pdf", data)
            return {"winner": n}

        return respond(publish)

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(12)))
    winners = [item["result"]["winner"] for item in outcomes if item["ok"]]
    assert len(winners) == 1
    assert (root / "winner.pdf").read_bytes() == bytes([winners[0]]) * 100_000
    assert {o["error"]["code"] for o in outcomes if not o["ok"]} == {"ALREADY_EXISTS"}
    assert list(root.iterdir()) == [root / "winner.pdf"]


def test_rename_race_cannot_replace_late_arrival(root, monkeypatch):
    # Inject a competing writer *after* the final existence check.
    original_check = Directory.require_free
    checked = 0

    def compete(directory, leaf):
        nonlocal checked
        original_check(directory, leaf)
        checked += 1
        if checked == 2:
            (root / leaf).write_bytes(b"winner")

    monkeypatch.setattr(Directory, "require_free", compete)
    with pytest.raises(FileExistsError):
        Workspace(root).write_pdf("same.pdf", b"loser")
    assert (root / "same.pdf").read_bytes() == b"winner"
    assert len(list(root.iterdir())) == 1


def test_failed_split_exposes_no_partial_files(root):
    def fails():
        yield b"first"
        raise OSError("simulated failure")

    with pytest.raises(OSError):
        Workspace(root).write_parts("parts", fails())
    assert not list(root.iterdir())


def test_failed_sync_exposes_no_partial_file(root, monkeypatch):
    def fail(fd):
        raise OSError("simulated failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        Workspace(root).write_pdf("incomplete.pdf", b"data")
    assert not list(root.iterdir())


def test_restore_checks_collision_receipt_path_and_checksum(root, sample):
    workspace = Workspace(root)
    original = (root / sample).read_bytes()
    receipt = trash(workspace, sample)
    assert not (root / sample).exists()
    key = receipt["id"]
    record = root / TRASH / f"{key}.json"
    payload = root / TRASH / f"{key}.bin"
    assert payload.read_bytes() == original
    (root / sample).write_bytes(b"newer file")
    with pytest.raises(FileExistsError):
        restore(workspace, key)
    assert (root / sample).read_bytes() == b"newer file"
    (root / sample).rename(root / "newer.pdf")
    data = json.loads(record.read_text())
    record.write_text(json.dumps({**data, "path": "../bad.pdf"}))
    with pytest.raises(Problem) as error:
        restore(workspace, key)
    assert error.value.code == "UNSAFE_PATH"
    assert not (root.parent / "bad.pdf").exists()
    record.write_text(json.dumps(data))
    payload.write_bytes(b"changed")
    with pytest.raises(Problem) as error:
        restore(workspace, key)
    assert error.value.code == "TRASH_CHANGED"
    payload.write_bytes(original)
    assert restore(workspace, key)["restored"]
    assert (root / sample).read_bytes() == original
    with pytest.raises(FileNotFoundError):
        restore(workspace, key)


def test_no_access_to_private_trash_or_traversal_ids(root, invoke, sample):
    workspace = Workspace(root)
    key = trash(workspace, sample)["id"]
    invoke("inspect", path=f"{TRASH}/{key}.bin", error="UNSAFE_PATH")
    with pytest.raises(Problem, match="receipt ID"):
        restore(workspace, "../" + key)


def test_request_budget_and_input_budget(monkeypatch, root, invoke):
    monkeypatch.setattr("agentpdf.workspace.MAX_INPUT", 10)
    (root / "a").write_bytes(b"123456")
    workspace = Workspace(root)
    assert workspace.read("a") == b"123456"
    with pytest.raises(Problem, match="32 MiB"):
        workspace.read("a")
    invoke("create", document=document("A" * 265_000), output="a.pdf", error="REQUEST_LIMIT")


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
def test_open_parent_is_pinned_even_if_renamed(root: Path):
    local = root / "folder"
    local.mkdir()
    (local / "paper.pdf").write_bytes(b"original")
    other = root.parent / "other"
    other.mkdir()
    (other / "paper.pdf").write_bytes(b"outside")
    with Workspace(root).parent("folder/paper.pdf") as (parent, name):
        local.rename(root / "earlier")
        local.symlink_to(other)
        assert parent.read(name) == b"original"
