"""Tests for the v2 HTTP contract."""

import io
import json

import pymupdf
import pytest
from PIL import Image

import app.router_v2 as router_v2


def _make_pdf_with_text_field(field_name: str) -> bytes:
    """Create a PDF with a single text field for v2 form tests."""
    doc = pymupdf.open()
    page = doc.new_page()
    widget = pymupdf.Widget()
    widget.field_name = field_name
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.rect = pymupdf.Rect(72, 72, 300, 100)
    page.add_widget(widget)
    result = doc.tobytes()
    doc.close()
    return result


def _minimal_jpeg() -> bytes:
    """Create a small JPEG image for conversion tests."""
    buf = io.BytesIO()
    image = Image.new("RGB", (10, 10), color=(255, 0, 0))
    image.save(buf, format="JPEG")
    return buf.getvalue()


def test_v2_echo_returns_request_id_header(client, sample_pdf):
    """Successful v2 responses include a request id header."""
    response = client.post(
        "/v2/echo",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
    )
    assert response.status_code == 200
    assert response.headers["x-request-id"]
    assert response.content == sample_pdf


def test_v2_invalid_options_returns_structured_error(client, sample_pdf):
    """Malformed JSON options produce the new structured error envelope."""
    response = client.post(
        "/v2/ocr",
        files={"file": ("test.pdf", io.BytesIO(sample_pdf), "application/pdf")},
        data={"options": "{"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "invalid_options"
    assert body["error"]["message"] == "As opções têm de ser JSON válido."
    assert body["error"]["requestId"] == response.headers["x-request-id"]


def test_v2_missing_file_returns_structured_validation_error(client):
    """FastAPI validation errors should use the v2 envelope."""
    response = client.post("/v2/echo")
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_request"
    assert body["error"]["message"] == "O pedido não passou a validação."
    assert isinstance(body["error"]["details"], list)


def test_v2_pdfa_returns_unicode_filename_without_header_failure(
    client, monkeypatch, sample_pdf
):
    """A successful conversion must not become a 500 for decomposed accents."""
    monkeypatch.setattr(router_v2, "convert_pdf_to_pdfa", lambda content, _: content)

    response = client.post(
        "/v2/pdfa",
        files={
            "file": (
                "relato\u0303rio-conversac\u0327a\u0303o.pdf",
                io.BytesIO(sample_pdf),
                "application/pdf",
            )
        },
        data={"options": json.dumps({"conformance": "pdfa-2b"})},
    )

    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert 'filename="relatorio-conversacao.pdf"' in disposition
    assert "filename*=UTF-8''" in disposition


def test_v2_unhandled_error_keeps_safe_envelope_and_request_id(
    client, monkeypatch, sample_pdf
):
    def fail_conversion(_content, _conformance):
        raise RuntimeError("sensitive internal failure")

    monkeypatch.setattr(router_v2, "convert_pdf_to_pdfa", fail_conversion)

    response = client.post(
        "/v2/pdfa",
        files={"file": ("sample.pdf", io.BytesIO(sample_pdf), "application/pdf")},
        data={"options": json.dumps({"conformance": "pdfa-2b"})},
    )

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "Erro interno do servidor.",
            "details": None,
            "requestId": response.headers["x-request-id"],
        }
    }


def test_v2_post_route_set_matches_the_frontend_contract(client):
    """Guard endpoint renames that would break TudoPDF's consumer map."""
    expected = {
        "/v2/compress",
        "/v2/convert",
        "/v2/echo",
        "/v2/fill-form",
        "/v2/flatten",
        "/v2/ocr",
        "/v2/pdf-repair",
        "/v2/pdf-to-excel",
        "/v2/pdf-to-image",
        "/v2/pdf-to-word",
        "/v2/pdf-unlock",
        "/v2/pdfa",
        "/v2/protect",
        "/v2/redact",
        "/v2/redact/preview",
    }
    actual = {
        path
        for path, operations in client.app.openapi()["paths"].items()
        if path.startswith("/v2/") and "post" in operations
    }

    assert actual == expected


