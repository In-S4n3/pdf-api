"""Tests for POST /compress endpoint."""

import io
from pathlib import Path

import pymupdf
import pytest

from app.services import pdf_tools
from app.services.pdf_tools import compress_pdf

ENCRYPTED_PDF = Path(__file__).parent / "fixtures" / "encrypted.pdf"


def _make_image_pdf() -> bytes:
    """Create a PDF with an embedded image for realistic compression testing."""
    doc = pymupdf.open()
    page = doc.new_page()
    # Create a large colored pixmap and insert as image
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 800, 600), 0)
    pix.set_rect(pix.irect, (200, 100, 50))  # fill with color (RGB, no alpha)
    img_bytes = pix.tobytes("png")
    page.insert_image(page.rect, stream=img_bytes)
    result = doc.tobytes()
    doc.close()
    return result


def test_compress_reduces_file_size(client):
    """Compressed output is smaller than input for image-heavy PDF."""
    pdf_bytes = _make_image_pdf()
    response = client.post(
        "/compress",
        files={"file": ("test.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert response.status_code == 200
    assert len(response.content) < len(pdf_bytes)


def test_compress_returns_valid_pdf(client):
    """Compressed output is a valid PDF."""
    pdf_bytes = _make_image_pdf()
    response = client.post(
        "/compress",
        files={"file": ("test.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert response.status_code == 200
    # Verify it opens as a valid PDF
    doc = pymupdf.open(stream=response.content, filetype="pdf")
    assert len(doc) >= 1
    doc.close()


def test_compress_refuses_a_file_it_cannot_shrink(client, sample_pdf):
    """sample.pdf came back 302 -> 608 bytes with a 200 and was sold as
    compressed. Not smaller -> 422 compress_no_gain, which TudoPDF shows as a
    friendly, non-billable outcome (decision 16)."""
    response = client.post(
        "/v2/compress",
        files={"file": ("text.pdf", io.BytesIO(sample_pdf), "application/pdf")},
        data={"options": "{}"},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "compress_no_gain"
    assert error["message"] == "Este PDF já está otimizado: não conseguimos reduzir mais o tamanho."


def test_compress_preserves_filename(client):
    """Compress endpoint includes the original filename in Content-Disposition."""
    response = client.post(
        "/compress",
        files={"file": ("my-doc.pdf", io.BytesIO(_make_image_pdf()), "application/pdf")},
    )
    assert response.status_code == 200
    assert "my-doc.pdf" in response.headers.get("content-disposition", "")


def test_compress_rejects_missing_file(client):
    """Compress endpoint returns 422 when no file is provided."""
    response = client.post("/compress")
    assert response.status_code == 422


def test_compress_rejects_encrypted_pdf(client):
    """Encrypted PDFs return 400 with a Portuguese message (v1 envelope)."""
    response = client.post(
        "/compress",
        files={
            "file": (
                "encrypted.pdf",
                io.BytesIO(ENCRYPTED_PDF.read_bytes()),
                "application/pdf",
            )
        },
    )
    assert response.status_code == 400
    assert "palavra-passe" in response.json()["error"]


def test_v2_compress_rejects_encrypted_pdf(client):
    """Encrypted PDFs return 400 + password_protected_pdf code (v2 envelope)."""
    response = client.post(
        "/v2/compress",
        files={
            "file": (
                "encrypted.pdf",
                io.BytesIO(ENCRYPTED_PDF.read_bytes()),
                "application/pdf",
            )
        },
        data={"options": "{}"},
        headers={"X-API-Key": "test-key"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "password_protected_pdf"
    assert "palavra-passe" in body["error"]["message"]


def _photo(width: int, height: int) -> bytes:
    """A smooth, colourful JPEG: compressible, but nothing like a flat colour."""
    from PIL import Image

    small = Image.effect_noise((16, 12), 90)
    channels = [small, small.rotate(180), small.transpose(Image.Transpose.FLIP_LEFT_RIGHT)]
    out = io.BytesIO()
    Image.merge("RGB", channels).resize((width, height), Image.Resampling.BICUBIC).save(
        out, "JPEG", quality=95
    )
    return out.getvalue()


def _pixel(page, x: int, y: int) -> tuple[int, ...]:
    return page.get_pixmap(alpha=False).pixel(x, y)


def test_compress_shrinks_an_image_shared_by_many_pages_only_once():
    """MuPDF's rewrite halved a repeated image again on every page: 1600 px wide
    on page 1, 13 px on page 8. A letterhead logo ended as four squares."""
    doc = pymupdf.open()
    photo, xref = _photo(3200, 2400), 0
    for _ in range(8):
        page = doc.new_page(width=600, height=450)  # 384 dpi
        source = {"xref": xref} if xref else {"stream": photo}
        xref = page.insert_image(page.rect, **source)

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    widths = {info["width"] for page in out for info in page.get_image_info()}
    assert widths == {1600}  # 192 dpi: another halving would land on 96
    assert len({img[0] for page in out for img in page.get_images()}) == 1


def test_compress_keeps_the_resolution_the_largest_placement_needs():
    """The same image as a thumbnail and full page: the full page decides."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=450)
    xref = page.insert_image((0, 0, 60, 45), stream=_photo(1000, 750))  # 1200 dpi
    page = doc.new_page(width=600, height=450)
    page.insert_image(page.rect, xref=xref)  # 120 dpi

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    assert out[1].get_image_info()[0]["width"] == 1000


def test_compress_keeps_gradients_used_as_a_fill_pattern():
    """The bars of a chart, filled with a shading pattern, vanished."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=450)
    page.insert_image((0, 225, 600, 450), stream=_photo(3200, 1200))
    pattern = doc.get_new_xref()
    doc.update_object(
        pattern,
        "<</Type/Pattern/PatternType 2/Shading<</ShadingType 2/ColorSpace/DeviceRGB"
        "/Coords[0 0 600 0]/Extend[true true]"
        "/Function<</FunctionType 2/Domain[0 1]/C0[1 0 0]/C1[0 0 1]/N 1>>>>>>",
    )
    resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
    doc.xref_set_key(resources, "Pattern", f"<</Bar {pattern} 0 R>>")
    contents = page.get_contents()[-1]
    doc.update_stream(
        contents, doc.xref_stream(contents) + b"\nq /Pattern cs /Bar scn 0 300 600 100 re f Q"
    )
    source = doc.tobytes()
    before = pymupdf.open(stream=source)[0]
    assert _pixel(before, 20, 100) != (255, 255, 255)  # the fixture does draw the bar

    after = pymupdf.open(stream=compress_pdf(source))[0]

    for x in (20, 300, 580):
        assert _pixel(after, x, 100) == _pixel(before, x, 100)


@pytest.mark.parametrize("decode", [None, "[1 0 1 0 1 0]"])
def test_compress_keeps_soft_masks_and_inverted_colours(decode):
    """The JPEG replaces the pixels only: transparency and tones look the same."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=450)
    mask = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 3200, 2400), 0)
    mask.set_rect(mask.irect, (255,))
    mask.set_rect(pymupdf.IRect(0, 0, 1600, 2400), (0,))  # left half transparent
    xref = page.insert_image(page.rect, stream=_photo(3200, 2400), mask=mask.tobytes("png"))
    if decode:
        doc.xref_set_key(xref, "Decode", decode)
    source = doc.tobytes()

    out = pymupdf.open(stream=compress_pdf(source))

    before, after = pymupdf.open(stream=source)[0], out[0]
    assert out[0].get_image_info()[0]["width"] < 3200
    assert _pixel(after, 100, 200) == (255, 255, 255)
    for point in ((350, 100), (450, 225), (550, 400)):
        pairs = zip(_pixel(before, *point), _pixel(after, *point), strict=True)
        assert all(abs(a - b) <= 6 for a, b in pairs)


def _bands(width: int, height: int, step: int, dark: int, light: int) -> pymupdf.Pixmap:
    """Vertical grey bands: averaged away as soon as the image loses resolution.

    Unless they are pure black and white, one row has a third tone: an image of
    two colours is left alone, and would pass these tests for that reason."""
    row = bytes(dark if x // step % 2 else light for x in range(width))
    last = row if (dark, light) == (0, 255) else bytes([130]) * width
    return pymupdf.Pixmap(pymupdf.csGRAY, width, height, row * (height - 1) + last, False)


def _thumbnail_doc():
    """Page 1 draws a 1000 px image as a thumbnail (1200 dpi); page 2 is blank.

    Beside it, a photo that does compress, so the file is never refused."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=600)
    xref = page.insert_image((0, 0, 60, 60), pixmap=_bands(1000, 1000, 4, 10, 250))
    page.insert_image((0, 150, 600, 600), stream=_photo(3200, 2400))
    return doc, xref, doc.new_page(width=600, height=600)


def _looks_the_same(source: bytes, page: int) -> bool:
    before, after = (
        pymupdf.open(stream=pdf)[page].get_pixmap(dpi=120) for pdf in (source, compress_pdf(source))
    )
    pairs = zip(before.samples, after.samples, strict=True)
    return sum(abs(a - b) for a, b in pairs) / len(before.samples) < 6


def test_compress_keeps_an_image_that_is_also_a_soft_mask():
    doc, xref, page = _thumbnail_doc()
    black = page.insert_image(page.rect, pixmap=_bands(1000, 1000, 500, 0, 40))
    doc.xref_set_key(black, "SMask", f"{xref} 0 R")
    assert _looks_the_same(doc.tobytes(), 1)


def test_compress_keeps_an_image_that_is_also_a_print_alternate():
    doc, xref, page = _thumbnail_doc()
    screen = page.insert_image(page.rect, stream=_photo(900, 900))
    alternate, alternates = doc.get_new_xref(), doc.get_new_xref()
    doc.update_object(alternate, f"<</Image {xref} 0 R/DefaultForPrinting true>>")
    doc.update_object(alternates, f"[{alternate} 0 R]")
    doc.xref_set_key(screen, "Alternates", f"{alternates} 0 R")

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    assert out[0].get_images()[0][2] == 1000


def test_compress_sees_the_size_an_image_has_inside_a_tiling_pattern():
    doc, xref, page = _thumbnail_doc()
    pattern = doc.get_new_xref()
    doc.update_object(
        pattern,
        "<</Type/Pattern/PatternType 1/PaintType 1/TilingType 1/BBox[0 0 600 600]"
        f"/XStep 600/YStep 600/Resources<</XObject<</Im {xref} 0 R>>>>>>",
    )
    doc.update_stream(pattern, b"q 600 0 0 600 0 0 cm /Im Do Q")
    doc.xref_set_key(page.xref, "Resources", f"<</Pattern<</P {pattern} 0 R>>>>")
    contents = doc.get_new_xref()
    doc.update_object(contents, "<<>>")
    doc.update_stream(contents, b"/Pattern cs /P scn 0 0 600 600 re f")
    page.set_contents(contents)
    source = doc.tobytes()
    assert not pymupdf.open(stream=source)[1].get_pixmap().is_unicolor  # it does draw
    assert _looks_the_same(source, 1)


def test_compress_sees_the_size_an_image_has_inside_an_annotation():
    doc, xref, page = _thumbnail_doc()
    page.add_stamp_annot(page.rect, stamp=_bands(1000, 1000, 500, 0, 40).tobytes("png"))
    form = int(doc.xref_get_key(next(page.annots()).xref, "AP/N")[1].split()[0])
    inner = doc.xref_object(form)
    images = [x for x in range(1, doc.xref_length()) if doc.xref_is_image(x)]
    old = next(x for x in images if x != xref and f"{x} 0 R" in inner)
    doc.xref_copy(xref, old)
    doc.update_object(form, inner.replace(f"{old} 0 R", f"{xref} 0 R"), page=page)
    source = doc.tobytes()
    assert _looks_the_same(source, 1)


@pytest.mark.parametrize("crop", [None, (270, 270, 330, 330)])
def test_compress_does_not_judge_a_hidden_image_by_another_ones_thumbnail(crop):
    """In a layer switched off, the page lists the image and draws nothing.

    Nor by the page: a crop makes the page smaller than what the layer draws."""
    doc, _, page = _thumbnail_doc()
    layer = doc.add_ocg("Plans", on=False)
    page.insert_image(page.rect, pixmap=_bands(1000, 1000, 4, 20, 240), oc=layer)
    if crop:
        page.set_cropbox(pymupdf.Rect(crop))
    source = doc.tobytes()
    assert not pymupdf.open(stream=source)[1].get_image_info()

    out = pymupdf.open(stream=compress_pdf(source))

    assert out[1].get_images()[0][2] == 1000


def test_compress_sees_the_size_an_image_has_in_a_layer_switched_off():
    """The same image twice on one page: a thumbnail in view, and full page in
    a layer that is off. Any reader can switch it on."""
    doc, _, page = _thumbnail_doc()
    art = pymupdf.open()
    sheet = art.new_page(width=600, height=600)
    sheet.insert_image(sheet.rect, pixmap=_bands(1000, 1000, 4, 20, 240))
    page.show_pdf_page(pymupdf.Rect(0, 0, 60, 60), art)
    page.show_pdf_page(page.rect, art, oc=doc.add_ocg("Plans", on=False))
    source = doc.tobytes()
    before = pymupdf.open(stream=source)[1]
    assert len(before.get_images()) == len(before.get_image_info()) == 1  # shared, one in view

    out = pymupdf.open(stream=compress_pdf(source))

    assert out[1].get_images()[0][2] == 1000


def test_compress_does_not_judge_an_image_no_page_asks_for():
    """The page lists it, but a glyph draws it, which MuPDF does not report."""
    doc, _, page = _thumbnail_doc()
    xref = page.insert_image(page.rect, pixmap=_bands(1000, 1000, 4, 20, 240))
    name = page.get_images()[0][7]
    font, glyph = doc.get_new_xref(), doc.get_new_xref()
    doc.update_object(glyph, "<<>>")
    doc.update_stream(glyph, b"1000 0 d0 1000 0 0 1000 0 0 cm /%s Do" % name.encode())
    images = f"/XObject<</{name} {xref} 0 R>>"
    doc.update_object(
        font,
        "<</Type/Font/Subtype/Type3/FontBBox[0 0 1000 1000]/FontMatrix[.001 0 0 .001 0 0]"
        f"/CharProcs<</a {glyph} 0 R>>/Encoding<</Differences[97/a]>>/FirstChar 97/LastChar 97"
        f"/Widths[1000]/Resources<<{images}>>>>",
    )
    doc.xref_set_key(page.xref, "Resources", f"<<{images}/Font<</F {font} 0 R>>>>")
    doc.update_stream(page.get_contents()[0], b"BT /F 600 Tf (a) Tj ET")
    source = doc.tobytes()
    assert not pymupdf.open(stream=source)[1].get_pixmap().is_unicolor  # it does draw
    assert _looks_the_same(source, 1)


def test_compress_still_shrinks_images_that_every_page_lists():
    """Some programs give all pages one shared list; each page draws its own image."""
    doc = pymupdf.open()
    xrefs = [
        doc.new_page(width=600, height=450).insert_image(
            (0, 0, 600, 450), stream=_photo(width, 2400)
        )
        for width in (3200, 3000)
    ]
    shared = "<</XObject<</Im0 {} 0 R/Im1 {} 0 R>>>>".format(*xrefs)
    for number, page in enumerate(doc):
        doc.xref_set_key(page.xref, "Resources", shared)
        doc.update_stream(page.get_contents()[0], b"q 600 0 0 450 0 0 cm /Im%d Do Q" % number)
    source = doc.tobytes()
    assert [len(page.get_image_info()) for page in pymupdf.open(stream=source)] == [1, 1]

    out = pymupdf.open(stream=compress_pdf(source))

    assert {img[2] for page in out for img in page.get_images()} == {1500, 1600}


@pytest.mark.parametrize("colorspace", [pymupdf.csGRAY, pymupdf.csRGB, pymupdf.csCMYK])
def test_compress_leaves_black_and_white_alone_at_any_bit_depth(colorspace):
    """A scan stored in 8 bits: halved, its fine strokes turn to grey."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=600)
    scan = _bands(1000, 1000, 1, 0, 255)
    if colorspace.n == 4:  # black ink only
        ink = b"".join(bytes((0, 0, 0, 255 - grey)) for grey in scan.samples)
        scan = pymupdf.Pixmap(colorspace, 1000, 1000, ink, False)
    else:
        scan = pymupdf.Pixmap(colorspace, scan)
    xref = page.insert_image((0, 0, 240, 240), pixmap=scan)  # 300 dpi
    doc.update_stream(xref, scan.samples, compress=False)  # so the JPEG is smaller
    for key, value in {"BitsPerComponent": "8", "DecodeParms": "null", "Decode": "null"}.items():
        doc.xref_set_key(xref, key, value)  # insert_image stores a black and white grey as 1 bit
    before = pymupdf.Pixmap(doc, xref).samples
    assert len(set(before)) == 2
    page.insert_image((0, 240, 480, 600), stream=_photo(3200, 2400))

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    kept = next(img for img in out[0].get_images() if img[2] == 1000)
    assert pymupdf.Pixmap(out, kept[0]).samples == before


def test_compress_leaves_a_one_bit_scan_alone_when_its_depth_is_a_reference():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=600)
    page.insert_image((0, 240, 480, 600), stream=_photo(3200, 2400))
    xref = page.insert_image((0, 0, 240, 240), pixmap=_bands(1000, 1000, 1, 0, 255))
    doc.update_stream(xref, b"\x55" * (125 * 1000), compress=False)
    depth = doc.get_new_xref()
    doc.update_object(depth, "1")
    doc.xref_set_key(xref, "BitsPerComponent", f"{depth} 0 R")

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    assert any(img[2] == 1000 and img[4] == 1 for img in out[0].get_images())


def test_compress_accepts_a_file_with_a_gap_in_its_object_table():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=450)
    page.insert_image(page.rect, stream=_photo(3200, 2400))
    gap = doc.get_new_xref()
    doc.update_object(gap, "<</Unused true>>")
    doc.update_object(doc.get_new_xref(), "<</Unused true>>")
    source = doc.tobytes()
    # Two sections instead of one: the table jumps over the number.
    head, table = source.split(b"xref\n0 ", 1)
    count, rest = table.split(b"\n", 1)
    entries, trailer = rest[: 20 * int(count)], rest[20 * int(count) :]
    before, after = entries[: 20 * gap], entries[20 * (gap + 1) :]
    sections = b"xref\n0 %d\n%s%d %d\n%s"
    source = head + sections % (gap, before, gap + 1, len(after) // 20, after) + trailer
    with pytest.raises(Exception, match="cannot find object"):
        pymupdf.open(stream=source).xref_object(gap)

    assert len(compress_pdf(source)) < len(source)


def test_compress_keeps_the_pages_and_restrictions_of_a_layered_file():
    """Reading the layers dropped the file's key before the last save: 200, no page readable."""
    doc, _, page = _thumbnail_doc()
    page.insert_text((50, 100), "Planta", oc=doc.add_ocg("Plans", on=False))
    source = doc.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="dono", permissions=pymupdf.PDF_PERM_PRINT
    )

    out = pymupdf.open(stream=compress_pdf(source))

    assert out.page_count == 2
    assert out[0].get_image_info()
    assert out.metadata["encryption"] == "Standard V5 R6 256-bit AES"
    assert out.permissions == pymupdf.open(stream=source).permissions


def test_compress_accepts_a_page_whose_content_is_missing():
    doc, _, page = _thumbnail_doc()
    doc.xref_set_key(page.xref, "Contents", f"{doc.xref_length() + 50} 0 R")
    source = doc.tobytes()
    with pytest.raises(Exception, match="not a stream"):
        pymupdf.open(stream=source)[1].read_contents()

    assert pymupdf.open(stream=compress_pdf(source)).page_count == 2


def test_compress_keeps_every_resolution_when_the_layers_cannot_be_read(monkeypatch):
    """A damaged file may open and save, yet not survive the copy that shows its layers."""
    doc, _, page = _thumbnail_doc()
    page.insert_text((50, 100), "Planta", oc=doc.add_ocg("Plans", on=False))
    monkeypatch.setattr(pdf_tools, "_with_every_layer_on", lambda _doc: 1 / 0)

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    assert {img[2] for img in out[0].get_images()} == {1000, 3200}


def test_compress_leaves_alone_an_image_that_only_a_layer_switched_off_draws():
    """Nobody sees it after compressing: fine hatching turned to grey, and a black
    ink meant to overprint became an opaque RGB picture."""
    doc, _, page = _thumbnail_doc()
    hatching = _bands(1000, 1000, 2, 20, 240)
    layer = doc.add_ocg("Plans", on=False)
    xref = page.insert_image((0, 0, 120, 120), pixmap=hatching, oc=layer)
    doc.xref_set_key(
        xref,
        "ColorSpace",
        "[/Separation/Black/DeviceCMYK<</FunctionType 2/Domain[0 1]/C0[0 0 0 0]/C1[0 0 0 1]/N 1>>]",
    )
    doc.update_stream(xref, hatching.samples, compress=False)  # so a JPEG would be smaller

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    kept = out[1].get_images()[0]
    assert kept[2:4] == (1000, 1000)
    assert kept[5] == "Separation"
    assert out.xref_stream(kept[0]) == hatching.samples


_TO_CMYK = "/DeviceCMYK<</FunctionType 2/Domain[0 1]/C0[0 0 0 0]/C1[0 0 0 1]/N 1>>]"


@pytest.mark.parametrize(
    "ink",
    [
        "[/Separation/Preto" + _TO_CMYK,
        "[/DeviceN[/Preto]" + _TO_CMYK,
        f"[/Indexed[/Separation/Preto{_TO_CMYK} 255<{bytes(range(256)).hex()}>]",
    ],
)
def test_compress_leaves_images_in_a_spot_ink_alone(ink):
    """Overprinted in a print file, the ink lets the page show through; an RGB picture does not."""
    doc, _, page = _thumbnail_doc()
    samples = _bands(1000, 1000, 4, 20, 240).samples
    xref = page.insert_image(page.rect, pixmap=_bands(1000, 1000, 4, 20, 240))
    doc.xref_set_key(xref, "ColorSpace", ink)
    doc.update_stream(xref, samples, compress=False)  # so a JPEG would be smaller

    out = pymupdf.open(stream=compress_pdf(doc.tobytes()))

    assert out.xref_stream(out[1].get_images()[0][0]) == samples
