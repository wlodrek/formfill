"""Checks a PDF passes before FormFill works on it: it opens, it is a form's size, and it does not explode in memory.

A PDF can be small on disk and enormous in memory: a stream compressed 1000:1 (a "flate bomb": 40 MB on disk, 40 GB
unpacked) or an image that declares 100 000 x 100 000 pixels. The engine runs in a browser tab (Pyodide, a few GB at
most) or on the user's computer, so ``check_pdf`` measures before anything is unpacked for real: it inflates every
compressed stream in 64 KB pieces, counting the output and throwing it away, and stops at the limit. Memory stays
small whatever the file says.

What is measured:

* pages: at most ``MAX_PAGES`` (forms are a few pages; a 2 000-page file is a book or an attack);
* every stream but images (page content, fonts, forms, object streams): unpacked through its whole filter chain
  (Flate, LZW, RunLength, ASCIIHex, ASCII85) - at most ``MAX_STREAM`` each and ``MAX_UNPACKED`` together; the old
  LZW / RunLength filters are unpacked in Python, slowly, so at most ``MAX_SLOW_INPUT`` of their input per file
  (real files carry ~0-2 MB of it: no check may take a minute);
* images: their declared size, at most ``MAX_IMAGE_PIXELS`` each - the renderer reads only width x height pixels,
  however long the stream (so images of any filter, JPEG and JPEG 2000 included, are covered without unpacking).

The limits are 10-100x what a real form needs (the 8-page voivode invitation unpacks to ~1 MB).
"""

from __future__ import annotations

import base64
import binascii
import re
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

from formfill.errors import FormFillError
from formfill.messages import Msg

MAX_PAGES = 100
MAX_STREAM = 64 << 20  # one stream unpacked
MAX_UNPACKED = 256 << 20  # all of them together (also bounds the time the check takes: ~1 s natively)
MAX_IMAGE_PIXELS = 100_000_000  # an A4 page scanned at ~1000 dpi
MAX_SLOW_INPUT = 4 << 20  # LZW / RunLength input per file: unpacked in Python at ~1 MB/s, zlib is native (~1 s worst)
CHUNK = 1 << 16

_REF = re.compile(r"\b(\d+)\s+\d+\s+R\b")
_NAMES = re.compile(r"/([^\s/\[\]<>()]+)")
_ALIASES = {"Fl": "FlateDecode", "LZW": "LZWDecode", "RL": "RunLengthDecode", "AHx": "ASCIIHexDecode",
            "A85": "ASCII85Decode"}


class _TooBig(Exception):
    pass


def check_pdf(pdf: bytes | Path) -> None:
    """Raise ``FormFillError`` (with a UI message code) when the PDF is damaged, locked, too long or a bomb."""
    import pymupdf

    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf") if isinstance(pdf, bytes) else pymupdf.open(pdf)
    except (RuntimeError, ValueError):  # pymupdf.FileDataError is a RuntimeError
        raise FormFillError(Msg("srv.damaged_pdf", "this PDF is damaged and cannot be opened")) from None
    with doc:
        if doc.needs_pass:
            raise FormFillError(Msg("srv.encrypted_pdf", "this PDF is protected with a password"))
        if doc.page_count == 0:
            raise FormFillError(Msg("srv.damaged_pdf", "this PDF is damaged and cannot be opened"))
        if doc.page_count > MAX_PAGES:
            raise FormFillError(Msg("srv.too_many_pages", f"this PDF has {doc.page_count} pages, FormFill takes forms "
                                    f"of up to {MAX_PAGES}", pages=doc.page_count, max=MAX_PAGES))
        try:
            _check_streams(doc)
        except _TooBig:
            raise FormFillError(Msg("srv.oversized_pdf", "this PDF unpacks to far more data than any form holds: "
                                    "it may be damaged or made to overload programs")) from None


def _check_streams(doc) -> None:
    budget, slow = MAX_UNPACKED, [MAX_SLOW_INPUT]
    for xref in range(1, doc.xref_length()):
        try:
            if not doc.xref_is_stream(xref):
                continue
            if _key(doc, xref, "Subtype") == "/Image":
                width, height = (_int(_key(doc, xref, k)) for k in ("Width", "Height"))
                if width * height > MAX_IMAGE_PIXELS:
                    raise _TooBig
                continue
            filters = [_ALIASES.get(n, n) for n in _NAMES.findall(_key(doc, xref, "Filter"))]
            raw = doc.xref_stream_raw(xref)
        except (RuntimeError, ValueError):  # a broken object: MuPDF skips it, so it unpacks to nothing
            continue
        budget -= unpacked_size(raw, filters, min(MAX_STREAM, budget), slow)


