"""Approval-bound import, compare-and-swap edits and readback for existing PDFs."""

from pydantic import Field

from .drafts import DraftName, DraftWrite, ExpectedRevision, check_revision
from .errors import Problem
from .inventory import Inventory, ObjectId, PdfElement, SourceHash, WorkingCopy, inspect_bytes
from .journal import digest, invalid, journal
from .models import Model, PathName, Request
from .pdf_changes import Change, rewrite
from .pdfio import read_pdf
from .scene import PageId, PageNumber
from .workspace import Workspace


class CopyReceipt(Model):
    build: DraftName
    source_sha256: SourceHash
    pdf_sha256: SourceHash
    revision: int
    page_count: int
    page_ids: list[PageId]
    provided_fields: list[str]
    untrusted_content: bool = True


class ChangeReceipt(CopyReceipt):
    page: PageNumber
    element_id: ObjectId
    op: str
    removed: bool
    applied_element: PdfElement | None
    defaults_used: dict[str, float]
    null_fields: list[str]


def require_allowed(inventory: Inventory) -> None:
    if "SIGNATURE_PRESENT" in inventory.blockers or "SIGNATURE_FIELD" in inventory.blockers:
        raise Problem(
            "SIGNED_PDF", "Signature indicators or fields found. Request an unsigned source."
        )
    if inventory.blockers:
        raise Problem(
            "UNSUPPORTED_DOCUMENT", "Document-wide restrictions. Check inspect_elements.blockers."
        )


class OpenWorkingCopy(Request):
    """After separate user approval, copy an inspected, unprotected PDF into a new build. Pass the exact source_sha256. Revision 1 preserves original bytes. Use describe_document, edit_pdf_element, then export_document at the verified revision to a fresh path."""

    result_type = CopyReceipt
    build: DraftName
    path: PathName
    source_sha256: SourceHash = Field(
        description="Digest returned by inspect_elements for this source."
    )
    approved: bool = Field(
        description="True only after user approval of the working copy, changes and new output."
    )

    def run(self, workspace: Workspace) -> CopyReceipt:
        if not self.approved:
            raise Problem("APPROVAL_REQUIRED", "Obtain approval before opening a working copy.")
        data = workspace.read(self.path)
        if digest(data) != self.source_sha256:
            raise Problem(
                "SOURCE_CHANGED", "Source bytes changed. Inspect again and confirm the target."
            )
        inventory = inspect_bytes(data, read_pdf(data))
        require_allowed(inventory)
        if not any(sheet.can_add for sheet in inventory.pages):
            raise Problem("UNSUPPORTED_DOCUMENT", "No pages support working-copy edits.")
        copy = WorkingCopy(
            build=self.build,
            title=self.build,
            revision=1,
            source_sha256=self.source_sha256,
            pages=inventory.pages,
        )
        ids = [sheet.id for sheet in copy.pages]
        with journal(workspace, self.build, write=True) as store:
            head = store.event(store.latest())
            if head.snapshot:
                raise Problem("ALREADY_EXISTS", "Choose a new working copy name.")
            event = store.append(
                head, "open_working_copy", list(range(1, len(ids) + 1)), ids, scene=copy, pdf=data
            )
        return CopyReceipt(
            build=self.build,
            source_sha256=self.source_sha256,
            pdf_sha256=event.pdf_sha256,
            revision=event.revision,
            page_count=len(ids),
            page_ids=ids,
            provided_fields=sorted(self.model_fields_set),
        )


def failed_check() -> Problem:
    return Problem(
        "EDIT_VERIFICATION_FAILED", "Object readback differed. The previous revision is intact."
    )


def matches(expected: PdfElement, actual: PdfElement) -> bool:
    """Check type, text, styling and frame against the newly parsed result."""
    if not actual.editable or expected.kind != actual.kind:
        return False
    if (expected.width_px, expected.height_px) != (actual.width_px, actual.height_px):
        return False
    for field in ("text", "font", "color", "stroke_color"):
        value = getattr(expected, field)
        if field in ("color", "stroke_color") and value:
            value = value.upper()
        if value != getattr(actual, field):
            return False
    for field in ("origin_x_pt", "baseline_pt", "size_pt", "opacity", "stroke_width_pt"):
        value = getattr(expected, field)
        measured = getattr(actual, field)
        if value is not None and (measured is None or abs(value - measured) > 0.001):
            return False
    for requested, measured in ((expected.frame, actual.frame), (expected.segment, actual.segment)):
        if requested and (
            not measured
            or any(
                abs(value - getattr(measured, field)) > 0.01
                for field, value in requested.model_dump().items()
            )
        ):
            return False
    return True


