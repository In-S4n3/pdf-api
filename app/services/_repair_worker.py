"""Memory-bounded subprocess entrypoint for Tier-1 pikepdf repair.

Run as: python -m app.services._repair_worker <in_path> <out_path> <meta_path>

Performs the pikepdf structure-repair + verdict classification that would
otherwise decompress an untrusted PDF's streams IN the API worker. The parent
(`repair_pdf`) spawns this under an RLIMIT_AS memory cap + a wall-clock timeout,
so a decompression bomb expands HERE — in a killable child — and never OOMs the
main worker. Writes a JSON envelope to <meta_path>:
    {"outcome": "ok", "headers": {..X-Repair-*..}}    # + repaired PDF bytes to <out_path>
    {"outcome": "escalate", "baseline": <int|null>}   # caller runs Ghostscript Tier-2
    {"outcome": "error", "status": 400, "code": "password_protected_pdf", "message": "..."}
If the child is killed (bomb) it writes no/partial meta -> the parent maps the kill.
"""
from __future__ import annotations

import io
import json
import os
import sys

import pikepdf
from pikepdf import jbig2

from app.services._qpdf_limits import open_pdf

# pdf_tools.PASSWORD_PROTECTED_MESSAGE, copied: this child imports pikepdf only
# (it runs under a memory cap). test_encrypted_pdf_steers_to_unlock keeps them equal.
_PW_MESSAGE = (
    "Este PDF está protegido por palavra-passe. "
    "Desbloqueie-o primeiro com a ferramenta Desbloquear PDF."
)


class _UncheckedJbig2(jbig2.JBIG2DecoderInterface):
    """Decoding every stream asks for jbig2dec, which the image does not have, and the error
    ended this worker. The bytes only go to os.devnull: a JBIG2 image counts as sound."""

    def check_available(self):
        pass

    def decode_jbig2(self, *_args):
        return b""


jbig2.set_decoder(_UncheckedJbig2())


class _DiscardingParser(pikepdf.StreamParser):
    def handle_object(self, *_args):
        pass

    def handle_eof(self):
        pass


def _has_syntax_issues(content: bytes) -> bool:
    """True if the file's structure, streams or page content have syntax problems.

    Not check_pdf_syntax: since pikepdf 10.18 it also reports bookmarks, forms,
    attachments and page labels, which save() keeps as they are. Taken for damage, one
    stray field sent an intact file to Ghostscript, and it came back without its form.
    """
    try:
        with open_pdf(content) as pdf:
            # uncompressed: qpdf copies a Flate stream as it is, unread, when it may compress
            pdf.save(
                os.devnull,
                stream_decode_level=pikepdf.StreamDecodeLevel.all,
                compress_streams=False,
            )
            for page in pdf.pages:
                page.parse_contents(_DiscardingParser())
            return bool(pdf.get_warnings())
    except pikepdf.PdfError:
        return True


# qpdf warnings that mean content was lost, not just the xref rebuilt: an
# object read as null or string, a stream that no longer decodes.
_CONTENT_DAMAGE = ("treating", "unknown token", "decoding stream", "unexpected")


def _mupdf_pages(content: bytes) -> tuple[int, list[int] | None]:
    """Pages MuPDF walks in the document (0 when unreadable), and their objects
    (None when the walk fails).

    qpdf rebuilds a truncated file's page tree from what survives, so a
    60-page file cut in half read as 30 of 30 — "all pages recovered". Walked,
    not page_count: that is the tree's /Count, and a /Count of 6 over 4 intact
    pages read as "4 of 6 recovered". Where the walk itself fails (a /Pages
    node is gone) the /Count is all there is: 0 read 10 lost of 30 as 20 of 20.
    """
    try:
        import pymupdf

        with pymupdf.open(stream=content, filetype="pdf") as doc:
            try:
                xrefs = [page.xref for page in doc]
                return len(xrefs), xrefs
            except Exception:
                return doc.page_count, None
    except Exception:
        return 0, None


def _classify(content: bytes) -> tuple[dict, bytes | None]:
    """Run Tier-1 repair + verdict. Returns (meta_dict, output_bytes_or_None)."""
    declared, mupdf_pages = _mupdf_pages(content)
    flattened = False
    try:
        try:
            pdf = pikepdf.open(io.BytesIO(content))
        except pikepdf.PdfError:
            pdf = open_pdf(content)  # opens it if the page tree was only too deep for qpdf
            flattened = True
    except pikepdf.PasswordError:  # SIBLING of PdfError — own handler, FIRST
        return {"outcome": "error", "status": 400, "code": "password_protected_pdf",
                "message": _PW_MESSAGE}, None
    except pikepdf.PdfError:
        return {"outcome": "escalate", "baseline": declared or None}, None  # -> Tier 2

    try:
        try:
            # pages recoverable AT OPEN TIME (post-recovery), against what the file declares
            m = max(len(pdf.pages), declared)
            # Every other tool reads pages with MuPDF, and refuses a tree where it
            # does not see qpdf's pages in qpdf's order (a /Count 3 over 4, a null
            # /Kids entry) with «use Reparar». qpdf's save keeps the tree as it is:
            # rebuild it as one /Kids list, /Count exact.
            rebuilt = flattened or mupdf_pages != [page.objgen[0] for page in pdf.pages]
            if rebuilt:
                pages = [page.obj for page in pdf.pages]
                pdf.Root.Pages.Kids = pikepdf.Array(pages)
                pdf.Root.Pages.Count = len(pages)
                for page in pages:
                    page.Parent = pdf.Root.Pages
        except Exception:
            return {"outcome": "escalate", "baseline": declared or None}, None
        try:
            buf = io.BytesIO()
            pdf.save(buf)  # rebuild xref/trailer, non-incremental
            out_bytes = buf.getvalue()
        except pikepdf.PdfError:
            return {"outcome": "escalate", "baseline": m}, None  # save failed -> Tier 2
        content_damaged = any(
            marker in warning.lower()
            for warning in pdf.get_warnings()
            for marker in _CONTENT_DAMAGE
        )
    finally:
        pdf.close()

    input_dirty = _has_syntax_issues(content)
    reopened = pikepdf.open(io.BytesIO(out_bytes))
    try:
        n = len(reopened.pages)
    finally:
        reopened.close()

    # residual damage save() couldn't fix -> deeper repair
    if n == 0 or _has_syntax_issues(out_bytes):
        return {"outcome": "escalate", "baseline": m}, None

    if n < m:
        status = "partial"          # real page loss ONLY
    elif not input_dirty and not rebuilt:
        status = "already-healthy"  # input was already clean
    else:
        status = "repaired"
    return {"outcome": "ok", "headers": {
        "X-Repair-Status": status,
        "X-Repair-Method": "pikepdf",
        "X-Repair-Pages": f"{n}/{m}",
        # Structure rebuilt, but some objects came back as null (e.g. a font):
        # pages may render with missing text. The status alone said "repaired".
        "X-Repair-Warnings": "true" if content_damaged else "false",
    }}, out_bytes


def main() -> None:
    in_path, out_path, meta_path = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(in_path, "rb") as fh:
        content = fh.read()
    meta, out_bytes = _classify(content)
    if out_bytes is not None:  # write the PDF BEFORE meta — meta is the completion signal
        with open(out_path, "wb") as fh:
            fh.write(out_bytes)
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh)


if __name__ == "__main__":
    main()
