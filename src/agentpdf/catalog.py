"""Read-only, bounded discovery. Paths never become font identifiers or public results."""

import hashlib
import os
import stat
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Literal

from pydantic import Field

from .errors import Problem
from .fontpdf import MAX_FONT_BYTES, Face, hb, read_face
from .limits import MAX_INPUT, MIB
from .models import FontId, Model, Request
from .workspace import Directory, Workspace, parts

Source = Literal["workspace", "system"]
MAX_ENTRIES = 4096
MAX_DEPTH = 6


def system_roots() -> list[Path]:
    """Conventional machine and per-user installation directories. Never take a client path."""
    home = Path.home()
    if sys.platform == "win32":
        return [
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts",
            Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
            / "Microsoft/Windows/Fonts",
        ]
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    if sys.platform.startswith("linux"):
        data = Path(os.environ.get("XDG_DATA_HOME", home / ".local/share"))
        return [
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            data / "fonts",
            home / ".fonts",
        ]
    return []


@dataclass
class Scan:
    remaining: int
    entries: int = MAX_ENTRIES
    skipped: Counter = field(default_factory=Counter)
    truncated: bool = False

    def files(self, directory: Directory, depth: int = 0) -> Iterator[bytes]:
        # Pin parent directories; do not follow links, junctions, device files or hard links.
        with os.scandir(directory.fd if directory.fd is not None else directory.base) as entries:
            names = sorted(e.name for e in islice(entries, self.entries + 1))
        for name in names:
            if not self.entries:
                self.truncated = True
                return
            self.entries -= 1
            try:
                if parts(name) != (name,):
                    continue
                info = directory.stat(name)
                if stat.S_ISDIR(info.st_mode):
                    if depth == MAX_DEPTH:
                        self.truncated = True
                        continue
                    with directory.child(name) as child:
                        yield from self.files(child, depth + 1)
                elif name.lower().endswith((".ttf", ".otf", ".ttc", ".otc")):
                    if info.st_size > MAX_FONT_BYTES:
                        self.skipped["FILE_LIMIT"] += 1
                    elif info.st_size > self.remaining:
                        self.truncated = True
                    else:
                        data = directory.read(name, min(MAX_FONT_BYTES, self.remaining))
                        self.remaining -= len(data)
                        yield data
            except Problem as exc:
                self.skipped[exc.code] += 1
            except (OSError, UnicodeError):
                self.skipped["UNREADABLE"] += 1

    def candidates(self, workspace: Workspace, source: Source) -> Iterator[tuple[str, bytes]]:
        roots = [workspace.root / "fonts"] if source == "workspace" else system_roots()
        if not roots:
            self.skipped["UNSUPPORTED_PLATFORM"] += 1
        seen = set()
        for root in roots:
            try:
                if source == "workspace":
                    context = workspace.directory(("fonts",))
                else:
                    if not root.is_absolute() or root.drive.startswith("\\\\"):
                        continue
                    context = Workspace(root).directory()
                with context as directory:
                    for data in self.files(directory):
                        key = f"{source}-{hashlib.sha256(data).hexdigest()}"
                        if key not in seen:
                            seen.add(key)
                            yield key, data
            except FileNotFoundError:
                continue
            except Problem as exc:
                self.skipped[exc.code] += 1
            except OSError:
                self.skipped["UNREADABLE"] += 1


def scan_for(source: Source) -> Scan:
    return Scan(MAX_INPUT if source == "workspace" else 256 * MIB)


def resolve_font(workspace: Workspace, font_id: str) -> bytes:
    """Re-read and hash the actual bytes; a stale catalog never selects a namesake."""
    source = "workspace" if font_id.startswith("workspace-") else "system"
    scan = scan_for(source)
    for key, data in scan.candidates(workspace, source):
        if key == font_id:
            workspace.count_input(len(data))
            return data
    raise Problem(
        "FONT_NOT_FOUND", "Font unavailable or changed. Refresh list_fonts.", field="font_id"
    )


class FontEntry(Model):
    font_id: FontId
    family: str
    style: str
    postscript_name: str
    source: Source
    bold: bool
    italic: bool
    embedding: Literal["installable", "editable", "restricted"]
    name_collision: bool = False
    missing_codepoints: list[str] | None = None


class Catalog(Model):
    fonts: list[FontEntry]
    total: int
    next_offset: int | None
    truncated: bool
    skipped: dict[str, int]
    untrusted_content: Literal[True] = True


def describe_face(key: str, face: Face, source: Source, text: str | None) -> FontEntry:
    missing = None
    if text is not None:
        font = hb.Font(face.source)
        missing = [
            f"U+{code:04X}"
            for code in sorted(set(map(ord, text)))
            if code not in (10, 0x200C, 0x200D) and not font.get_nominal_glyph(code)
        ]
    return FontEntry(
        font_id=key,
        family=face.family,
        style=face.style,
        postscript_name=face.name,
        source=source,
        bold=face.bold,
        italic=face.italic,
        embedding={0: "installable", 8: "editable"}.get(face.permissions, "restricted"),
        missing_codepoints=missing,
    )


class ListFonts(Request):
    """List static TrueType faces in workspace/fonts and read-only OS directories. Choose an exact font_id plus confirmed font_license for add_text/edit_text. Embedding flags are not a license. Restricted rows cannot be used. Check skipped and truncated."""

    result_type = Catalog
    read_only = True
    source: Literal["all", "workspace", "system"] = "all"
    family: str | None = Field(
        default=None,
        min_length=1,
        max_length=80,
        description="Exact family filter, case-insensitive.",
    )
    text: str | None = Field(
        default=None,
        max_length=256,
        description="Optional nominal glyph check. Null means unchecked. Shaping is checked on write.",
    )
    offset: int = Field(default=0, ge=0, description="Use next_offset from the last page.")
    limit: int = Field(default=50, ge=1, le=100)

    def run(self, workspace: Workspace) -> Catalog:
        rows = []
        skipped = Counter()
        truncated = False
        for source in ("workspace", "system"):
            if self.source not in ("all", source):
                continue
            scan = scan_for(source)
            for key, data in scan.candidates(workspace, source):
                try:
                    face = read_face(data)
                    if not self.family or face.family.casefold() == self.family.casefold():
                        rows.append(describe_face(key, face, source, self.text))
                except Problem as exc:
                    if exc.code != "UNSUPPORTED_FONT":
                        raise
                    skipped[exc.code] += 1
                except (ValueError, RuntimeError):
                    skipped["UNSUPPORTED_FONT"] += 1
            skipped.update(scan.skipped)
            truncated |= scan.truncated

        def name(row):
            return row.family.casefold(), row.style.casefold()

        counts = Counter(map(name, rows))
        rows.sort(key=lambda row: (*name(row), row.font_id))
        end = self.offset + self.limit
        page = rows[self.offset : end]
        for row in page:
            row.name_collision = counts[name(row)] > 1
        return Catalog(
            fonts=page,
            total=len(rows),
            next_offset=end if end < len(rows) else None,
            skipped=dict(skipped),
            truncated=truncated,
        )
