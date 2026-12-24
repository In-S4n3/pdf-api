"""Tests for POST /fill-form endpoint."""

import io
import json
from decimal import Decimal

import pikepdf
import pymupdf
import pytest
from pikepdf import Array, Dictionary, Name, String
from pikepdf.form import ExtendedAppearanceStreamGenerator, Form

from app.services.pdf_tools import _set_field_value, fill_form_pdf


def _make_pdf_with_text_field(field_name: str, default_value: str = "") -> bytes:
    """Create a PDF with a single AcroForm text field using pymupdf."""
    doc = pymupdf.open()
    page = doc.new_page()
    widget = pymupdf.Widget()
    widget.field_name = field_name
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.rect = pymupdf.Rect(72, 72, 300, 100)
    widget.field_value = default_value
    page.add_widget(widget)
    result = doc.tobytes()
    doc.close()
    return result


def _make_pdf_with_checkbox(field_name: str, checked: bool = False) -> bytes:
    """Create a PDF with a single AcroForm checkbox field using pymupdf."""
    doc = pymupdf.open()
    page = doc.new_page()
    widget = pymupdf.Widget()
    widget.field_name = field_name
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    widget.rect = pymupdf.Rect(72, 72, 90, 90)
    widget.field_value = checked
    page.add_widget(widget)
    result = doc.tobytes()
    doc.close()
    return result


def _make_pdf_with_multiple_text_fields(fields: dict[str, str]) -> bytes:
    """Create a PDF with multiple AcroForm text fields."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for name, value in fields.items():
        widget = pymupdf.Widget()
        widget.field_name = name
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.rect = pymupdf.Rect(72, y, 300, y + 28)
        widget.field_value = value
        page.add_widget(widget)
        y += 40
    result = doc.tobytes()
    doc.close()
    return result


def _make_plain_pdf() -> bytes:
    """Create a PDF with no form fields (just text)."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "No form fields here", fontsize=12)
    result = doc.tobytes()
    doc.close()
    return result


def _extract_text(content: bytes) -> str:
    """Extract all text from a PDF response body."""
    doc = pymupdf.open(stream=content, filetype="pdf")
    text = ""
    for page in doc:
        text += page.get_text("text")
    doc.close()
    return text


def _has_acroform(content: bytes) -> bool:
    """Check if PDF still has interactive AcroForm fields."""
    import pikepdf

    pdf = pikepdf.open(io.BytesIO(content))
    acroform = pdf.Root.get("/AcroForm")
    has_fields = False
    if acroform is not None:
        fields = acroform.get("/Fields")
        has_fields = fields is not None and len(fields) > 0
    pdf.close()
    return has_fields


# -- Happy path --


def test_fill_text_field(client):
    """Fill a text field and verify value appears in flattened output."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "John Doe"}})},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    text = _extract_text(response.content)
    assert "John Doe" in text


def test_fill_flattens_form(client):
    """Filled PDF has no interactive form fields after flattening."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "Test"}})},
    )
    assert response.status_code == 200
    assert not _has_acroform(response.content)


def test_fill_checkbox_field(client):
    """Fill a checkbox field with True value."""
    pdf_bytes = _make_pdf_with_checkbox("Agree", checked=False)
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Agree": True}})},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"


def test_fill_multiple_text_fields(client):
    """Fill multiple text fields in one request."""
    pdf_bytes = _make_pdf_with_multiple_text_fields(
        {"FirstName": "", "LastName": "", "City": ""}
    )
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={
            "options": json.dumps(
                {
                    "fields": {
                        "FirstName": "Maria",
                        "LastName": "Silva",
                        "City": "Lisboa",
                    }
                }
            )
        },
    )
    assert response.status_code == 200
    text = _extract_text(response.content)
    assert "Maria" in text
    assert "Silva" in text
    assert "Lisboa" in text


def test_fill_preserves_filename(client):
    """Content-Disposition includes the original filename."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("my-form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "Test"}})},
    )
    assert response.status_code == 200
    assert "my-form.pdf" in response.headers.get("content-disposition", "")


def test_fill_returns_valid_pdf(client):
    """Response is 200 with application/pdf content type."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "Hello"}})},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    # Verify it starts with PDF header
    assert response.content[:5] == b"%PDF-"


# -- Error cases --


def test_fill_no_fields_returns_400(client):
    """Empty fields dict returns 400."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {}})},
    )
    assert response.status_code == 400


def test_fill_missing_fields_key_returns_400(client):
    """Options without 'fields' key returns 400."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({})},
    )
    assert response.status_code == 400


