import hashlib
import json

import pypdfium2 as pdfium
import pytest
from PIL import Image

from agentpdf.journal import name


def test_place_and_preserve_source(root, invoke, picture, cli):
    data = (root / picture).read_bytes()
    invoke("new_document", build="album", paper="Letter", page_count=2)
    request = {"build": "album", "page": 2, "path": picture, "anchor": "right", "width_pt": 120}
    result = cli("place_image", "-", stdin=json.dumps(request).encode())
    assert result["element_ids"] == ["e1"] and result["page_ids"] == ["p2"]
    saved = root / name("album") / "event-0002" / "asset.bin"
    assert saved.read_bytes() == (root / picture).read_bytes() == data
    (root / picture).unlink()
    invoke("add_text", build="album", page=1, text="Album")
    invoke("reorder_pages", build="album", pages=[2, 1])
    page = invoke("describe_document", build="album", page=1)["sheet"]
    image = page["elements"][0]
    assert page["id"] == "p2" and image["id"] == "e1"
    assert image["asset"] == {"snapshot": 2, "sha256": hashlib.sha256(data).hexdigest()}
    assert image["bounds"] == {
        "left_pt": 420,
        "top_pt": 72,
        "width_pt": 120,
        "height_pt": 45,
        "pixel_width": 240,
        "pixel_height": 90,
    }
    invoke(
        "edit_text",
        build="album",
        page=1,
        element_id="e1",
        text="Wrong",
        error="WRONG_ELEMENT_TYPE",
    )
    saved.write_bytes(b"changed")
    invoke("add_page", build="album", error="INVALID_BUILD")
    assert invoke("describe_document", build="album")["revision"] == 4


@pytest.mark.parametrize(
    "settings, code",
    [
        ({"width_pt": 1200}, "LAYOUT_OVERFLOW"),
        ({"top_pt": 800}, "LAYOUT_OVERFLOW"),
        ({"left_pt": 71}, "LAYOUT_OVERFLOW"),
        ({"keep_aspect": False}, "INVALID_ARGUMENT"),
        ({"opacity": 1.5}, "INVALID_ARGUMENT"),
        ({"anchor": "center", "left_pt": 80}, "INVALID_ARGUMENT"),
        ({"path": "../outside.png"}, "UNSAFE_PATH"),
        ({"path": "https://example.org/test.png"}, "UNSAFE_PATH"),
        ({"path": "invalid.jpg"}, "INVALID_IMAGE"),
    ],
)
def test_reject_invalid_placement_before_publishing(root, invoke, picture, settings, code):
    invoke("new_document", build="album")
    (root / "invalid.jpg").write_bytes(b"invalid image")
    invoke("place_image", build="album", page=1, error=code, **{"path": picture, **settings})
    assert not list((root / name("album")).rglob("asset.bin"))
    assert invoke("describe_document", build="album")["revision"] == 1


def test_contain_and_stretch_jpeg(root, invoke):
    Image.new("RGB", (180, 90), "red").save(root / "sample.jpg")
    invoke("new_document", build="album", paper="Letter", heading="An album")
    request = dict(build="album", page=1, path="sample.jpg", width_pt=120, height_pt=50)
    invoke("place_image", **request, anchor="center")
    invoke("place_image", **request, keep_aspect=False, left_pt=100, top_pt=400, opacity=0.5)
    _, first, second = invoke("describe_document", build="album")["sheet"]["elements"]
    assert first["bounds"]["width_pt"] == 100 and first["bounds"]["left_pt"] == 256
    assert first["bounds"]["top_pt"] > 100
    assert second["bounds"]["width_pt"] == 120 and second["bounds"]["left_pt"] == 100
    assert second["bounds"]["height_pt"] == 50 and second["bounds"]["top_pt"] == 400


def test_translucent_png_over_solid_pixels(root, invoke):
    Image.new("RGB", (120, 60), "blue").save(root / "base.png")
    with Image.new("RGBA", (120, 60), "red") as top:
        top.paste((255, 0, 0, 0), (0, 0, 40, 60))
        top.paste((255, 0, 0, 128), (40, 0, 80, 60))
        top.save(root / "top.png")
    invoke("new_document", build="layers", paper="Letter")
    spec = {"page": 1, "build": "layers", "width_pt": 120, "left_pt": 100, "top_pt": 200}
    invoke("place_image", **spec, path="base.png")
    invoke("place_image", **spec, path="top.png", opacity=0.5)
    invoke("export_document", build="layers", output="layers.pdf")
    with pdfium.PdfDocument(root / "layers.pdf") as pdf:
        page = pdf[0]
        bitmap = page.render(scale=1)
        image = bitmap.to_pil().convert("RGB")
        assert image.getpixel((120, 230)) == (0, 0, 255)
        assert image.getpixel((160, 230)) == pytest.approx((64, 0, 191), abs=2)
        assert image.getpixel((200, 230)) == pytest.approx((128, 0, 127), abs=2)
        assert image.getpixel((230, 230)) == (255, 255, 255)
        bitmap.close()
        page.close()