def unpacked_size(raw: bytes, filters: list[str], limit: int, slow: list[int] | None = None) -> int:
    """Bytes ``raw`` unpacks to through ``filters``; raises ``_TooBig`` past ``limit`` (nothing larger is kept) or
    when the LZW / RunLength input exceeds ``slow[0]`` (the file's remaining allowance, reduced in place)."""
    slow = [MAX_SLOW_INPUT] if slow is None else slow
    chunks: Iterable[bytes] = (raw[i:i + CHUNK] for i in range(0, len(raw), CHUNK))
    for name in filters:
        decode = _DECODERS.get(name)
        if decode is None:  # an image codec or encryption filter: MuPDF does not unpack it for text and lines
            break
        if decode in (_lzw, _run_length):
            chunks = _metered(chunks, slow)
        chunks = _capped(decode(chunks), limit)
    return sum(len(c) for c in _capped(chunks, limit))


def _capped(chunks: Iterable[bytes], limit: int) -> Iterator[bytes]:
    total = 0
    for chunk in chunks:
        total += len(chunk)
        if total > limit:
            raise _TooBig
        yield chunk


def _metered(chunks: Iterable[bytes], left: list[int]) -> Iterator[bytes]:
    for chunk in chunks:
        left[0] -= len(chunk)
        if left[0] < 0:
            raise _TooBig
        yield chunk


def _inflate(chunks: Iterable[bytes]) -> Iterator[bytes]:
    inflater = zlib.decompressobj()
    try:
        for chunk in chunks:
            while chunk and not inflater.eof:
                yield inflater.decompress(chunk, CHUNK)
                chunk = inflater.unconsumed_tail
            if inflater.eof:
                return
    except zlib.error:  # damaged data: readers stop where it breaks
        return


def _lzw(chunks: Iterable[bytes], early: int = 1) -> Iterator[bytes]:
    """PDF LZW (12-bit codes, EarlyChange 1): codes of up to 4 KB each, so ~2700:1 - a bomb like Flate."""
    table = [bytes([i]) for i in range(256)] + [b"", b""]  # 256 = clear table, 257 = end of data
    width, bits, nbits, prev, out = 9, 0, 0, None, bytearray()
    for chunk in chunks:
        for byte in chunk:
            bits, nbits = (bits << 8) | byte, nbits + 8
            while nbits >= width:
                nbits -= width
                code, bits = bits >> nbits, bits & ((1 << nbits) - 1)
                if code == 256:
                    del table[258:]
                    width, prev = 9, None
                    continue
                if code < len(table) and code != 257:
                    entry = table[code]
                elif code == len(table) and prev is not None:
                    entry = prev + prev[:1]
                else:  # end of data or a broken code
                    yield bytes(out)
                    return
                out += entry
                if prev is not None and len(table) < 4096:
                    table.append(prev + entry[:1])
                prev = entry
                if len(table) + early >= 1 << width and width < 12:
                    width += 1
                if len(out) >= CHUNK:
                    yield bytes(out)
                    out.clear()
    yield bytes(out)


def _run_length(chunks: Iterable[bytes]) -> Iterator[bytes]:
    data, i, out = b"".join(chunks), 0, bytearray()  # its input is capped like every stage
    while i < len(data) and data[i] != 128:
        n = data[i]
        if n < 128:
            out += data[i + 1:i + 2 + n]
            i += 2 + n
        else:
            out += data[i + 1:i + 2] * (257 - n)
            i += 2
        if len(out) >= CHUNK:
            yield bytes(out)
            out.clear()
    yield bytes(out)


def _ascii_hex(chunks: Iterable[bytes]) -> Iterator[bytes]:
    text = re.sub(rb"\s", b"", b"".join(chunks)).split(b">", 1)[0]
    try:
        yield binascii.unhexlify(text + b"0" * (len(text) % 2))
    except binascii.Error:
        return


def _ascii85(chunks: Iterable[bytes]) -> Iterator[bytes]:
    text = re.sub(rb"\s", b"", b"".join(chunks)).removeprefix(b"<~").split(b"~>", 1)[0]
    try:
        yield base64.a85decode(text)
    except ValueError:
        return


_DECODERS = {"FlateDecode": _inflate, "LZWDecode": _lzw, "RunLengthDecode": _run_length,
             "ASCIIHexDecode": _ascii_hex, "ASCII85Decode": _ascii85}


def _key(doc, xref: int, key: str) -> str:
    """A key's value as PDF text, with references (``12 0 R``, also inside arrays) replaced by their objects: a
    filter or a size behind a reference counts like one written in place."""
    kind, value = doc.xref_get_key(xref, key)
    if kind == "null":
        return ""
    return _REF.sub(lambda m: doc.xref_object(int(m[1]), compressed=True), value) if "R" in value else value


def _int(value: str) -> int:
    try:
        return max(0, int(float(value)))
    except ValueError:
        return 0


__all__ = ["CHUNK", "MAX_IMAGE_PIXELS", "MAX_PAGES", "MAX_SLOW_INPUT", "MAX_STREAM", "MAX_UNPACKED", "check_pdf", "unpacked_size"]