def test_fill_no_acroform_returns_400(client):
    """PDF without form fields returns 400."""
    pdf_bytes = _make_plain_pdf()
    response = client.post(
        "/fill-form",
        files={"file": ("plain.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "Test"}})},
    )
    assert response.status_code == 400


def test_fill_missing_file_returns_422(client):
    """POST without file returns 422 (FastAPI validation)."""
    response = client.post(
        "/fill-form",
        data={"options": json.dumps({"fields": {"Name": "Test"}})},
    )
    assert response.status_code == 422


def test_fill_nonexistent_field_skipped(client):
    """Field name not in PDF is silently skipped; valid fields still filled."""
    pdf_bytes = _make_pdf_with_text_field("Name")
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        data={
            "options": json.dumps(
                {"fields": {"Name": "John Doe", "NonExistent": "skip me"}}
            )
        },
    )
    assert response.status_code == 200
    text = _extract_text(response.content)
    assert "John Doe" in text


@pytest.mark.parametrize("comb", [False, True])
@pytest.mark.parametrize("limit", [-1, Decimal("-0.5"), True])
@pytest.mark.parametrize("on_parent", [False, True])
def test_fill_a_field_whose_max_length_is_negative(client, on_parent, limit, comb):
    """pikepdf refuses such a field: a 500 for a form every viewer fills."""
    with pikepdf.open(io.BytesIO(_make_pdf_with_text_field("Name"))) as pdf:
        field = pdf.Root.AcroForm.Fields[0]
        owner = field
        if on_parent:
            owner = pdf.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array([field])))
            field.Parent = owner
            pdf.Root.AcroForm.Fields = pikepdf.Array([owner])
        owner.MaxLen = limit
        if comb:
            owner.Ff = 1 << 24
        buf = io.BytesIO()
        pdf.save(buf)
    response = client.post(
        "/fill-form",
        files={"file": ("form.pdf", buf.getvalue(), "application/pdf")},
        data={"options": json.dumps({"fields": {"Name": "John Doe"}})},
    )
    assert response.status_code == 200, response.content[:200]
    assert "John Doe" in _extract_text(response.content)


def _text_field_pdf(*, parents=(), height=20, **keys) -> bytes:
    """One text field, its font without /Widths as forms often have it. `parents` name
    the field's ancestors, which do not list it: only /Fields does."""
    font = {"Type": Name.Font, "Subtype": Name.Type1, "BaseFont": Name.Helvetica}
    font["Encoding"] = Name.WinAnsiEncoding
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(300, 200))
        above = {}
        for name in parents:
            above = {"Parent": pdf.make_indirect(Dictionary(T=String(name), **above))}
        field = pdf.make_indirect(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.Widget,
                Rect=Array([20, 20, 200, 20 + height]),
                FT=Name.Tx,
                T=String("campo"),
                P=page.obj,
                **above,
                **keys,
            )
        )
        page.Annots = Array([field])
        pdf.Root.AcroForm = Dictionary(
            Fields=Array([field]),
            DA=String("/Helv 12 Tf 0 g"),
            DR=Dictionary(Font=Dictionary(Helv=pdf.make_indirect(Dictionary(**font)))),
        )
        buf = io.BytesIO()
        pdf.save(buf)
        return buf.getvalue()


@pytest.mark.parametrize("parents", [("a",), ("a", "b"), ("a", "b", "c")])
def test_a_field_its_parent_does_not_list_keeps_its_full_name(parents):
    name = ".".join([*parents, "campo"])
    source = _text_field_pdf(parents=parents)
    out = fill_form_pdf(source, {name: "Ana"}, strict_unknown_fields=True)
    with pymupdf.open(stream=out) as doc:
        assert doc[0].get_text().split() == ["Ana"]


def test_a_long_text_in_a_multiline_field_wraps_inside_the_box():
    text = "uma frase comprida que tem de mudar de linha dentro da caixa do campo"
    out = fill_form_pdf(
        _text_field_pdf(height=80, Ff=1 << 12), {"campo": text}, strict_unknown_fields=True
    )
    with pymupdf.open(stream=out) as doc:
        assert doc[0].get_text().split() == text.split()
        assert max(word[2] for word in doc[0].get_text("words")) <= 200


@pytest.mark.parametrize("end_of_line", ["\r\n", "\r"])
def test_a_line_end_in_a_single_line_field_does_not_join_the_words(end_of_line):
    out = fill_form_pdf(
        _text_field_pdf(), {"campo": f"Rua{end_of_line}Nova"}, strict_unknown_fields=True
    )
    with pymupdf.open(stream=out) as doc:
        assert doc[0].get_text().split() == ["Rua", "Nova"]


