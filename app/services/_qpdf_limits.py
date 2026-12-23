"""pikepdf's process-wide limits, set as this module is imported.

This package imports it, so the API and the repair worker have it before any thread
starts; OCRmyPDF, a process of its own, loads it as a plugin (ocr_pdf).
"""

from pikepdf import settings

# Since 10.14 pikepdf's content parser stops at 15 syntax errors with only a warning, and
# what follows is lost: Censurar left text in the file, OCR dropped the scan. Not 0, the
# documented "no limit": qpdf 12.4 then drops a whole dictionary for one bad token in it
# (QPDFParser.cc compares the limit with the entries read), and a page lost its images.
settings.set_qpdf_limits(parser_max_errors=2**32 - 1)
