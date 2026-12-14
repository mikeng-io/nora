"""Extract text without caching shared files. Charge actual decompressed bytes across all Office
ZIP members because declared sizes cannot be trusted. Charge text and padding before allocation
so sparse sheets cannot exhaust memory. Delegate PDF decoding to pypdf.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from collections.abc import Callable
from xml.parsers import expat

from nora.domain.external_files import NOT_TEXT, TOO_LARGE, ExternalFileError

log = logging.getLogger("nora.external_files")

__all__ = [
    "MAX_PDF_PAGES", "MAX_TEXT_CHARS", "docx_text", "pages", "pdf_text",
    "plain_text", "pptx_text", "sheets_text", "xlsx_text",
]

#: The most text one read keeps, in characters, whatever the format. A part
#: is 12,000 (`google_drive.PART_CHARS`), so this is about 160 parts.
MAX_TEXT_CHARS = 2_000_000
#: The most pages of one PDF read as text.
MAX_PDF_PAGES = 2_000
#: Excel's last column (XFD); a cell reference past it is not a real sheet.
_MAX_COLUMNS = 16_384
#: Bytes read from a ZIP member per chunk.
_CHUNK = 64 * 1024


class _Budget:
    """A count that may not pass `limit`: `take(n)` charges `n` BEFORE the
    caller keeps or allocates it, and refuses once the total would exceed."""

    def __init__(self, limit: int) -> None:
        self.left = limit

    def take(self, n: int) -> None:
        if n > self.left:
            raise ExternalFileError("refused", TOO_LARGE)
        self.left -= n


def pages(text: str, part_chars: int) -> list[str]:
    """`text` cut into parts of at most `part_chars` characters, at a blank
    line when one falls in the second half of the part, else at a line
    break, else mid-line. Never empty: no text is one empty part."""
    text = text.strip()
    out: list[str] = []
    while len(text) > part_chars:
        cut = text.rfind("\n\n", 0, part_chars + 1)
        if cut < part_chars // 2:
            cut = text.rfind("\n", 0, part_chars + 1)
        if cut <= 0:
            cut = part_chars
        out.append(text[:cut].rstrip("\n"))
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


def plain_text(data: bytes, max_chars: int = MAX_TEXT_CHARS) -> str:
    """A text file's bytes, as UTF-8 (a BOM dropped, a bad byte replaced)."""
    text = data.decode("utf-8-sig", errors="replace")
    _Budget(max_chars).take(len(text))
    return text


def _cell(value: object) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def sheets_text(
    tabs: list[tuple[str, list[object]]], max_chars: int = MAX_TEXT_CHARS,
) -> str:
    """Apply one budget across all tabs because a per-tab limit multiplies with sheet count.
    Preserve order and identify empty tabs.
    """
    budget = _Budget(max_chars)
    out = []
    for title, rows in tabs:
        lines = [f"## {title}"]
        budget.take(len(lines[0]) + 2)
        body: list[str] = []
        for row in rows:
            cells = row if isinstance(row, list) else []
            line = "| " + " | ".join(_cell(v) for v in cells) + " |"
            budget.take(len(line) + 1)
            body.append(line)
        while body and not body[-1].replace("|", "").strip():
            body.pop()
        lines += body or ["(empty)"]
        out.append("\n".join(lines))
    return "\n\n".join(out)


def pdf_text(data: bytes, max_chars: int = MAX_TEXT_CHARS) -> str:
    """Extract text by page within a shared limit. Refuse encrypted or malformed documents
    rather than fabricating page contents.
    """
    from pypdf import PdfReader  # deferred: only an open of a PDF pays the import

    budget = _Budget(max_chars)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExternalFileError("refused", NOT_TEXT)
        out = []
        for n, page in enumerate(reader.pages, start=1):
            if n > MAX_PDF_PAGES:
                raise ExternalFileError("refused", TOO_LARGE)
            words = (page.extract_text() or "").strip() or "(no text on this page)"
            budget.take(len(words) + 16)
            out.append(f"## Page {n}\n{words}")
    except (ExternalFileError, MemoryError):
        raise
    except Exception as exc:
        log.info("a PDF could not be read as text: %s", type(exc).__name__)
        raise ExternalFileError("refused", NOT_TEXT) from exc
    return "\n\n".join(out)


