"""Append-only, build-local snapshots and a small event log for preview readers."""

import hashlib
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from pydantic import Field, TypeAdapter, ValidationError

from .errors import Problem
from .inventory import WorkingCopy
from .limits import MAX_FILE, MAX_PAGES, MIB
from .models import Asset, Model
from .scene import Build, PageId, PageNumber, Scene
from .workspace import Directory, Workspace, check_file, unsafe

MAX_EVENTS = 512
MAX_SCENE = MIB
MAX_BUILD = 128 * MIB
BUILD_NAME = TypeAdapter(Build)
DOCUMENT = TypeAdapter(Scene | WorkingCopy)


class Event(Model):
    number: int = Field(default=0, ge=0, le=MAX_EVENTS)
    revision: int = Field(default=0, ge=0, le=MAX_EVENTS)
    snapshot: int = Field(default=0, ge=0, le=MAX_EVENTS)
    previous: int = Field(default=0, ge=0, le=MAX_EVENTS)
    total_bytes: int = Field(default=0, ge=0, le=MAX_BUILD)
    operation: str = Field(default="start", pattern=r"^[a-z_]{1,40}$")
    status: Literal["empty", "saved", "failed", "exported"] = "empty"
    pages: list[PageNumber] = Field(default_factory=list, max_length=MAX_PAGES)
    page_ids: list[PageId] = Field(default_factory=list, max_length=MAX_PAGES)
    code: str | None = Field(default=None, pattern=r"^[A-Z0-9_]{1,64}$")
    at_ms: int = Field(default=0, ge=0)
    pdf_sha256: str = Field(default="", max_length=64)
    scene_sha256: str = Field(default="", max_length=64)


def invalid() -> Problem:
    return Problem("INVALID_BUILD", "The saved revision is incomplete or inconsistent.")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def name(build: str) -> str:
    return ".agentpdf-build-" + BUILD_NAME.validate_python(build, strict=True)


def entry(number: int) -> str:
    if not 1 <= number <= MAX_EVENTS:
        raise invalid()
    return f"event-{number:04d}"


@contextmanager
def writer_lock(directory: Directory) -> Iterator[None]:
    # Process-scoped kernel locks release on exit, including a crashed CLI writer.
    with suppress(FileExistsError):
        directory.publish("writer", b"-")
    before = directory.stat("writer")
    check_file(before, 1)
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(directory.name("writer"), flags, dir_fd=directory.fd)
    try:
        opened = os.fstat(fd)
        check_file(opened, 1)
        if not os.path.samestat(before, opened):
            raise unsafe()
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Problem("BUILD_BUSY", "Another writer is committing. Retry this edit.") from exc
        yield
    finally:
        os.close(fd)


@contextmanager
def journal(workspace: Workspace, build: str, *, write: bool = False) -> Iterator["Journal"]:
    folder = name(build)
    with workspace.directory() as root:
        if write:
            with suppress(FileExistsError):
                root.mkdir(folder)
        with root.child(folder) as directory:
            store = Journal(directory, build, workspace)
            if write:
                with writer_lock(directory):
                    yield store
            else:
                yield store


@dataclass
class Assets:
    """One pending import per edit. Older assets live inside their original commits."""

    workspace: Workspace
    directory: Directory
    snapshot: int
    pending: bytes | None = None

    def add(self, path: str, *, limit: int = MAX_FILE) -> Asset:
        return self.add_bytes(self.workspace.read(path, limit=limit))

    def add_bytes(self, data: bytes) -> Asset:
        """Stage one validated, already budgeted input inside the atomic revision."""
        if self.pending is not None:
            raise Problem("INPUT_LIMIT", "Only one asset can be imported per edit.")
        if len(data) > MAX_FILE:
            raise Problem("FILE_LIMIT", "Asset exceeds 16 MiB.")
        self.pending = data
        return Asset(snapshot=self.snapshot, sha256=digest(data))

    def read(self, asset: Asset) -> bytes:
        if asset.snapshot == self.snapshot and self.pending is not None:
            data = self.pending
        elif asset.snapshot < self.snapshot:
            with self.directory.child(entry(asset.snapshot)) as source:
                data = source.read("asset.bin")
            self.workspace.count_input(len(data))
        else:
            raise invalid()
        if digest(data) != asset.sha256:
            raise invalid()
        return data


