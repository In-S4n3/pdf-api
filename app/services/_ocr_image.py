"""OCRmyPDF plugin (ocr_pdf): the image Tesseract reads is scaled to the page, not cut to it,
and a text render mode that is not a number is read as 0."""

import math

from _qpdf_limits import parse_content_stream  # the plugin loaded before this one (ocr_pdf)
from ocrmypdf import _graft, hookimpl
from ocrmypdf._pipeline import calculate_raster_dpi
from ocrmypdf.pdfinfo import _contentstream
from pikepdf import ContentStreamInstruction
from PIL import Image, ImageOps


def _is_bad_render_mode(instruction) -> bool:
    if str(instruction.operator) != "Tr":
        return False
    try:
        int(instruction.operands[0])
    except (IndexError, TypeError, ValueError):
        return True
    return False


def _parse_with_valid_render_modes(*args):
    return [
        ContentStreamInstruction([0], i.operator) if _is_bad_render_mode(i) else i
        for i in parse_content_stream(*args)
    ]


# OCRmyPDF 17.15 ends with an error on such a Tr. MuPDF and PDFium draw the text after it,
# also after a 3 Tr (invisible), so it must not count as invisible. Remove with 17.16.
_graft.parse_content_stream = _parse_with_valid_render_modes
_contentstream.parse_content_stream = parse_content_stream


@hookimpl(wrapper=True)
def filter_ocr_image(page, image):
    """PDFium renders a page at its size in pixels rounded up, OCRmyPDF wants it rounded to
    nearest. Up to 17.4 it scaled the render down to that; since 17.11 it cuts the extra
    pixel off, and Tesseract misreads more Portuguese accents on grey and colour scans.
    This puts the pixel back, white, and scales. 1-bit pages stay as they are: OCRmyPDF
    renders those on the scan's own pixels. A wrapper, so that Tesseract's own hook still
    shrinks large images; those are resampled already."""
    result = yield
    if (result is not None and result is not image) or image.mode == "1":
        return result
    # The very numbers of builtin_plugins/pypdfium.py: whether there is an extra pixel often
    # hangs on the last decimals, which the dpi stored in the PNG no longer has.
    scale = calculate_raster_dpi(page).canvas.round(6).to_scalar() / 72
    info = page.pageinfo
    size = [float(inches) * 72 * scale for inches in (info.width_inches, info.height_inches)]
    for exact in (size, size[::-1]):  # --rotate-pages may have turned the page
        if tuple(round(side) for side in exact) == image.size:
            extra = [math.ceil(side) - round(side) for side in exact]
            if any(extra):
                full = ImageOps.expand(image, (0, 0, *extra), fill="white")
                scaled = full.resize(image.size, Image.Resampling.LANCZOS)
                scaled.info["dpi"] = image.info["dpi"]
                return scaled
            break
    return result