def test_cumulative_image_limit_retains_prior_revision(root, invoke, picture, monkeypatch):
    monkeypatch.setattr("agentpdf.scene.MAX_PIXELS", 240 * 90)
    invoke("new_document", build="limited")
    invoke("place_image", build="limited", page=1, path=picture)
    invoke("place_image", build="limited", page=1, path=picture, error="IMAGE_LIMIT")
    assert len(list((root / name("limited")).rglob("asset.bin"))) == 1
    assert invoke("describe_document", build="limited")["revision"] == 2


def test_rotated_extents_and_restoring_anchor(root, invoke, picture):
    invoke("new_document", build="album", paper="Letter", heading="Album")
    invoke(
        "place_image", build="album", page=1, path=picture, width_pt=240, left_pt=100, top_pt=200
    )
    spec = dict(build="album", page=1, element_id="e2")
    (root / picture).unlink()
    change = invoke("edit_image", **spec, rotation_deg=-90, width_pt=160, anchor="right")
    assert change["element_ids"] == ["e2"]
    item = invoke("describe_document", build="album")["sheet"]["elements"][1]
    assert item["rotation_deg"] == 270 and item["left_pt"] is None
    assert item["asset"]["snapshot"] == 2
    assert item["bounds"] == dict(
        left_pt=480, top_pt=200, width_pt=60, height_pt=160, pixel_width=240, pixel_height=90
    )
    invoke("edit_image", **spec, left_pt=110, top_pt=140, rotation_deg=45)
    item = invoke("describe_document", build="album")["sheet"]["elements"][1]
    assert item["bounds"]["left_pt"] == 110 and item["bounds"]["top_pt"] == 140
    assert item["bounds"]["width_pt"] == pytest.approx(220 / 2**0.5)
    assert item["bounds"]["height_pt"] == pytest.approx(220 / 2**0.5)
    assert len(list((root / name("album")).rglob("asset.bin"))) == 1


def test_failed_image_edit_preserves_export_and_identity(root, invoke, picture):
    invoke("new_document", build="album", paper="Letter", heading="Album")
    invoke("place_image", build="album", page=1, path=picture, top_pt=600, width_pt=220)
    invoke("export_document", build="album", output="before.pdf")
    spec = dict(build="album", page=1, element_id="e2")
    invoke("edit_image", **spec, rotation_deg=90, error="LAYOUT_OVERFLOW")
    invoke("edit_image", **spec, rotation_deg=361, error="INVALID_ARGUMENT")
    invoke("edit_image", **spec, anchor="right", left_pt=110, error="INVALID_ARGUMENT")
    invoke("edit_image", **spec, rotation_deg=360, error="NO_CHANGE")
    invoke("edit_image", **spec, opacity=0, error="INVALID_ARGUMENT")
    invoke("edit_image", **spec, expected_revision=1, anchor="center", error="STALE_REVISION")
    invoke(
        "edit_image",
        build="album",
        page=1,
        element_id="e1",
        opacity=0.5,
        error="WRONG_ELEMENT_TYPE",
    )
    result = invoke("export_document", build="album", output="after.pdf")
    assert result["revision"] == 2
    assert (root / "before.pdf").read_bytes() == (root / "after.pdf").read_bytes()