class Journal:
    def __init__(self, directory: Directory, build: str, workspace: Workspace):
        self.directory = directory
        self.build = build
        self.workspace = workspace

    def latest(self) -> int:
        # Published entries are consecutive. Ignore incomplete staging directories.
        low, high = 0, MAX_EVENTS
        while low < high:
            middle = (low + high + 1) // 2
            try:
                self.directory.stat(entry(middle))
                low = middle
            except FileNotFoundError:
                high = middle - 1
        return low

    def event(self, number: int) -> Event:
        if number == 0:
            return Event()
        with self.directory.child(entry(number)) as source:
            try:
                result = Event.model_validate_json(source.read("event.json", 16384))
            except ValidationError as exc:
                raise invalid() from exc
        if result.number != number or not 0 <= result.previous <= result.snapshot <= number:
            raise invalid()
        return result

    def scene(self, event: Event) -> Scene | WorkingCopy:
        if not event.snapshot:
            raise Problem("NO_DOCUMENT", "Start this build with new_document first.")
        with self.directory.child(entry(event.snapshot)) as source:
            data = source.read("scene.json", MAX_SCENE)
        if digest(data) != event.scene_sha256:
            raise invalid()
        try:
            result = DOCUMENT.validate_json(data)
        except ValidationError as exc:
            raise invalid() from exc
        if result.build != self.build or result.revision != event.revision:
            raise invalid()
        return result

    def pdf(self, event: Event) -> bytes:
        with self.directory.child(entry(event.snapshot)) as source:
            data = source.read("document.pdf", MAX_FILE)
        if digest(data) != event.pdf_sha256:
            raise invalid()
        return data

    def append(
        self,
        head: Event,
        operation: str,
        pages: list[int],
        page_ids: list[str],
        *,
        scene: Scene | WorkingCopy | None = None,
        pdf: bytes | None = None,
        asset: bytes | None = None,
        error: str | None = None,
    ) -> Event:
        if head.number >= MAX_EVENTS:
            raise Problem("BUILD_LIMIT", "This build reached its 512-event limit.")
        number = head.number + 1
        event = head.model_copy(
            update=dict(
                number=number,
                operation=operation,
                pages=pages,
                page_ids=page_ids,
                status="failed" if error else "exported",
                code=error,
            )
        )
        files = {}
        if scene is not None and pdf is not None:
            data = scene.model_dump_json().encode()
            if len(data) > MAX_SCENE or len(pdf) > MAX_FILE:
                raise Problem("FILE_LIMIT", "Scene or rendered document is too large.")
            files = {"scene.json": data, "document.pdf": pdf}
            if asset is not None:
                files["asset.bin"] = asset
            added = sum(map(len, files.values()))
            if head.total_bytes + added > MAX_BUILD:
                raise Problem("BUILD_LIMIT", "The revision history would exceed 128 MiB.")
            event.status = "saved"
            event.previous = head.snapshot
            event.snapshot = number
            event.revision = scene.revision
            event.total_bytes += added
            event.scene_sha256 = digest(data)
            event.pdf_sha256 = digest(pdf)
        self.publish(event, files)
        self.workspace.published_event = event
        return event

    def publish(self, event: Event, files: dict[str, bytes]) -> None:
        stage = f".agentpdf-{uuid4().hex}.tmp"
        self.directory.mkdir(stage)
        try:
            with self.directory.child(stage) as dest:
                for leaf, data in files.items():
                    dest.publish(leaf, data)
                event.at_ms = time.time_ns() // 1_000_000
                dest.publish("event.json", event.model_dump_json().encode())
            self.directory.move(stage, self.directory, entry(event.number))
        except BaseException:
            with self.directory.child(stage) as dest:
                for leaf in (*files, "event.json"):
                    with suppress(FileNotFoundError):
                        os.unlink(dest.name(leaf), dir_fd=dest.fd)
            os.rmdir(self.directory.name(stage), dir_fd=self.directory.fd)
            raise