# Stream XML under depth and character limits because a full tree can exhaust memory before text
# extraction.

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships}"
#: Real Office files nest a few dozen deep at most.
_MAX_DEPTH = 64
#: The only ZIP methods read. bzip2 and LZMA members are decompressed by
#: `zipfile` whole on each read, past any chunked budget, and Office never writes
#: them.
_ZIP_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})


class _DtdError(Exception):
    """A document type, entity declaration or external entity was met."""


def _refuse(*_args: object) -> None:
    raise _DtdError


class _Reader:
    """What a streaming reader implements. Tags arrive as `uri}local`."""

    def start(self, tag: str, attrs: dict[str, str]) -> None: ...

    def end(self, tag: str) -> None: ...

    def data(self, text: str) -> None: ...


class _Package:
    """An OOXML package. Every member read draws on ONE byte budget, charged
    with the bytes actually decompressed, chunk by chunk; every piece of text
    kept draws on one char budget (`chars`)."""

    def __init__(self, data: bytes, max_bytes: int, max_chars: int) -> None:
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        self._bytes = _Budget(max_bytes)
        self.chars = _Budget(max_chars)

    def stream(self, name: str, reader: _Reader) -> bool:
        """Feed member `name` to `reader`; False when there is no such member."""
        try:
            info = self._zip.getinfo(name.lstrip("/"))
        except KeyError:
            return False
        if info.compress_type not in _ZIP_METHODS:
            raise ExternalFileError("refused", NOT_TEXT)
        depth = 0

        def start(tag: str, attrs: dict[str, str]) -> None:
            nonlocal depth
            depth += 1
            if depth > _MAX_DEPTH:
                raise ExternalFileError("refused", NOT_TEXT)
            reader.start(tag, attrs)

        def end(tag: str) -> None:
            nonlocal depth
            depth -= 1
            reader.end(tag)

        parser = expat.ParserCreate(namespace_separator="}")
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        parser.StartDoctypeDeclHandler = _refuse
        parser.EntityDeclHandler = _refuse
        parser.UnparsedEntityDeclHandler = _refuse
        parser.ExternalEntityRefHandler = _refuse  # type: ignore[assignment]
        parser.SkippedEntityHandler = _refuse
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = reader.data
        try:
            with self._zip.open(info) as member:
                while chunk := member.read(_CHUNK):
                    self._bytes.take(len(chunk))
                    parser.Parse(chunk, False)
                parser.Parse(b"", True)
        except _DtdError:
            raise ExternalFileError("refused", NOT_TEXT) from None
        return True

    def targets(self, rels: str, base: str) -> dict[str, str]:
        """Relationship id -> member name, from a `.rels` part."""
        reader = _Rels(base)
        self.stream(rels, reader)
        return reader.out


class _Rels(_Reader):
    def __init__(self, base: str) -> None:
        self.base = base
        self.out: dict[str, str] = {}

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == f"{_REL}Relationship":
            target = attrs.get("Target", "")
            self.out[attrs.get("Id", "")] = (
                target.lstrip("/") if target.startswith("/") else f"{self.base}/{target}"
            )


class _Text(_Reader):
    """Collects the character data inside `text_tag` elements, charged."""

    def __init__(self, chars: _Budget, text_tag: str) -> None:
        self.chars = chars
        self.text_tag = text_tag
        self.inside = 0
        self.buf: list[str] = []

    def data(self, text: str) -> None:
        if self.inside:
            self.chars.take(len(text))
            self.buf.append(text)

    def take(self) -> str:
        out = "".join(self.buf)
        self.buf = []
        return out


