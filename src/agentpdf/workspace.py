"""Workspace-only I/O. All user paths, including image and output names, enter here."""

import ctypes
import errno
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING
from uuid import uuid4

from .errors import Problem
from .limits import MAX_FILE, MAX_INPUT, MAX_PARTS_BYTES

if TYPE_CHECKING:
    from .journal import Event

TRASH = ".agentpdf-trash"
_RESERVED = re.compile(r"(?i)(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])")
_INVALID = re.compile(r'[\x00-\x1f<>:"|?*]')
_BINARY = getattr(os, "O_BINARY", 0)
_READ = os.O_RDONLY | _BINARY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def unsafe() -> Problem:
    return Problem("UNSAFE_PATH", "Use a relative workspace path without links or reserved names.")


def parts(path: str) -> tuple[str, ...]:
    """Use the same lexical policy on both systems, including Windows drive-relative paths."""
    if not path or len(path) > 1024 or PureWindowsPath(path).anchor:
        raise unsafe()
    components = tuple(path.replace("\\", "/").split("/"))
    for name in components:
        if (
            not name
            or name.endswith((" ", "."))
            or _INVALID.search(name)
            or _RESERVED.fullmatch(name.split(".")[0].rstrip(" "))
            or name.casefold().startswith(".agentpdf-")
            or re.search(r"~[0-9]", name)
            or len(name.encode("utf-8")) > 240
        ):
            raise unsafe()
    return components


def check_link(info: os.stat_result) -> None:
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise unsafe()


def check_file(info: os.stat_result, limit: int) -> None:
    check_link(info)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise unsafe()
    if info.st_size > limit:
        raise Problem("FILE_LIMIT", f"File exceeds the {limit}-byte limit.")