def verify_edit(
    before: WorkingCopy, after: Inventory, number: int, key: str, expected: PdfElement | None
) -> PdfElement | None:
    require_allowed(after)
    if len(before.pages) != len(after.pages):
        raise failed_check()
    for original, revised in zip(before.pages, after.pages, strict=True):
        if original.page != number:
            if original != revised:
                raise failed_check()
            continue
        if original.size != revised.size or not revised.can_add:
            raise failed_check()
        if [item for item in original.elements if item.id != key] != [
            item for item in revised.elements if item.id != key
        ]:
            raise failed_check()
    sheet = after.pages[number - 1]
    actual = next((item for item in sheet.elements if item.id == key), None)
    if expected is None:
        if actual is not None:
            raise failed_check()
        return None
    if actual is None or not matches(expected, actual):
        raise failed_check()
    box = actual.frame or actual.bounds
    if (
        min(box.left_pt, box.top_pt) < -0.01
        or box.left_pt + box.width_pt > sheet.width_pt + 0.01
        or box.top_pt + box.height_pt > sheet.height_pt + 0.01
    ):
        raise Problem("LAYOUT_OVERFLOW", "The new object extends beyond the page.")
    return actual


class EditPdfElement(DraftWrite):
    """Apply one typed change to an approved working copy. Read describe_document first. Use only editable pN-eN IDs. Omit unchanged fields. New objects paint last. Removal deletes the paint operation and is not secure redaction. Verify applied_element and revision before exporting."""

    operation = "edit_pdf_element"
    result_type = ChangeReceipt
    expected_revision: ExpectedRevision
    page: PageNumber = Field(description="1-based working-copy page. ID prefix must agree.")
    change: Change

    def run(self, workspace: Workspace) -> ChangeReceipt:
        with journal(workspace, self.build, write=True) as store:
            head = store.event(store.latest())
            copy = store.scene(head)
            if not isinstance(copy, WorkingCopy):
                raise Problem("NOT_WORKING_COPY", "Use open_working_copy with an approved source.")
            check_revision(copy.revision, self.expected_revision)
            sheet = copy.page(self.page)
            original = store.pdf(head)
            reader = read_pdf(original)
            # Re-bind the target to the current bytes. Never trust stored offsets or editable flags.
            inspected = inspect_bytes(original, reader, [self.page])
            require_allowed(inspected)
            if inspected.pages[0] != sheet:
                raise invalid()
            data, key, expected = rewrite(reader, sheet, self.change, workspace)
            result = inspect_bytes(data, read_pdf(data))
            applied = verify_edit(copy, result, self.page, key, expected)
            copy.pages = result.pages
            copy.revision += 1
            provided = self.change.model_dump(exclude_none=True, exclude_unset=True)
            defaults = {}
            if self.change.op == "add_image" and "opacity" not in provided:
                defaults["change.opacity"] = 1
            if (
                self.change.op.endswith("_rectangle")
                and "stroke_color" in provided
                and "stroke_width_pt" not in provided
                and not any(el.id == key and el.stroke_color for el in sheet.elements)
            ):
                defaults["change.stroke_width_pt"] = 1
            receipt = ChangeReceipt(
                build=self.build,
                source_sha256=copy.source_sha256,
                pdf_sha256=result.source_sha256,
                revision=copy.revision,
                page_count=len(copy.pages),
                page_ids=[s.id for s in copy.pages],
                page=self.page,
                element_id=key,
                removed=applied is None,
                applied_element=applied,
                op=self.change.op,
                defaults_used=defaults,
                null_fields=sorted(
                    f"change.{name}"
                    for name in self.change.model_fields_set
                    if getattr(self.change, name) is None
                ),
                provided_fields=sorted(
                    [*self.model_fields_set, *(f"change.{name}" for name in provided)]
                ),
            )
            store.append(head, self.operation, [self.page], [sheet.id], scene=copy, pdf=data)
            return receipt


COPY_OPERATIONS = {"open_working_copy": OpenWorkingCopy, "edit_pdf_element": EditPdfElement}