def _office(read: Callable[[_Package], str]) -> Callable[..., str]:
    def run(data: bytes, max_bytes: int, max_chars: int = MAX_TEXT_CHARS) -> str:
        try:
            return read(_Package(data, max_bytes, max_chars))
        except (ExternalFileError, MemoryError):
            # MemoryError is not "not text": it reaches the parse child,
            # which answers it as too large.
            raise
        except Exception as exc:
            log.info("an Office file could not be read as text: %s", type(exc).__name__)
            raise ExternalFileError("refused", NOT_TEXT) from exc
    return run


class _Docx(_Text):
    """Paragraphs as lines; a table row as `| a | b |`. A nested table's
    paragraphs join the cell they sit in, flattened."""

    def __init__(self, chars: _Budget) -> None:
        super().__init__(chars, f"{_W}t")
        self.lines: list[str] = []
        self.cells: list[list[str]] = []   # one row per open table row
        self.cell: list[list[str]] = []    # paragraphs of the open cell, per row

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == self.text_tag:
            self.inside += 1
        elif tag in (f"{_W}tab",):
            self.data_always("\t")
        elif tag in (f"{_W}br", f"{_W}cr"):
            self.data_always("\n")
        elif tag == f"{_W}tr":
            self.cells.append([])
        elif tag == f"{_W}tc":
            self.cell.append([])

    def data_always(self, text: str) -> None:
        self.chars.take(len(text))
        self.buf.append(text)

    def end(self, tag: str) -> None:
        if tag == self.text_tag:
            self.inside = max(0, self.inside - 1)
        elif tag == f"{_W}p":
            text = self.take()
            if self.cell:
                self.cell[-1].append(text)
            else:
                self.lines.append(text)
        elif tag == f"{_W}tc" and self.cell:
            done = _cell(" ".join(self.cell.pop()))
            if self.cells:
                self.cells[-1].append(done)
        elif tag == f"{_W}tr" and self.cells:
            line = "| " + " | ".join(self.cells.pop()) + " |"
            self.chars.take(len(line) + 1)
            if self.cell:
                self.cell[-1].append(line)
            else:
                self.lines.append(line)


def _docx(pkg: _Package) -> str:
    reader = _Docx(pkg.chars)
    if not pkg.stream("word/document.xml", reader):
        raise ExternalFileError("refused", NOT_TEXT)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(reader.lines))


_COLUMN = re.compile(r"[A-Z]{1,3}")


def _column(ref: str) -> int:
    """A cell reference's 0-based column; `ExternalFileError` past XFD."""
    letters = _COLUMN.match(ref or "")
    n = 0
    for ch in letters.group(0) if letters else "":
        n = n * 26 + ord(ch) - 64
    if n > _MAX_COLUMNS:
        raise ExternalFileError("refused", NOT_TEXT)
    return max(n - 1, 0)


class _Shared(_Text):
    def __init__(self, chars: _Budget) -> None:
        super().__init__(chars, f"{_S}t")
        self.strings: list[str] = []

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == self.text_tag:
            self.inside += 1

    def end(self, tag: str) -> None:
        if tag == self.text_tag:
            self.inside = max(0, self.inside - 1)
        elif tag == f"{_S}si":
            self.strings.append(self.take())


class _Book(_Reader):
    def __init__(self) -> None:
        self.sheets: list[tuple[str, str]] = []

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == f"{_S}sheet":
            self.sheets.append((attrs.get("name", "Sheet"), attrs.get(f"{_R}id", "")))


