"""Evidence from one exact, synthetic PDF text run. This is not a layout engine."""

import math
from typing import Literal, get_args

from pydantic import Field
from pypdf import PageObject

from .models import Font, Model, PathName, Request
from .pdfio import load, parsing, selected
from .workspace import Workspace

_SIMPLE_OPS = {b"BT", b"ET", b"Tf", b"TL", b"Tm", b"Tj", b"T*", b"cm"}
_IDENTITY = [1, 0, 0, 1, 0, 0]


class Expected(Model):
    font: Font
    left_margin_pt: float


class Observed(Model):
    font: str | None = None
    left_margin_pt: float | None = None


class Evidence(Model):
    reason: str
    matched_runs: int | None = None
    matched_text: str | None = None
    font_resource: str | None = None
    baseline_y_pt: float | None = None
    operator_index: int | None = None


class HeadingReport(Model):
    page: int
    rule: Literal["synthetic_heading_font_and_left_margin"] = (
        "synthetic_heading_font_and_left_margin"
    )
    heading: str
    expected: Expected
    observed: Observed
    tolerance_pt: float
    status: Literal["PASS", "FAIL", "UNKNOWN"]
    evidence: Evidence
    untrusted_content: Literal[True] = True


def base_font(page: PageObject, key: str | None) -> str | None:
    if key is None:
        return None
    try:
        font = page["/Resources"]["/Font"][key]
        if font["/Subtype"] != "/Type1" or font["/Encoding"] != "/WinAnsiEncoding":
            return None
        name = str(font["/BaseFont"]).removeprefix("/")
    except (KeyError, TypeError):
        return None
    return name if name in get_args(Font) else None


def measure(page: PageObject, heading: str) -> tuple[Observed, Evidence]:
    if (
        page.rotation != 0
        or page.user_unit != 1
        or page.mediabox.lower_left != (0, 0)
        or page.cropbox != page.mediabox
    ):
        return Observed(), Evidence(reason="UNSUPPORTED_GEOMETRY")
    content = page.get_contents()
    operations = content.operations if content is not None else []
    key = None
    match_count = 0
    observed = Observed()
    evidence = Evidence(reason="HEADING_MISSING", matched_runs=0)
    for index, (args, op) in enumerate(operations):
        if op not in _SIMPLE_OPS or (op == b"cm" and args != _IDENTITY):
            return Observed(), Evidence(reason="UNSUPPORTED_CONTENT")
        if op == b"Tf":
            key = str(args[0]) if len(args) == 2 and len(str(args[0])) <= 64 else None
        if op != b"Tj" or args != [heading]:
            continue
        match_count += 1
        if match_count > 1:
            continue
        # Never infer a missing Tm from a default origin or a previous line.
        previous, operator = operations[index - 1] if index else ([], None)
        observed.font = base_font(page, key)
        evidence = Evidence(
            reason="MISSING_POSITION",
            matched_runs=1,
            matched_text=heading,
            font_resource=key,
            operator_index=index + 1,
        )
        if operator == b"Tm" and len(previous) == 6 and previous[:4] == _IDENTITY[:4]:
            x, y = map(float, previous[4:])
            if (
                math.isfinite(x)
                and math.isfinite(y)
                and 0 <= x < page.mediabox.width
                and 0 < y < page.mediabox.height
            ):
                observed.left_margin_pt = x
                evidence.baseline_y_pt = y
                evidence.reason = "MEASURED" if observed.font else "MISSING_FONT"
    if match_count > 1:
        return Observed(), Evidence(reason="AMBIGUOUS_HEADING", matched_runs=match_count)
    return observed, evidence


class ReviewHeading(Request):
    """Check one exact ASCII heading on a simple synthetic text page. Missing evidence is UNKNOWN."""

    read_only = True
    result_type = HeadingReport
    path: PathName
    heading: str = Field(min_length=1, max_length=160, pattern=r"^[ -~]*[!-~][ -~]*$")
    page: int = Field(default=1, ge=1)
    font: Font = "Helvetica-Bold"
    left_margin_pt: float = Field(default=72, ge=0, le=14_400)
    tolerance_pt: float = Field(default=0.5, ge=0, le=10)

    def run(self, workspace: Workspace) -> HeadingReport:
        reader = load(workspace, self.path)
        selected(len(reader.pages), [self.page])
        with parsing():
            observed, evidence = measure(reader.pages[self.page - 1], self.heading)
        status = "UNKNOWN"
        if observed.font is not None and observed.left_margin_pt is not None:
            margin_ok = abs(observed.left_margin_pt - self.left_margin_pt) <= self.tolerance_pt
            status = "PASS" if observed.font == self.font and margin_ok else "FAIL"
        return HeadingReport(
            page=self.page,
            heading=self.heading,
            expected=Expected(font=self.font, left_margin_pt=self.left_margin_pt),
            observed=observed,
            tolerance_pt=self.tolerance_pt,
            status=status,
            evidence=evidence,
        )
