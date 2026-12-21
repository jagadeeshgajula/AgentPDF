"""Human command syntax, one JSON response on stdout."""

import argparse
import json
import logging
import sys
from pathlib import Path

from .core import JSON_OPERATIONS, OPERATIONS, execute
from .errors import Problem, respond
from .limits import MAX_REQUEST
from .trash import restore, trash
from .workspace import Workspace


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message: str) -> None:
        raise Problem("INVALID_ARGUMENT", message)


def page_list(value: str) -> list[int]:
    tokens = value.split(",")
    if not all(t.isascii() and t.isdecimal() for t in tokens):
        raise argparse.ArgumentTypeError("Expected comma-separated page numbers, e.g. 2,1,3.")
    return [int(t) for t in tokens]


def parser() -> Parser:
    root = Parser(prog="agentpdf", description="Local PDF operations. All page numbers start at 1.")
    root.add_argument("--workspace", required=True, type=Path, help="Existing local directory.")
    commands = root.add_subparsers(dest="command", required=True)
    for name, operation in OPERATIONS.items():
        command = commands.add_parser(name, help=operation.__doc__, description=operation.__doc__)
        if name in JSON_OPERATIONS:
            command.add_argument("spec", help="Workspace-relative JSON request or - for stdin.")
            continue
        if name == "create":
            command.add_argument("spec", help="Workspace-relative JSON document or - for stdin.")
        elif name == "merge":
            command.add_argument("inputs", nargs="+", help="Two or more workspace PDFs in order.")
        else:
            command.add_argument("path", help="Workspace-relative PDF.")
        if name == "split":
            command.add_argument("--output-dir", required=True, help="A new directory name.")
            command.add_argument("--starts", type=page_list, help="First pages after part one.")
        elif not operation.read_only:
            command.add_argument("-o", "--output", required=True, help="A new PDF path.")
        if name in {"extract", "rotate", "insert", "reorder", "remove", "stamp"}:
            command.add_argument(
                "--pages",
                type=page_list,
                required=name in {"reorder", "remove"},
                help="Comma-separated 1-based page numbers.",
            )
        if name == "inspect_elements":
            command.add_argument("--page", type=int, default=1)
        elif name == "rotate":
            command.add_argument("--degrees", type=int, required=True, choices=(90, 180, 270))
        elif name == "insert":
            command.add_argument("source", help="PDF to insert pages from.")
            command.add_argument("--before", required=True, type=int)
        elif name == "stamp":
            command.add_argument("--text", required=True)
            command.add_argument("--mode", choices=("stamp", "watermark"), default="stamp")
        elif name == "review_heading":
            command.add_argument("--heading", required=True)
            command.add_argument("--page", type=int, default=1)
            command.add_argument("--font", default="Helvetica-Bold")
            command.add_argument("--left-margin-pt", type=float, default=72)
            command.add_argument("--tolerance-pt", type=float, default=0.5)
    preview = commands.add_parser("preview", help="Watch one draft in a private local browser.")
    preview.add_argument("build", help="Lowercase draft name to watch, including a future draft.")
    preview.add_argument(
        "--print-url",
        action="store_true",
        help="Print a private URL instead of opening the browser.",
    )
    move = commands.add_parser("trash", help="Move a file to reversible workspace trash.")
    move.add_argument("path")
    undo = commands.add_parser("restore", help="Restore by the receipt ID returned by trash.")
    undo.add_argument("id")
    for action in (move, undo):
        action.add_argument("--confirm", action="store_true", help="Confirm this human action.")
    return root


def read_document(workspace: Workspace, spec: str) -> dict:
    if spec == "-":
        data = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(data) > MAX_REQUEST:
            raise Problem("REQUEST_LIMIT", "Document JSON exceeds 256 KiB.")
    else:
        data = workspace.read(spec, limit=MAX_REQUEST)
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Problem("INVALID_JSON", "Expected a UTF-8 JSON document.") from exc


def run(argv: list[str] | None) -> dict:
    args = vars(parser().parse_args(argv))
    workspace = Workspace(args.pop("workspace"))
    command = args.pop("command")
    if command == "preview":
        from .preview import launch

        return launch(workspace, args["build"], args["print_url"])
    if command in ("trash", "restore"):
        if not args["confirm"]:
            raise Problem("CONFIRM_REQUIRED", f"Explicitly confirm {command} with --confirm.")
        if command == "trash":
            return trash(workspace, args["path"])
        return restore(workspace, args["id"])
    if command == "create":
        args["document"] = read_document(workspace, args.pop("spec"))
    elif command in JSON_OPERATIONS:
        args = read_document(workspace, args["spec"])
    return execute(workspace, OPERATIONS[command], args)


def main(argv: list[str] | None = None) -> int:
    logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)
    logging.getLogger("fontTools").setLevel(logging.CRITICAL + 1)
    result = respond(lambda: run(argv))
    print(json.dumps(result, allow_nan=False))
    return 0 if result["ok"] else 2
