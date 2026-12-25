"""Tests for POST /compress endpoint."""

import io
from pathlib import Path

import pymupdf
import pytest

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
