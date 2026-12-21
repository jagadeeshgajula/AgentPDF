"""The human CLI alone imports these mutating operations."""

import hashlib
import json
import os
import re
from uuid import uuid4

from .errors import Problem
from .workspace import TRASH, Directory, Workspace


def _move(source: Directory, name: str, dest: Directory, target: str, digest: str | None) -> str:
    before = source.stat(name)
    actual = hashlib.sha256(source.read(name)).hexdigest()
    if digest is not None and actual != digest:
        raise Problem("TRASH_CHANGED", "Trashed file no longer matches its receipt.")
    if not os.path.samestat(before, source.stat(name)):
        raise Problem("FILE_CHANGED", "File changed during the move.")
    source.move(name, dest, target)
    return actual


def trash(workspace: Workspace, path: str) -> dict:
    receipt_id = uuid4().hex
    with workspace.parent(path) as (source, name), workspace.directory() as root:
        data = source.read(name)
        digest = hashlib.sha256(data).hexdigest()
        try:
            root.mkdir(TRASH)
        except FileExistsError:
            pass
        with root.child(TRASH) as dest:
            record = {"path": path, "sha256": digest}
            # The recovery record must already exist if the process stops after the rename.
            dest.publish(receipt_id + ".json", json.dumps(record).encode("utf-8"))
            _move(source, name, dest, receipt_id + ".bin", digest)
    return {"id": receipt_id, "path": path, "sha256": digest, "moved": True}


def restore(workspace: Workspace, receipt_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", receipt_id):
        raise Problem("INVALID_ARGUMENT", "Expected the 32-character receipt ID.")
    with workspace.directory((TRASH,)) as source:
        try:
            record = json.loads(source.read(receipt_id + ".json", 8192))
            path, digest = record["path"], record["sha256"]
            if not isinstance(path, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError
        except (KeyError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise Problem("INVALID_RECEIPT", "Malformed trash receipt.") from exc
        # Treat paths from on-disk receipts exactly like fresh, untrusted user input.
        with workspace.parent(path) as (dest, name):
            _move(source, receipt_id + ".bin", dest, name, digest)
    return {"id": receipt_id, "path": path, "sha256": digest, "restored": True}
