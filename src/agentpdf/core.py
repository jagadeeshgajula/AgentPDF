"""Only these PDF operations can be invoked by either adapter."""

import json

from .create import Create
from .drafts import DRAFTS, record_failure
from .errors import Problem, error_response
from .inventory import InspectElements
from .limits import MAX_REQUEST
from .models import Request
from .operations import Extract, Insert, Inspect, Merge, Remove, Reorder, Rotate, Split, Stamp
from .pdfio import parser_limits
from .review import ReviewHeading
from .working_copy import COPY_OPERATIONS
from .workspace import Workspace

FILE_OPERATIONS: dict[str, type[Request]] = {
    "create": Create,
    "inspect": Inspect,
    "inspect_elements": InspectElements,
    "extract": Extract,
    "merge": Merge,
    "split": Split,
    "rotate": Rotate,
    "reorder": Reorder,
    "insert": Insert,
    "remove": Remove,
    "stamp": Stamp,
    "review_heading": ReviewHeading,
}
JSON_OPERATIONS = {**DRAFTS, **COPY_OPERATIONS}
OPERATIONS = {**FILE_OPERATIONS, **JSON_OPERATIONS}


def check_request_size(arguments: dict) -> None:
    try:
        size = len(json.dumps(arguments, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Problem("INVALID_ARGUMENT", "Invalid JSON or Unicode.") from exc
    if size > MAX_REQUEST:
        raise Problem("REQUEST_LIMIT", "Request JSON exceeds 256 KiB.")


def execute(workspace: Workspace, operation: type[Request], arguments: dict) -> dict:
    workspace.published_event = None
    check_request_size(arguments)
    try:
        request = operation.model_validate(arguments)
        with parser_limits():
            return request.run(workspace).model_dump(mode="json")
    except Exception as exc:
        error = error_response(exc)["error"]
        record_failure(workspace, operation, arguments, error["code"])
        event = workspace.published_event
        if event and event.revision and "current_revision" not in error:
            raise Problem(**error, current_revision=event.revision) from exc
        raise