def test_clips_rotate_with_artwork_and_restore_exactly(root, invoke):
    with Image.new("RGB", (200, 100), "red") as image:
        image.save(root / "wide.png")
    invoke("new_document", build="crop")
    invoke(
        "place_image", build="crop", page=1, path="wide.png", width_pt=200, left_pt=100, top_pt=100
    )
    spec = dict(build="crop", page=1, element_id="e1")
    invoke("edit_image", **spec, rotation_deg=90)
    invoke("export_document", build="crop", output="full.pdf")
    (root / "wide.png").unlink()
    for shape in ("rectangle", "circle"):
        invoke("clip_image", **spec, shape=shape, inset_pt=10, left_inset_pt=20)
        output = shape + ".pdf"
        invoke("export_document", build="crop", output=output)
        with pdfium.PdfDocument(root / output) as doc:
            page = doc[0]
            bitmap = page.render()
            rendered = bitmap.to_pil().convert("RGB")
            assert rendered.getpixel((150, 205)) == (255, 0, 0)
            assert rendered.getpixel((150, 115)) == (255, 255, 255)
            assert rendered.getpixel((150, 125)) == (
                (255, 0, 0) if shape == "rectangle" else (255, 255, 255)
            )
            assert rendered.getpixel((185, 240)) == (
                (255, 0, 0) if shape == "rectangle" else (255, 255, 255)
            )
            bitmap.close()
            page.close()
    invoke("clip_image", **spec, shape="none")
    invoke("export_document", build="crop", output="restored.pdf")
    assert (root / "restored.pdf").read_bytes() == (root / "full.pdf").read_bytes()


def test_invalid_clip_keeps_last_successful_revision(invoke, picture):
    invoke("new_document", build="crop", heading="Logo")
    invoke("place_image", build="crop", page=1, path=picture, width_pt=240)
    spec = dict(build="crop", page=1, element_id="e2")
    invoke("clip_image", **spec, shape="circle", inset_pt=8)
    invoke("clip_image", **spec, shape="rectangle", inset_pt=45, error="INVALID_ARGUMENT")
    invoke("clip_image", **spec, shape="circle", top_inset_pt=-1, error="INVALID_ARGUMENT")
    invoke("clip_image", **spec, shape="none", inset_pt=1, error="INVALID_ARGUMENT")
    invoke("clip_image", **spec, shape="oval", error="INVALID_ARGUMENT")
    invoke("clip_image", **spec, shape="circle", inset_pt=8, error="NO_CHANGE")
    invoke(
        "clip_image",
        build="crop",
        page=1,
        element_id="e1",
        shape="circle",
        error="WRONG_ELEMENT_TYPE",
    )
    invoke("edit_image", **spec, width_pt=40, error="INVALID_ARGUMENT")
    result = invoke("describe_document", build="crop")
    assert result["revision"] == 3
    assert result["sheet"]["elements"][1]["clip"]["shape"] == "circle"


@pytest.mark.parametrize("fit", ["contain", "stretch"])
def test_replacement_keeps_rotated_clipped_frame_and_uses_private_source(root, invoke, fit):
    for path, size, color in [("old.png", (100, 100), "red"), ("new.png", (200, 100), "blue")]:
        with Image.new("RGB", size, color) as image:
            image.save(root / path)
    invoke("new_document", build="album", paper="Letter")
    invoke(
        "place_image", build="album", page=1, path="old.png", width_pt=100, top_pt=100, left_pt=100
    )
    spec = dict(build="album", page=1, element_id="e1")
    invoke("clip_image", **spec, shape="circle")
    invoke("edit_image", **spec, rotation_deg=90, opacity=0.5)
    invoke("export_document", build="album", output="before.pdf")
    before = (root / "before.pdf").read_bytes()
    invoke("replace_image", **spec, path="old.png", error="NO_CHANGE")
    invoke("replace_image", **spec, path="../bad.png", error="UNSAFE_PATH")
    (root / "bad.png").write_bytes(b"bad format")
    invoke("replace_image", **spec, path="bad.png", error="INVALID_IMAGE")
    assert invoke("describe_document", build="album")["revision"] == 4
    invoke("replace_image", **spec, path="new.png", fit=fit)
    (root / "new.png").unlink()
    invoke("add_page", build="album")
    info = invoke("describe_document", build="album")["sheet"]["elements"][0]
    assert info["id"] == "e1" and info["rotation_deg"] == 90
    assert info["bounds"]["width_pt"] == info["bounds"]["height_pt"] == 100
    assert info["clip"]["shape"] == "circle" and info["opacity"] == 0.5
    invoke("export_document", build="album", output="after.pdf")
    with pdfium.PdfDocument(root / "after.pdf") as pdf:
        page = pdf[0]
        bitmap = page.render()
        rendered = bitmap.to_pil().convert("RGB")
        assert rendered.getpixel((105, 105)) == (255, 255, 255)
        assert rendered.getpixel((150, 150)) == pytest.approx((127, 127, 255), abs=2)
        expected = (255, 255, 255) if fit == "contain" else (127, 127, 255)
        assert rendered.getpixel((110, 150)) == pytest.approx(expected, abs=2)
        bitmap.close()
        page.close()
    assert before == (root / "before.pdf").read_bytes()
    assert len(list((root / name("album")).rglob("asset.bin"))) == 2
