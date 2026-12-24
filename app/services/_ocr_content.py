"""OCRmyPDF plugin (ocr_pdf): page content is read to its end, however many syntax errors it
has, a text render mode without its number is read as 0, and the result is checked as before
pikepdf 10.18."""

# _qpdf_limits is the plugin loaded before this one (ocr_pdf)
from _qpdf_limits import check_pdf_syntax, parse_content_stream
from ocrmypdf import _graft
from ocrmypdf.pdfinfo import _contentstream
from pikepdf import ContentStreamInstruction, Operator, Pdf


def _parse_with_render_modes(*args):
    # OCRmyPDF ends with an IndexError on a bare Tr. MuPDF draws the text after it, also after
    # a 3 Tr (invisible), so that text must not count as invisible.
    return [
        ContentStreamInstruction([0], i.operator)
        if i.operator == Operator("Tr") and not len(i.operands)
        else i
        for i in parse_content_stream(*args)
    ]


_graft.parse_content_stream = _parse_with_render_modes
_contentstream.parse_content_stream = parse_content_stream
Pdf.check_pdf_syntax = check_pdf_syntax  # OCRmyPDF calls it on the file it wrote