class _Sheet(_Reader):
    """Charge column padding and row delimiters alongside cell contents because even empty rows
    can exhaust the output budget.
    """

    def __init__(self, chars: _Budget, shared: list[str]) -> None:
        self.chars = chars
        self.shared = shared
        self.lines: list[str] = []
        self.row: list[str] = []
        self.kind = ""
        self.col = 0
        self.inside = False
        self.buf: list[str] = []
        self.paid = 0  # chars this row's cells have already charged

    def _take(self, n: int) -> None:
        self.chars.take(n)
        self.paid += n

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == f"{_S}row":
            self.row = []
            self.paid = 0
        elif tag == f"{_S}c":
            self.kind = attrs.get("t", "")
            self.col = _column(attrs.get("r", ""))
            self.buf = []
        elif tag in (f"{_S}v", f"{_S}t"):
            self.inside = True

    def data(self, text: str) -> None:
        if self.inside:
            self._take(len(text))
            self.buf.append(text)

    def end(self, tag: str) -> None:
        if tag in (f"{_S}v", f"{_S}t"):
            self.inside = False
        elif tag == f"{_S}c":
            v = "".join(self.buf)
            if self.kind == "s":
                value = self.shared[int(v)] if v.isdigit() and int(v) < len(self.shared) else ""
            elif self.kind == "b":
                value = "TRUE" if v == "1" else "FALSE"
            else:
                value = v
            gap = self.col - len(self.row)
            # Charged BEFORE the padding exists: each empty cell is " | ".
            # Inline text was charged as it streamed; a shared string is
            # charged at every use, since each use repeats it in the output.
            shared_cost = len(value) if self.kind in ("s", "b") else 0
            self._take(3 * max(gap, 0) + shared_cost + 3)
            if gap > 0:
                self.row += [""] * gap
            self.row.append(_cell(value))
        elif tag == f"{_S}row":
            line = "| " + " | ".join(self.row) + " |"
            self.chars.take(max(len(line) + 1 - self.paid, 0))
            self.lines.append(line)
            self.row = []
            self.paid = 0


def _xlsx(pkg: _Package) -> str:
    book = _Book()
    if not pkg.stream("xl/workbook.xml", book):
        raise ExternalFileError("refused", NOT_TEXT)
    targets = pkg.targets("xl/_rels/workbook.xml.rels", "xl")
    shared = _Shared(pkg.chars)
    pkg.stream("xl/sharedStrings.xml", shared)
    tabs = []
    for name, rel in book.sheets:
        sheet = _Sheet(pkg.chars, shared.strings)
        member = targets.get(rel)
        if member:
            pkg.stream(member, sheet)
        lines = sheet.lines
        while lines and not lines[-1].replace("|", "").strip():
            lines.pop()
        pkg.chars.take(len(name) + 4)
        tabs.append("\n".join([f"## {name}", *(lines or ["(empty)"])]))
    return "\n\n".join(tabs)


class _Deck(_Reader):
    def __init__(self) -> None:
        self.slides: list[str] = []

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == f"{_P}sldId":
            self.slides.append(attrs.get(f"{_R}id", ""))


class _Slide(_Text):
    def __init__(self, chars: _Budget) -> None:
        super().__init__(chars, f"{_A}t")
        self.lines: list[str] = []

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == self.text_tag:
            self.inside += 1

    def end(self, tag: str) -> None:
        if tag == self.text_tag:
            self.inside = max(0, self.inside - 1)
        elif tag == f"{_A}p":
            line = self.take()
            if line.strip():
                self.lines.append(line)


def _pptx(pkg: _Package) -> str:
    deck = _Deck()
    if not pkg.stream("ppt/presentation.xml", deck):
        raise ExternalFileError("refused", NOT_TEXT)
    targets = pkg.targets("ppt/_rels/presentation.xml.rels", "ppt")
    slides = []
    for n, rel in enumerate(deck.slides, start=1):
        slide = _Slide(pkg.chars)
        member = targets.get(rel)
        if member:
            pkg.stream(member, slide)
        text = "\n".join(slide.lines)
        pkg.chars.take(16)
        slides.append(f"## Slide {n}\n{text or '(no text on this slide)'}")
    return "\n\n".join(slides)


docx_text = _office(_docx)
xlsx_text = _office(_xlsx)
pptx_text = _office(_pptx)
