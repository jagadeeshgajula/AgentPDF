from pypdf import PdfReader


def test_blank_pages_and_preservation(root, invoke):
    spec = {"pages": [{}, {"blocks": []}, {"blocks": [{"kind": "text", "text": "Last"}]}]}
    invoke("create", document=spec, output="blank.pdf")
    source = (root / "blank.pdf").read_bytes()
    reader = PdfReader(root / "blank.pdf")
    assert len(reader.pages) == 3
    assert [p.extract_text().strip() for p in reader.pages] == ["", "", "Last"]
    assert not reader.pages[0].images
    invoke("remove", path="blank.pdf", pages=[2, 3], output="only.pdf")
    assert (root / "blank.pdf").read_bytes() == source
    assert len(PdfReader(root / "only.pdf").pages) == 1
