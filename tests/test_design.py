import pypdfium2 as pdfium
import pytest


def raster(path, index=0):
    with pdfium.PdfDocument(path) as document:
        page = document[index]
        bitmap = page.render()
        result = bitmap.to_pil().convert("RGB")
        bitmap.close()
        page.close()
        return result


@pytest.mark.parametrize("shape,width", [("circle", 100), ("ellipse", 140), ("rectangle", 140)])
def test_shape_geometry_and_identity(invoke, root, shape, width):
    invoke("new_document", build="art", paper="Letter", page_count=2)
    invoke(
        "add_shape",
        build="art",
        page=2,
        left_pt=80,
        top_pt=200,
        width_pt=width,
        height_pt=100,
        shape=shape,
    )
    invoke("reorder_pages", build="art", pages=[2, 1])
    page = invoke("describe_document", build="art")["sheet"]
    assert page["id"] == "p2" and page["elements"][0]["id"] == "e1"
    invoke("export_document", build="art", output="art.pdf")
    result = raster(root / "art.pdf")
    assert result.getpixel((80 + width // 2, 250)) == (0, 0, 0)
    assert result.getpixel((82, 202)) == ((0, 0, 0) if shape == "rectangle" else (255, 255, 255))
    assert result.getpixel((81 + width, 250)) == (255, 255, 255)
    with pdfium.PdfDocument(root / "art.pdf") as doc:
        page = doc[0]
        objects = list(page.get_objects())
        assert [o.type for o in objects] == [pdfium.raw.FPDF_PAGEOBJ_PATH]
        assert objects[0].get_bounds() == pytest.approx([80, 492, 80 + width, 592])


def test_rejected_shape_leaves_no_element(invoke):
    invoke("new_document", build="art", paper="Letter")
    spec = dict(build="art", page=1, left_pt=72, top_pt=144, width_pt=120, height_pt=60)
    invoke("add_shape", **spec, shape="circle", error="INVALID_ARGUMENT")
    invoke("add_shape", **spec, shape="polygon", error="INVALID_ARGUMENT")
    spec["left_pt"] = 440
    invoke("add_shape", **spec, shape="ellipse", error="LAYOUT_OVERFLOW")
    state = invoke("describe_document", build="art")
    assert state["sheet"]["elements"] == [] and state["revision"] == 1


def test_text_and_shape_colors_keep_geometry_and_stay_local(invoke, root, picture):
    invoke("new_document", build="art", heading="Title", body="Plain")
    spec = dict(build="art", page=1)
    invoke("add_shape", **spec, shape="circle", width_pt=88, height_pt=88, left_pt=72, top_pt=200)
    invoke("set_color", **spec, element_id="e1", color="#003366")
    invoke("set_color", **spec, element_id="e3", color="#cc6633")
    invoke("edit_text", **spec, element_id="e1", size_pt=30)
    invoke("place_image", **spec, path=picture)
    items = invoke("describe_document", **spec)["sheet"]["elements"]
    assert [e["color"] for e in items[:3]] == ["#003366", "#000000", "#CC6633"]
    invoke("set_color", **spec, element_id="e4", color="#cc6633", error="WRONG_ELEMENT_TYPE")
    invoke("set_color", **spec, element_id="e3", color="#cc6633", error="NO_CHANGE")
    for color in ("red", "#fff", "#be302bbb", "url(test)", "#AABBCC\n"):
        invoke("set_color", **spec, element_id="e1", color=color, error="INVALID_ARGUMENT")
    invoke("export_document", build="art", output="art.pdf")
    img = raster(root / "art.pdf")
    assert img.getpixel((116, 244)) == (204, 102, 51)
    assert (0, 51, 102) in img.crop((70, 70, 260, 110)).get_flattened_data()


def test_background_follows_sheet_and_clears_exactly(invoke, root):
    invoke("new_document", build="art", page_count=2, paper="Letter", heading="Keepsake")
    invoke("export_document", build="art", output="before.pdf")
    spec = dict(build="art", page=1)
    changed = invoke("set_background", **spec, color="#ddeecc")
    assert changed["page_ids"] == ["p1"] and changed["changed_pages"] == [1]
    invoke("set_background", **spec, color="#DDEECC", error="NO_CHANGE")
    invoke("set_background", **spec, color="invalid", error="INVALID_ARGUMENT")
    assert invoke("describe_document", **spec)["revision"] == 2
    invoke("reorder_pages", build="art", pages=[2, 1])
    invoke("set_page_layout", build="art", page=2, orientation="landscape")
    invoke("export_document", build="art", output="moved.pdf")
    assert raster(root / "moved.pdf").getpixel((10, 10)) == (255, 255, 255)
    moved = raster(root / "moved.pdf", 1)
    assert moved.getpixel((791, 611)) == (221, 238, 204)
    assert (0, 0, 0) in moved.crop((72, 72, 220, 111)).get_flattened_data()
    invoke("set_background", build="art", page=2, color=None)
    invoke("set_page_layout", build="art", page=2, orientation="portrait")
    invoke("reorder_pages", build="art", pages=[2, 1])
    invoke("export_document", build="art", output="clear.pdf")
    assert (root / "before.pdf").read_bytes() == (root / "clear.pdf").read_bytes()


@pytest.mark.parametrize("direction", ["horizontal", "vertical"])
def test_gradient_substitutes_background_and_tracks_new_geometry(invoke, root, direction):
    invoke("new_document", build="art", paper="Letter")
    spec = dict(build="art", page=1)
    invoke("set_background", **spec, color="#FF0000")
    invoke(
        "set_gradient", **spec, start_color="#ffffff", end_color="#FFFFFF", error="INVALID_ARGUMENT"
    )
    colors = dict(start_color="#000000", end_color="#ffffff", direction=direction)
    invoke("set_gradient", **spec, **colors)
    invoke("set_gradient", **spec, **colors, error="NO_CHANGE")
    invoke("set_page_layout", **spec, orientation="landscape")
    assert invoke("describe_document", **spec)["sheet"]["background"]["end_color"] == "#FFFFFF"
    invoke("export_document", build="art", output="gradient.pdf")
    path = root / "gradient.pdf"
    with pdfium.PdfDocument(path) as doc:
        page = doc[0]
        assert [o.type for o in page.get_objects()] == [pdfium.raw.FPDF_PAGEOBJ_SHADING]
    image = raster(path)
    for fraction in (0.01, 0.25, 0.5, 0.75, 0.99):
        coordinates = (
            (int(792 * fraction), 70) if direction == "horizontal" else (70, int(612 * fraction))
        )
        assert image.getpixel(coordinates) == pytest.approx([255 * fraction] * 3, abs=2)
    invoke("set_background", **spec, color=None)
    invoke("export_document", build="art", output="cleared.pdf")
    assert raster(root / "cleared.pdf").getextrema() == ((255, 255),) * 3


def test_header_repeats_without_moving_content_and_rejects_overflow(invoke, root):
    invoke("new_document", build="art", paper="Letter", heading="Main")
    invoke("export_document", build="art", output="before.pdf")
    invoke("set_header", build="art", text="Season", color="#003366", align="right")
    invoke("add_page", build="art", heading="Next")
    assert invoke("describe_document", build="art", page=2)["header"]["text"] == "Season"
    invoke("set_header", build="art", text="Two\nlines", error="INVALID_ARGUMENT")
    invoke("set_header", build="art", text="W" * 200, error="LAYOUT_OVERFLOW")
    invoke("set_page_layout", build="art", page=2, margin_pt=19, error="LAYOUT_OVERFLOW")
    assert invoke("describe_document", build="art")["revision"] == 3
    invoke("export_document", build="art", output="header.pdf")
    before = raster(root / "before.pdf")
    current = raster(root / "header.pdf")
    assert (
        before.crop((0, 72, *before.size)).tobytes()
        == current.crop((0, 72, *before.size)).tobytes()
    )
    assert current.crop((480, 0, 540, 72)).getextrema()[0][0] < 100
    assert (
        current.crop((0, 0, 612, 72)).tobytes()
        == raster(root / "header.pdf", 1).crop((0, 0, 612, 72)).tobytes()
    )
    cleared = invoke("set_header", build="art", text=None)
    assert cleared["changed_pages"] == [1, 2]
    invoke("export_document", build="art", output="cleared.pdf")
    assert raster(root / "cleared.pdf").tobytes() == before.tobytes()


def test_footer_independent_of_header_and_unchanged_prior_export(invoke, root):
    invoke("new_document", build="art", heading="Main", paper="Letter")
    invoke("set_header", build="art", text="Notes")
    invoke("export_document", build="art", output="header.pdf")
    original = (root / "header.pdf").read_bytes()
    invoke("set_footer", build="art", text="Notes", align="right", size_pt=12)
    invoke("add_page", build="art", before=1)
    invoke("set_page_layout", build="art", page=1, orientation="landscape")
    invoke("set_footer", build="art", text="Notes", align="right", size_pt=12, error="NO_CHANGE")
    invoke("set_page_layout", build="art", page=2, margin_pt=23, error="LAYOUT_OVERFLOW")
    invoke("set_footer", build="art", text="A" * 200, error="LAYOUT_OVERFLOW")
    state = invoke("describe_document", build="art", page=1)
    assert state["revision"] == 5 and state["footer"]["text"] == state["header"]["text"] == "Notes"
    invoke("export_document", build="art", output="notes.pdf")
    for index in (0, 1):
        img = raster(root / "notes.pdf", index)
        w, h = img.size
        assert img.crop((w - 120, h - 50, w - 72, h - 15)).getextrema()[0][0] < 80
        assert img.crop((72, 10, 120, 55)).getextrema()[0][0] < 80
    invoke("delete_page", build="art", page=1)
    invoke("set_footer", build="art", text=None)
    invoke("export_document", build="art", output="restored.pdf")
    assert (root / "restored.pdf").read_bytes() == original == (root / "header.pdf").read_bytes()


def test_page_numbers_follow_order_and_do_not_overprint_footer(invoke, root):
    invoke("new_document", build="art", heading="North")
    invoke("add_page", build="art", heading="South")
    invoke("set_footer", build="art", text="Field notes")
    invoke("export_document", build="art", output="before.pdf")
    invoke("set_page_numbers", build="art", align="left", error="LAYOUT_OVERFLOW")
    invoke("set_page_numbers", build="art", show_total=True)
    invoke("set_footer", build="art", align="right", text="Bad", error="LAYOUT_OVERFLOW")
    invoke("set_page_numbers", build="art", show_total=True, error="NO_CHANGE")
    invoke("reorder_pages", build="art", pages=[2, 1])
    state = invoke("describe_document", build="art")
    assert state["page_numbers"]["show_total"] and state["revision"] == 5
    pages = invoke("extract_document", build="art")["pages"]
    assert [item["text"].split() for item in pages] == [
        "South Field notes Page 1 of 2".split(),
        "North Field notes Page 2 of 2".split(),
    ]
    invoke("reorder_pages", build="art", pages=[2, 1])
    invoke("set_page_numbers", build="art", enabled=False)
    invoke("export_document", build="art", output="after.pdf")
    assert (root / "before.pdf").read_bytes() == (root / "after.pdf").read_bytes()


def test_watermark_rotation_alpha_and_stacking(invoke, root):
    invoke("new_document", build="art", paper="Letter")
    invoke("set_background", build="art", page=1, color="#FFFFFF")
    invoke(
        "add_shape",
        build="art",
        page=1,
        shape="rectangle",
        left_pt=256,
        top_pt=392,
        width_pt=100,
        height_pt=8,
    )
    invoke("export_document", build="art", output="clean.pdf")
    options = dict(build="art", text="DRAFT", rotation_deg=90, opacity=0.5, color="#FF0000")
    invoke("set_watermark", **options)
    invoke("set_watermark", **options, error="NO_CHANGE")
    invoke("set_watermark", build="art", text="X" * 100, error="LAYOUT_OVERFLOW")
    invoke("set_watermark", build="art", text="two\nlines", error="INVALID_ARGUMENT")
    invoke("set_watermark", build="art", text="A", opacity=0, error="INVALID_ARGUMENT")
    state = invoke("describe_document", build="art")
    assert state["revision"] == 4 and state["watermark"]["rotation_deg"] == 90
    invoke("export_document", build="art", output="draft.pdf")
    image = raster(root / "draft.pdf")
    assert image.crop((256, 392, 356, 400)).getextrema() == ((0, 0),) * 3
    assert image.crop((270, 310, 338, 390)).getextrema()[1][0] in (127, 128)
    assert image.crop((200, 310, 265, 390)).getextrema() == ((255, 255),) * 3
    invoke("set_watermark", build="art", text=None)
    invoke("export_document", build="art", output="cleaned.pdf")
    assert (root / "cleaned.pdf").read_bytes() == (root / "clean.pdf").read_bytes()


def test_watermark_fits_every_sheet(invoke):
    invoke("new_document", build="art", paper="A4", orientation="landscape")
    invoke("set_watermark", build="art", text="W" * 12)
    invoke("add_page", build="art")
    invoke("set_page_layout", build="art", page=2, orientation="portrait", error="LAYOUT_OVERFLOW")
    pages = invoke("extract_document", build="art")["pages"]
    assert [p["text"].strip() for p in pages] == ["W" * 12, "W" * 12]
    result = invoke("set_watermark", build="art", text="FINAL")
    assert result["page_ids"] == ["p1", "p2"]
    assert [p["text"].strip() for p in invoke("extract_document", build="art")["pages"]] == [
        "FINAL"
    ] * 2