def test_a_comb_field_with_two_widgets_and_no_max_length_is_filled_in_both():
    """pikepdf cannot lay out a comb without /MaxLen: a 500. The viewer reads the flag."""
    comb = 1 << 24
    with pikepdf.open(io.BytesIO(_text_field_pdf(Ff=comb))) as pdf:
        page, first = pdf.pages[0].obj, pdf.Root.AcroForm.Fields[0]
        second = pdf.make_indirect(Dictionary(first))
        second.Rect = Array([20, 100, 200, 120])
        field = pdf.make_indirect(
            Dictionary(FT=Name.Tx, T=String("codigo"), Ff=comb, Kids=Array([first, second]))
        )
        for widget in (first, second):
            del widget["/T"], widget["/FT"], widget["/Ff"]
            widget.Parent = field
        page.Annots = Array([first, second])
        pdf.Root.AcroForm.Fields = Array([field])
        buf = io.BytesIO()
        pdf.save(buf)
    out = fill_form_pdf(buf.getvalue(), {"codigo": "ABC"}, strict_unknown_fields=True)
    with pymupdf.open(stream=out) as doc:
        assert "".join(doc[0].get_text().split()) == "ABCABC"


@pytest.mark.parametrize("inherited", [False, True])
def test_filling_a_comb_field_leaves_its_flags_as_they_were(inherited):
    comb = 1 << 24
    with pikepdf.open(io.BytesIO(_text_field_pdf(Ff=comb))) as pdf:
        field = pdf.Root.AcroForm.Fields[0]
        if inherited:
            del field.Ff
            group = pdf.make_indirect(Dictionary(T=String("g"), Ff=comb, Kids=Array([field])))
            field.Parent = group
            pdf.Root.AcroForm.Fields = Array([group])
        (filled,) = Form(pdf, generate_appearances=ExtendedAppearanceStreamGenerator)
        _set_field_value(pdf, filled, "ABC")
        assert field.V == "ABC"
        assert field.get("/Ff") == (None if inherited else comb)


def test_a_field_whose_parent_is_the_page_leaves_the_page_a_page():
    with pikepdf.open(io.BytesIO(_text_field_pdf())) as pdf:
        pdf.Root.AcroForm.Fields[0].Parent = pdf.pages[0].obj
        buf = io.BytesIO()
        pdf.save(buf)
    out = fill_form_pdf(buf.getvalue(), {"campo": "Ana"}, strict_unknown_fields=True)
    with pymupdf.open(stream=out) as doc:
        assert [page.get_text().split() for page in doc] == [["Ana"]]
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert "/Kids" not in pdf.Root.Pages.Kids[0]


def test_a_radio_button_with_no_on_state_does_not_stop_the_others():
    with pikepdf.open(io.BytesIO(_text_field_pdf())) as pdf:
        page = pdf.pages[0].obj
        group = pdf.make_indirect(
            Dictionary(FT=Name.Btn, Ff=1 << 15, T=String("opcao"), Kids=Array([]))
        )
        for x, states in ((20, ["/Off"]), (60, ["/Off", "/b"])):
            drawn = {s: b"0 0 18 18 re f" if s == "/b" else b"" for s in states}
            looks = Dictionary({
                s: pdf.make_stream(d, Type=Name.XObject, Subtype=Name.Form,
                                   BBox=Array([0, 0, 18, 18]))
                for s, d in drawn.items()
            })
            group.Kids.append(pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Widget, Rect=Array([x, 100, x + 18, 118]),
                Parent=group, AS=Name.Off, AP=Dictionary(N=looks))))
        page.Annots, pdf.Root.AcroForm.Fields = Array(list(group.Kids)), Array([group])
        buf = io.BytesIO()
        pdf.save(buf)
    out = fill_form_pdf(buf.getvalue(), {"opcao": "b"}, strict_unknown_fields=True)
    with pymupdf.open(stream=out) as doc:
        assert doc[0].get_pixmap(colorspace=pymupdf.csGRAY).pixel(69, 91)[0] < 128


def test_a_multiline_field_in_a_font_that_is_not_a_standard_one_is_filled():
    with pikepdf.open(io.BytesIO(_text_field_pdf(height=80, Ff=1 << 12))) as pdf:
        font = pdf.Root.AcroForm.DR.Font.Helv
        font.BaseFont = Name.ArialMT
        font.FontDescriptor = pdf.make_indirect(
            Dictionary(Type=Name.FontDescriptor, FontName=Name.ArialMT, Flags=32)
        )
        buf = io.BytesIO()
        pdf.save(buf)
    out = fill_form_pdf(buf.getvalue(), {"campo": "Ana e Rui"}, strict_unknown_fields=True)
    with pymupdf.open(stream=out) as doc:
        assert doc[0].get_text().split() == ["Ana", "e", "Rui"]


def test_an_acroform_that_is_not_a_dictionary_is_no_500():
    with pikepdf.open(io.BytesIO(_text_field_pdf())) as pdf:
        pdf.Root.AcroForm = 5
        buf = io.BytesIO()
        pdf.save(buf)
    out = fill_form_pdf(buf.getvalue(), {"campo": "Ana"}, strict_unknown_fields=False)
    with pymupdf.open(stream=out) as doc:
        assert doc.page_count == 1
