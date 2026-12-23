# tests/test_pdf_repair.py
import io
import re
import time
import zlib
from pathlib import Path

import pikepdf
import pymupdf
import pytest

import app.services.pdf_tools as pdf_tools  # for monkeypatching repair timeouts
from app.api_errors import ApiError
from app.services.pdf_tools import PASSWORD_PROTECTED_MESSAGE, repair_pdf

REPAIR = Path(__file__).parent / "fixtures" / "repair"
FIX = Path(__file__).parent / "fixtures"


def _b(p: Path) -> bytes:
    return p.read_bytes()


def test_healthy_pdf_is_already_healthy():
    out, headers = repair_pdf(_b(REPAIR / "healthy.pdf"))
    assert headers["X-Repair-Status"] == "already-healthy"
    assert headers["X-Repair-Method"] == "pikepdf"
    assert out[:5] == b"%PDF-"


def test_broken_xref_is_repaired():
    out, headers = repair_pdf(_b(REPAIR / "broken_xref.pdf"))
    assert headers["X-Repair-Status"] == "repaired"
    assert headers["X-Repair-Pages"] == "3/3"


def test_non_pdf_bytes_rejected():
    with pytest.raises(ApiError) as e:
        repair_pdf(b"this is not a pdf at all")
    assert e.value.status_code == 400
    assert e.value.code == "invalid_pdf"


def test_encrypted_pdf_steers_to_unlock():
    with pytest.raises(ApiError) as e:
        repair_pdf(_b(FIX / "encrypted.pdf"))
    assert e.value.status_code == 400
    assert e.value.code == "password_protected_pdf"
    # ENGINE-22 (P3): the same sentence the other nine tools use.
    assert e.value.message == PASSWORD_PROTECTED_MESSAGE


def test_truncated_escalates_to_ghostscript():
    # truncated.pdf: pikepdf opens it but its save() output stays dirty ->
    # repair_pdf escalates to Ghostscript, which re-interprets it (lossy).
    out, headers = repair_pdf(_b(REPAIR / "truncated.pdf"))
    assert headers["X-Repair-Status"] == "reinterpreted-lossy"
    assert headers["X-Repair-Method"] == "ghostscript"
    assert headers["X-Repair-Pages"] == "3/3"   # was "3" — M4: k/baseline when baseline known
    assert out[:5] == b"%PDF-"


def test_a_stray_form_field_does_not_send_the_file_to_ghostscript():
    """pikepdf 10.18's check_pdf_syntax also reports a field missing from /AcroForm
    /Fields: an intact file was reinterpreted, and its form was gone."""
    pdf = pikepdf.new()
    page = pdf.add_blank_page().obj
    page.Annots = pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Tx,
        T=pikepdf.String("Nome"), Rect=pikepdf.Array([10, 10, 90, 30])))])
    pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([]))
    buf = io.BytesIO()
    pdf.save(buf)
    out, headers = repair_pdf(buf.getvalue())
    assert headers["X-Repair-Status"] == "already-healthy"
    with pikepdf.open(io.BytesIO(out)) as repaired:
        assert str(repaired.pages[0].obj.Annots[0].T) == "Nome"


def test_an_unreadable_compressed_image_is_not_already_healthy():
    pdf = pikepdf.new()
    page = pdf.add_blank_page().obj
    image = pdf.make_stream(b"")
    image.write(b"\x78\x9c not deflate data", filter=pikepdf.Name.FlateDecode)
    image.Type, image.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
    image.Width = image.Height = image.BitsPerComponent = 8
    image.ColorSpace = pikepdf.Name.DeviceGray
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=image))
    page.Contents = pdf.make_stream(b"q 90 0 0 90 0 0 cm /Im Do Q")
    buf = io.BytesIO()
    pdf.save(buf)
    _, headers = repair_pdf(buf.getvalue())
    assert headers["X-Repair-Status"] == "reinterpreted-lossy"
    assert headers["X-Repair-Warnings"] == "true"


def _page_with_image(data: bytes, image_filter) -> bytes:
    pdf = pikepdf.new()
    page = pdf.add_blank_page().obj
    image = pdf.make_stream(b"")
    image.write(data, filter=image_filter)
    image.Type, image.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
    image.Width = image.Height = 8
    image.BitsPerComponent = 1
    image.ColorSpace = pikepdf.Name.DeviceGray
    page.Resources = pikepdf.Dictionary(
        ExtGState=pikepdf.Dictionary(G=pdf.make_indirect(pikepdf.Dictionary(CA=1))),
        XObject=pikepdf.Dictionary(Im=image))
    page.Contents = pdf.make_stream(b"q 90 0 0 90 0 0 cm /Im Do Q")
    buf = io.BytesIO()
    pdf.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    return buf.getvalue()


