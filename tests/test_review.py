"""On-disk PDF evidence, including cases where a verdict would be unjustified."""

import pytest
from conftest import document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

HEADING = "River survey"


def spec(text=HEADING, font="Helvetica-Bold", margin=72):
    data = document(text)
    block = data["pages"][0]["blocks"][0]
    block.update(font=font, size_pt=24, left_pt=margin)
    data["pages"][0]["blocks"].append({"kind": "text", "text": "Water levels and observations."})
    return data


@pytest.mark.parametrize(
    ("case", "data", "expected", "font", "margin"),
    [
        ("good", spec(), "PASS", "Helvetica-Bold", 72),
        ("wrong-font", spec(font="Times-Roman"), "FAIL", "Times-Roman", 72),
        ("wrong-margin", spec(margin=108), "FAIL", "Helvetica-Bold", 108),
        ("missing-heading", spec(text="Other text"), "UNKNOWN", None, None),
    ],
)
def test_four_synthetic_cases_via_cli(cli, invoke, case, data, expected, font, margin):
    name = case + ".pdf"
    invoke("create", document=data, output=name)
    report = cli("review_heading", name, "--heading", HEADING)
    assert report["page"] == 1
    assert report["rule"] == "synthetic_heading_font_and_left_margin"
    assert report["status"] == expected
    assert report["expected"] == {"font": "Helvetica-Bold", "left_margin_pt": 72}
    assert report["observed"] == {"font": font, "left_margin_pt": margin}
    evidence = report["evidence"]
    if expected == "UNKNOWN":
        assert evidence["reason"] == "HEADING_MISSING" and evidence["matched_runs"] == 0
        assert evidence["matched_text"] is None
    else:
        assert evidence["matched_text"] == HEADING and evidence["matched_runs"] == 1
        assert evidence["reason"] == "MEASURED" and evidence["baseline_y_pt"] == 696
        assert evidence["font_resource"].startswith("/F") and evidence["operator_index"] > 0


def test_review_page_tolerance_and_ambiguity(invoke):
    data = spec(text="Different heading")
    data["pages"].extend(spec(margin=72.5)["pages"])
    last = spec()["pages"][0]
    last["blocks"].append(last["blocks"][0])
    data["pages"].append(last)
    invoke("create", document=data, output="cases.pdf")

    def check(page, tolerance=0.5):
        return invoke(
            "review_heading", path="cases.pdf", heading=HEADING, page=page, tolerance_pt=tolerance
        )

    assert check(1)["status"] == "UNKNOWN"
    assert check(2)["status"] == "PASS"
    assert check(2, 0.4)["status"] == "FAIL"
    assert check(3)["status"] == "UNKNOWN"
    assert check(3)["evidence"]["matched_runs"] == 2
    invoke("rotate", path="cases.pdf", degrees=90, output="rotated.pdf")
    rotated = invoke("review_heading", path="rotated.pdf", heading=HEADING, page=2)
    assert rotated["status"] == "UNKNOWN"
    assert rotated["evidence"]["reason"] == "UNSUPPORTED_GEOMETRY"


@pytest.mark.parametrize(
    ("stream", "reason"),
    [
        (b"BT /NoFont 20 Tf 1 0 0 1 120 700 Tm (River survey) Tj ET", "MISSING_FONT"),
        (b"BT /F1 20 Tf (River survey) Tj ET", "MISSING_POSITION"),
        (
            b"1 0 0 1 12 20 cm BT /F1 20 Tf 1 0 0 1 72 700 Tm (River survey) Tj ET",
            "UNSUPPORTED_CONTENT",
        ),
    ],
)
def test_incomplete_evidence_never_passes_or_fails(root, invoke, stream, reason):
    invoke("create", document=spec(), output="base.pdf")
    page = PdfReader(root / "base.pdf").pages[0]
    altered = DecodedStreamObject()
    altered.set_data(stream)
    page[NameObject("/Contents")] = altered
    writer = PdfWriter()
    writer.add_page(page)
    writer.write(root / "altered.pdf")
    report = invoke("review_heading", path="altered.pdf", heading=HEADING)
    assert report["status"] == "UNKNOWN"
    assert report["evidence"]["reason"] == reason
