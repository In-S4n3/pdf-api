"""OCRmyPDF plugin (ocr_pdf): page content is read to its end, however many syntax errors it
has, a text render mode without its number is read as 0, a page box that is not an array is
read as an empty one, and the result is checked as before pikepdf 10.18."""

# _qpdf_limits is the plugin loaded before this one (ocr_pdf)
from _qpdf_limits import check_pdf_syntax, parse_content_stream
from ocrmypdf import _graft
from ocrmypdf.pdfinfo import _contentstream, info
from pikepdf import Array, ContentStreamInstruction, Operator, Pdf


def _parse_with_render_modes(*args):
    # OCRmyPDF ends with an IndexError on a bare Tr. MuPDF draws the text after it, also after
    # a 3 Tr (invisible), so that text must not count as invisible.
    return [
        ContentStreamInstruction([0], i.operator)
        if i.operator == Operator("Tr") and not len(i.operands)
        else i
        for i in parse_content_stream(*args)
    ]


_gather_pageinfo = info.PageInfo._gather_pageinfo


def _gather_with_array_boxes(self, pdf, pageno, *args):
    page = pdf.pages[pageno].obj  # of the copy OCRmyPDF only reads
    for box in ("/CropBox", "/TrimBox", "/ArtBox", "/BleedBox"):
        if box in page and not isinstance(page[box], Array):
            page[box] = Array([])  # pikepdf raises for the other since 10.14
    return _gather_pageinfo(self, pdf, pageno, *args)


info.PageInfo._gather_pageinfo = _gather_with_array_boxes
_graft.parse_content_stream = _parse_with_render_modes
_contentstream.parse_content_stream = parse_content_stream
Pdf.check_pdf_syntax = check_pdf_syntax  # OCRmyPDF calls it on the file it wrote