def test_v2_unknown_route_keeps_the_envelope_and_request_id(client):
    """The router raises Starlette's HTTPException for an unmatched path; a
    handler registered on FastAPI's subclass let it out as `{"detail": ...}`.
    TudoPDF reads `error.code` to decide what the user sees, so the shape
    must hold for every status pdf-api can answer with."""
    response = client.post("/v2/nope")
    assert response.status_code == 404
    body = response.json()["error"]
    assert body["code"] == "http_error"
    assert body["requestId"] == response.headers["x-request-id"]

    legacy = client.post("/nope")
    assert legacy.status_code == 404
    assert legacy.json() == {"error": "Not Found"}

    # RFC 9110 §15.5.6: a 405 must say what is allowed. Starlette sets the
    # header on the exception; a handler that rebuilds the response has to
    # carry it over.
    wrong_method = client.get("/v2/compress")
    assert wrong_method.status_code == 405
    assert "POST" in wrong_method.headers["allow"]
    assert wrong_method.json()["error"]["code"] == "http_error"


def test_v2_pdf_to_image_invalid_pdf_returns_structured_error(client):
    """Invalid PDF input should be reported consistently in v2."""
    response = client.post(
        "/v2/pdf-to-image",
        files={"file": ("bad.pdf", io.BytesIO(b"not a pdf"), "application/pdf")},
        data={"options": json.dumps({"format": "png"})},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "invalid_pdf"


def test_v2_fill_form_rejects_unknown_fields(client):
    """v2 form filling should fail loudly when the field mapping is wrong."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/v2/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"MissingField": "John Doe"}})},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "unknown_form_fields"
    assert body["error"]["details"]["unknownFields"] == ["MissingField"]


def test_v2_convert_can_infer_type_from_filename(client):
    """v2 conversion should work even when the part MIME type is empty."""
    response = client.post(
        "/v2/convert",
        files={"file": ("photo.jpg", io.BytesIO(_minimal_jpeg()), "")},
        data={"options": "{}"},
    )
    assert response.status_code == 200
    assert response.content[:5] == b"%PDF-"


@pytest.mark.parametrize(
    ("sent", "returned"),
    [
        # urllib3 before 1.25: a name with accents goes out only as filename*
        ("filename*=utf-8''a%C3%A7%C3%A3o.pdf", "a%C3%A7%C3%A3o.pdf"),
        # .NET: both, and with accents the plain one is a MIME encoded word
        (
            "filename=\"=?utf-8?B?YcOnw6NvLnBkZg==?=\"; filename*=utf-8''a%C3%A7%C3%A3o.pdf",
            "a%C3%A7%C3%A3o.pdf",
        ),
        ("filename*=utf-8''b.pdf; filename=\"a.pdf\"", "b.pdf"),
        ("FileName*=iso-8859-1'pt'a%E7.pdf", "a%C3%A7.pdf"),
        ("filename*0*=utf-8''a%C3%A7; filename*1=\"b.pdf\"", "a%C3%A7b.pdf"),
        ("filename*=utf-8''..%2F..%2Fx%00%0D%0Ay.pdf", "xy.pdf"),
        ("filename=\"a.pdf\"", "a.pdf"),
        ("filename=\"filename*.pdf\"", "filename%2A.pdf"),
    ],
)
def test_v2_upload_name_may_come_in_filename_star(client, sample_pdf, sent, returned):
    """python-multipart ignores filename* since 0.0.30: such a file arrived as text, a 422."""
    head = f'--B\r\nContent-Disposition: form-data; name="file"; {sent}\r\n'
    response = client.post(
        "/v2/echo",
        content=head.encode() + b"Content-Type: application/pdf\r\n\r\n" + sample_pdf
        + b"\r\n--B--\r\n",
        headers={"content-type": "multipart/form-data; boundary=B"},
    )

    assert response.status_code == 200
    assert response.content == sample_pdf
    assert response.headers["content-disposition"].endswith(f"filename*=UTF-8''{returned}")


def test_v2_upload_with_a_malformed_filename_star_is_a_bad_request(client, sample_pdf):
    sent = "filename*=''a; filename*0*=''b"
    head = f'--B\r\nContent-Disposition: form-data; name="file"; {sent}\r\n\r\n'
    response = client.post(
        "/v2/echo",
        content=head.encode() + sample_pdf + b"\r\n--B--\r\n",
        headers={"content-type": "multipart/form-data; boundary=B"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