@dataclass(frozen=True)
class Directory:
    """Pin POSIX directories by descriptor. Windows uses checked absolute paths."""

    base: Path
    fd: int | None

    def name(self, leaf: str) -> str:
        return leaf if self.fd is not None else str(self.base / leaf)

    def stat(self, leaf: str) -> os.stat_result:
        info = os.stat(self.name(leaf), dir_fd=self.fd, follow_symlinks=False)
        check_link(info)
        if os.name == "nt" and os.path.isjunction(self.name(leaf)):
            raise unsafe()
        return info

    @contextmanager
    def child(self, leaf: str) -> Iterator["Directory"]:
        before = self.stat(leaf)
        if not stat.S_ISDIR(before.st_mode):
            raise unsafe()
        base = self.base / leaf
        if os.name == "nt":
            yield Directory(base, None)
            return
        fd = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            if not os.path.samestat(before, os.fstat(fd)):
                raise unsafe()
            yield Directory(base, fd)
        finally:
            os.close(fd)

    def mkdir(self, leaf: str) -> None:
        os.mkdir(self.name(leaf), 0o700, dir_fd=self.fd)

    def require_free(self, leaf: str) -> None:
        try:
            self.stat(leaf)
        except FileNotFoundError:
            return
        raise FileExistsError

    def read(self, leaf: str, limit: int = MAX_FILE) -> bytes:
        before = self.stat(leaf)
        check_file(before, limit)
        fd = os.open(self.name(leaf), _READ, dir_fd=self.fd)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(fd)
            check_file(opened, limit)
            if not os.path.samestat(before, opened):
                raise unsafe()
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise Problem("FILE_LIMIT", "File grew beyond its size limit.")
            return data

    def move(self, leaf: str, target: "Directory", dest: str) -> None:
        """Atomic no-replace rename of either a file or a complete split directory."""
        target.require_free(dest)
        if os.name == "nt":
            # On Windows os.rename always fails when the destination exists.
            os.rename(self.name(leaf), target.name(dest))
            return
        # Linux RENAME_NOREPLACE and macOS RENAME_EXCL share the five-argument ABI.
        system_call = {"linux": ("renameat2", 1), "darwin": ("renameatx_np", 4)}.get(sys.platform)
        if system_call:
            symbol, no_replace = system_call
            rename = getattr(ctypes.CDLL(None, use_errno=True), symbol, None)
            if rename is not None:
                rename.argtypes = [
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_uint,
                ]
                rename.restype = ctypes.c_int
                if (
                    rename(self.fd, os.fsencode(leaf), target.fd, os.fsencode(dest), no_replace)
                    == 0
                ):
                    return
                error = ctypes.get_errno()
                if error not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
                    raise OSError(error, os.strerror(error))
        raise Problem("UNSUPPORTED_FS", "Filesystem lacks atomic no-replace rename.")

    def publish(self, leaf: str, data: bytes) -> None:
        if len(data) > MAX_FILE:
            raise Problem("FILE_LIMIT", "Output exceeds 16 MiB.")
        self.require_free(leaf)
        stage = f".agentpdf-{uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY
        fd = os.open(self.name(stage), flags, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
            self.move(stage, self, leaf)
        except BaseException:
            os.unlink(self.name(stage), dir_fd=self.fd)
            raise


class Workspace:
    """Per-request workspace. The root is host configuration, never a tool argument."""

    def __init__(self, root: Path):
        if ".." in root.parts or (os.name == "nt" and root.drive.startswith("\\\\")):
            raise unsafe()
        self.root = root.absolute()
        for directory in (*reversed(self.root.parents), self.root):
            info = directory.lstat()
            check_link(info)
            if not stat.S_ISDIR(info.st_mode) or directory.is_junction():
                raise unsafe()
        self.identity = info
        self.input_bytes = 0
        # A request owns its exact published event even if another writer commits immediately.
        self.published_event: Event | None = None

    @contextmanager
    def directory(self, names: tuple[str, ...] = ()) -> Iterator[Directory]:
        with ExitStack() as stack:
            if os.name == "nt":
                info = self.root.lstat()
                check_link(info)
                directory = Directory(self.root, None)
            else:
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                fd = os.open(self.root, flags)
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                directory = Directory(self.root, fd)
            if not os.path.samestat(self.identity, info):
                raise unsafe()
            for name in names:
                directory = stack.enter_context(directory.child(name))
            yield directory

    @contextmanager
    def parent(self, path: str) -> Iterator[tuple[Directory, str]]:
        *parents, leaf = parts(path)
        with self.directory(tuple(parents)) as parent:
            yield parent, leaf

    def read(self, path: str, *, limit: int = MAX_FILE) -> bytes:
        with self.parent(path) as (directory, leaf):
            data = directory.read(leaf, limit)
        self.count_input(len(data))
        return data

    def count_input(self, length: int) -> None:
        self.input_bytes += length
        if self.input_bytes > MAX_INPUT:
            raise Problem("INPUT_LIMIT", "Request inputs exceed 32 MiB.")

    def write_pdf(self, path: str, data: bytes) -> None:
        with self.parent(path) as (directory, leaf):
            if not leaf.lower().endswith(".pdf"):
                raise Problem("INVALID_ARGUMENT", "Output file must have a .pdf extension.")
            directory.publish(leaf, data)

    def write_parts(self, path: str, documents: Iterator[bytes]) -> list[str]:
        """Publish the whole directory once, so a failing split never exposes half a set."""
        with self.parent(path) as (directory, leaf):
            directory.require_free(leaf)
            stage = f".agentpdf-{uuid4().hex}.tmp"
            directory.mkdir(stage)
            created = []
            total = 0
            try:
                with directory.child(stage) as dest:
                    for index, data in enumerate(documents, start=1):
                        total += len(data)
                        if total > MAX_PARTS_BYTES:
                            raise Problem("FILE_LIMIT", "Split output exceeds 64 MiB total.")
                        name = f"part-{index:03d}.pdf"
                        dest.publish(name, data)
                        created.append(name)
                directory.move(stage, directory, leaf)
            except BaseException:
                with directory.child(stage) as dest:
                    for name in created:
                        os.unlink(dest.name(name), dir_fd=dest.fd)
                os.rmdir(directory.name(stage), dir_fd=directory.fd)
                raise
        return ["/".join((*parts(path), name)) for name in created]

    def preview(self, path: str) -> dict:
        with self.parent(path) as (directory, leaf):
            info = directory.stat(leaf)
            check_file(info, MAX_FILE)
        return {"path": path, "bytes": info.st_size, "preview_only": True, "moved": False}