@pytest.mark.parametrize("damaged", [False, True])
def test_a_jbig2_image_needs_no_decoder(damaged):
    """pikepdf 10.18 asks for jbig2dec when it decodes every stream; without it the worker
    ended, and an intact scan was "unrecoverable"."""
    content = _page_with_image(b"\x00" * 30, pikepdf.Name.JBIG2Decode)
    if damaged:
        content = content[: content.rfind(b"startxref")] + b"startxref\n7\n%%EOF\n"
    out, headers = repair_pdf(content)
    assert headers["X-Repair-Status"] == ("repaired" if damaged else "already-healthy")
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert pdf.pages[0].Resources.XObject.Im.read_raw_bytes() == b"\x00" * 30


def test_a_bad_byte_in_the_resources_does_not_cost_the_page_its_image():
    content = _page_with_image(b"\x00" * 8, None)
    content, changed = re.subn(rb"(/G \d+) 0 R", b"\\1 \x1e R", content)
    assert changed == 1
    with pikepdf.open(io.BytesIO(repair_pdf(content)[0])) as pdf:
        assert "/Im" in pdf.pages[0].Resources.XObject


def test_blank_pages_out_of_a_file_that_declares_more_are_no_repair():
    with pymupdf.open() as doc:
        doc.new_page()
        blank = doc.tobytes()
    assert pdf_tools._repair_with_ghostscript(blank, 1)[1]["X-Repair-Pages"] == "1/1"
    with pytest.raises(ApiError) as exc:
        pdf_tools._repair_with_ghostscript(blank, 3)
    assert exc.value.code == "unrecoverable_pdf"


@pytest.mark.parametrize("content", [
    b"q 90 0 0 90 0 0 cm BI /W 8 /H 8 /BPC 1 /CS /G ID \x00\x00\x00\x00\x00\x00\x00\x00 EI Q",
    b"/S sh",
])
def test_an_inline_image_or_a_shading_is_no_blank_page(content):
    pdf = pikepdf.new()
    page = pdf.add_blank_page().obj
    page.Contents = pdf.make_stream(content)
    page.Resources = pikepdf.Dictionary(Shading=pikepdf.Dictionary(S=pikepdf.Dictionary(
        ShadingType=2, ColorSpace=pikepdf.Name.DeviceGray, Coords=[0, 0, 90, 90],
        Extend=[True, True],
        Function=pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], C0=[0], C1=[0.5], N=1))))
    buf = io.BytesIO()
    pdf.save(buf)
    _, headers = pdf_tools._repair_with_ghostscript(buf.getvalue(), 3)
    assert headers["X-Repair-Pages"] == "1/3"


def test_decompression_bomb_is_contained(monkeypatch):
    # The bomb decompresses to ~60MB. It is now expanded inside the Tier-1
    # subprocess worker, which is killed by REPAIR_WORKER_TIMEOUT (or, on Linux,
    # the RLIMIT_AS memory cap) before it can touch the API worker's memory.
    monkeypatch.setattr(pdf_tools, "REPAIR_WORKER_TIMEOUT", 3)
    with pytest.raises(ApiError) as e:
        repair_pdf(_b(REPAIR / "bomb.pdf"))
    assert e.value.status_code == 422
    assert e.value.code in {"repair_timeout", "repair_oom", "repair_too_large", "unrecoverable_pdf"}


def _big_bomb(decoded_mb: int) -> bytes:
    huge = b"0 0 m\n" * (decoded_mb * 1024 * 1024 // 6)
    comp = zlib.compress(huge)
    return (
        b"%PDF-1.5\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R>>endobj\n"
        b"4 0 obj<</Length " + str(len(comp)).encode() + b"/Filter/FlateDecode>>stream\n"
        + comp + b"\nendstream endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    )


def test_big_bomb_is_contained_in_subprocess_fast(monkeypatch):
    # 400MB decoded: in-process Tier-1 would run ~140s; the killable worker is
    # cut off at the short timeout. Fast 422 == the expansion happened in the
    # subprocess, not the API worker (the C1 fix).
    monkeypatch.setattr(pdf_tools, "REPAIR_WORKER_TIMEOUT", 3)
    t0 = time.time()
    with pytest.raises(ApiError) as e:
        repair_pdf(_big_bomb(400))
    elapsed = time.time() - t0
    assert e.value.status_code == 422
    assert elapsed < 12, f"took {elapsed:.1f}s — bomb was NOT contained in a killable subprocess"


def test_endpoint_repairs_and_sets_headers(client):
    resp = client.post(
        "/v2/pdf-repair",
        files={
            "file": (
                "broken.pdf",
                io.BytesIO((REPAIR / "broken_xref.pdf").read_bytes()),
                "application/pdf",
            )
        },
    )
    assert resp.status_code == 200
    assert resp.headers["X-Repair-Status"] == "repaired"
    assert resp.headers["X-Repair-Method"] == "pikepdf"
    assert resp.content[:5] == b"%PDF-"


def test_endpoint_encrypted_returns_400(client):
    resp = client.post(
        "/v2/pdf-repair",
        files={
            "file": (
                "enc.pdf",
                io.BytesIO((FIX / "encrypted.pdf").read_bytes()),
                "application/pdf",
            )
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "password_protected_pdf"
