"""Two limits in qpdf 12.4 that cost real files their result, met here and nowhere else.

Syntax errors: qpdf stops at 15 in one object or content stream, with only a warning.
Page tree: qpdf reads 100 /Pages nodes in a row, a constant that no setting changes.
OCRmyPDF, a process of its own, loads this module as a plugin (ocr_pdf).
"""

import copy
import io
import threading

import pikepdf
from pikepdf import settings

MAX_QPDF_PAGE_TREE_DEPTH = 100  # QPDF_pages.cc, max_level
_INHERITED = ("/Resources", "/MediaBox", "/CropBox", "/Rotate")

_lock = threading.Lock()
_readers = 0
_before = {}


def parse_content_stream(*args):
    """pikepdf's, reading to the end however many syntax errors there are: what followed the
    15th was lost, so Censurar left text in the file and OCR dropped the scan.

    Only for content: an object that broken stays null, as qpdf leaves it. The limit is the
    process's, so it goes back when the last of the readers at work has finished. Not 0, the
    documented "no limit": qpdf then drops a whole dictionary for one bad token in it.
    """
    global _readers, _before
    with _lock:
        if not _readers:
            _before = settings.set_qpdf_limits(parser_max_errors=2**32 - 1)
        _readers += 1
    try:
        return pikepdf.parse_content_stream(*args)
    finally:
        with _lock:
            _readers -= 1
            if not _readers:
                settings.set_qpdf_limits(**_before)


class PageTreeTooDeep(pikepdf.PdfError):
    """Deeper than the caller accepts, or endless."""


def open_pdf(content: bytes, max_depth: int | None = None, **kwargs) -> pikepdf.Pdf:
    """pikepdf.open, with a page tree deeper than qpdf reads put in one list first.

    More than max_depth /Pages nodes in a row raise PageTreeTooDeep, as does a tree that
    comes back to a /Kids array.
    """
    try:
        return pikepdf.open(io.BytesIO(content), **kwargs)
    except pikepdf.PdfError:
        # Without the attributes pushed down, opening does not walk the tree.
        pdf = pikepdf.open(io.BytesIO(content), inherit_page_attributes=False, **kwargs)
        try:
            _climb_to_the_root(pdf)
            depth = _page_tree_depth(pdf)
            if depth <= MAX_QPDF_PAGE_TREE_DEPTH:
                raise  # the error was another
            if max_depth is not None and depth > max_depth:
                raise PageTreeTooDeep from None
            _flatten_page_tree(pdf)
        except BaseException:
            pdf.close()
            raise
        return pdf


def _kids(node) -> list | None:
    """A /Pages node's kids; None for anything else."""
    if not isinstance(node, pikepdf.Dictionary) or "/Kids" not in node:
        return None
    kids = node["/Kids"]
    return list(kids) if isinstance(kids, pikepdf.Array) else []


def _climb_to_the_root(pdf) -> None:
    """/Pages may point inside the tree; qpdf climbs from there too."""
    node, seen = pdf.Root.get("/Pages"), set()
    while isinstance(node, pikepdf.Dictionary) and node.objgen not in seen:
        seen.add(node.objgen)
        pdf.Root.Pages = node
        node = node.get("/Parent")


def _page_tree_depth(pdf) -> int:
    """One level at a time, each node once, so a cycle ends."""
    depth, level, seen = 0, [pdf.Root.get("/Pages")], set()
    while level:
        below, nodes = [], False
        for node in level:
            if (kids := _kids(node)) is None or node.objgen in seen:
                continue
            if node.is_indirect:
                seen.add(node.objgen)
            array = node["/Kids"]
            if isinstance(array, pikepdf.Array) and array.is_indirect:
                # A direct node has no number to know it by, so a cycle shows here.
                if array.objgen in seen:
                    raise PageTreeTooDeep("Loop detected in /Pages structure")
                seen.add(array.objgen)
            nodes = True
            below += kids
        depth, level = depth + nodes, below
    return depth


def _flatten_page_tree(pdf) -> None:
    """Every page a kid of the root, in order, with what it inherited written on it."""
    root = pdf.Root.Pages
    pages, listed, seen, stack = [], set(), set(), [(root, {})]
    while stack:
        node, above = stack.pop()
        if (kids := _kids(node)) is None:
            if isinstance(node, pikepdf.Dictionary):
                if not node.is_indirect:
                    node = pdf.make_indirect(node)
                elif node.objgen in listed:  # each copy inherits from its own parent
                    node = pdf.make_indirect(copy.copy(node))
                listed.add(node.objgen)
            pages.append((node, above))
            continue
        if node.objgen in seen:
            raise pikepdf.PdfError("Loop detected in /Pages structure")  # as qpdf does
        if node.is_indirect:
            seen.add(node.objgen)
        own = {}
        for key in _INHERITED:
            if key in node:
                value = node[key]
                if isinstance(value, (pikepdf.Array, pikepdf.Dictionary)):
                    value = pdf.make_indirect(value)  # one object, shared by the pages
                own[key] = value
        above = above | own
        stack += [(kid, above) for kid in reversed(kids)]
    for page, above in pages:  # after the copies, which must not take the first one's
        if isinstance(page, pikepdf.Dictionary):
            for key, value in above.items():
                if key not in page:
                    page[key] = value
            page.Parent = root
    root.Kids = pikepdf.Array([page for page, _ in pages])
    root.Count = len(pages)
