"""Caps apply equally to CLI and MCP requests."""

from io import BytesIO

from .errors import Problem

MIB = 1024 * 1024
MAX_FILE = 16 * MIB
MAX_INPUT = 32 * MIB
MAX_PARTS_BYTES = 64 * MIB
MAX_REQUEST = 256 * 1024
MAX_PAGES = 200
MAX_TEXT = 65_536
MAX_PIXELS = 12_000_000
MAX_DIMENSION = 14_400


class OutputBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_FILE:
            raise Problem("FILE_LIMIT", "PDF output would exceed 16 MiB.")
        return super().write(data)
