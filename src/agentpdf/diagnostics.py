"""A bounded index of safe operation metadata for one local MCP connection."""

import time
from collections import deque
from typing import Annotated, ClassVar, Literal
from uuid import uuid4

from pydantic import Field

from .errors import Problem
from .journal import Event
from .models import Model

OperationId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
REMEDIES = {
    "ACCESS_DENIED": "Check authorized workspace access with the owner.",
    "ENCRYPTED_PDF": "Encryption detected. Password requirement unknown. Request an authorized unencrypted copy.",
    "PASSWORD_REQUIRED": "Request an authorized unencrypted copy. Do not send credentials.",
    "MALFORMED_PDF": "Request a valid PDF exported again from the source.",
    "PDF_PROCESSING_ERROR": "Cause unverified. Check the source with its owner.",
    "STALE_REVISION": "Read describe_document again. Compare the current revision with the approved changes before retrying.",
    "ALREADY_EXISTS": "Keep the original. Confirm a new destination or draft name.",
    "NOT_FOUND": "Check the authorized input or parent directory with the owner.",
    "INVALID_ARGUMENT": "Compare fields, units and allowed values with the discovered input schema.",
    "PAGE_RANGE": "Read the current page count and use a 1-based page number.",
    "UNKNOWN_ELEMENT": "Use describe_document to resolve the current sheet and element ID.",
    "NO_CHANGE": "Read the existing values before deciding if a change is necessary.",
    "LAYOUT_OVERFLOW": "Check margins, available space and dimensions in points.",
    "FONT_LICENSE_REQUIRED": "Obtain explicit rights to copy, subset and embed the selected font.",
    "FONT_NOT_FOUND": "Refresh list_fonts and check the exact approved face ID.",
    "FONT_EMBEDDING_RESTRICTED": "Request a licensed face permitting editable outline subsetting.",
    "MISSING_GLYPH": "Check list_fonts with the requested text. Confirm a suitable face with the user.",
    "REMOTE_DISABLED": "Use an approved local image or obtain explicit permission for a direct HTTPS image.",
    "UNSAFE_IMAGE_URL": "Request a direct public HTTPS image or a local file.",
    "IMAGE_REDIRECT": "Ask for the direct final image URL or a local file.",
    "UNSUPPORTED_IMAGE_FORMAT": "Use a single-frame PNG, JPEG, GIF, WebP or BMP.",
    "APPROVAL_REQUIRED": "Confirm the proposed working copy and fresh output with the user.",
    "SOURCE_CHANGED": "Inspect the source again and confirm the changed input before copying.",
    "SIGNED_PDF": "Request an authorized unsigned source.",
    "UNSUPPORTED_DOCUMENT": "Review inspect_elements blockers and page issues with the user.",
    "UNSUPPORTED_ELEMENT": "Check the element's unsupported reason in describe_document.",
    "EDIT_VERIFICATION_FAILED": "Review the saved revision and target ID. Report the failed verification.",
    "UNSAFE_PATH": "Use an authorized relative path without links.",
}


class Operation(Model):
    operation_id: OperationId
    step: int = Field(description="1-based call sequence in this connection, excluding lookups.")
    tool: str
    time_ms: int = Field(description="Unix milliseconds at journal publication or call completion.")
    source: Literal["journal", "session"]
    status: Literal["saved", "exported", "succeeded", "failed"]
    revision: int | None
    code: str | None
    remediation: str | None


class GetOperation(Model):
    """Look up one step by the operation_id returned with an MCP result. Read-only. Last 64 calls in this workspace and connection only. Check code and remediation before a safe retry."""

    result_type: ClassVar = Operation
    read_only: ClassVar = True
    operation_id: OperationId = Field(
        description="Opaque ID from this connection's response envelope."
    )


class OperationLog:
    def __init__(self):
        self.records: deque[Operation] = deque(maxlen=64)
        self.step = 0

    def record(self, tool: str, response: dict, event: Event | None) -> str:
        # Only allowlisted tool names and server-generated codes reach this index.
        # Never retain the request, response, exception, build name or path.
        self.step += 1
        code = response.get("error", {}).get("code")
        revision = response.get("result", {}).get("revision")
        status = "failed" if code else "succeeded"
        if event is not None and event.operation == tool and event.code == code:
            status = event.status
            revision = event.revision or None
        else:
            event = None
        entry = Operation(
            operation_id=uuid4().hex,
            step=self.step,
            tool=tool,
            time_ms=event.at_ms if event else time.time_ns() // 1_000_000,
            source="journal" if event else "session",
            status=status,
            revision=revision,
            code=code,
            remediation=REMEDIES.get(
                code, "Check the approved inputs and current state before retrying."
            )
            if code
            else None,
        )
        self.records.append(entry)
        return entry.operation_id

    def lookup(self, query: GetOperation) -> dict:
        for entry in self.records:
            if entry.operation_id == query.operation_id:
                return entry.model_dump(mode="json")
        raise Problem(
            "OPERATION_NOT_FOUND", "No matching operation in this connection's retained history."
        )
