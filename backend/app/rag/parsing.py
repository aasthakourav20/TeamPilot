"""Turn an uploaded file into ordered text units with page and section.

PDF  (pdfplumber): tables become "Header: value; Header: value" lines, one per row, so a
     row stays together in one chunk; headings are found by font size/bold; lines that
     repeat on most pages (headers, footers, page numbers) are dropped.
MD   headings (#, ##, ###) are sections; tables are flattened like PDF tables.
TXT  short ALL-CAPS lines (optionally numbered) are sections.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

ALLOWED_EXTENSIONS = {".pdf": "application/pdf", ".md": "text/markdown",
                      ".markdown": "text/markdown", ".txt": "text/plain"}

BULLET_RE = re.compile(r"^\s*(\(cid:\d+\)|[•●▪◦‣∙·*–-])\s+")
NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+")


class ParseError(ValueError):
    """The file can't be turned into text (broken PDF, scanned images, wrong type).
    The document is marked failed with this message.
    """
    pass


@dataclass
class Unit:
    """A paragraph, list item or table row."""
    text: str
    page: int | None = None
    section: str | None = None


@dataclass
class ParsedDocument:
    """A parsed file: its title (if found), text units in reading order, and page
    count (PDFs only).
    """
    title: str | None
    units: list[Unit] = field(default_factory=list)
    pages: int | None = None


def parse_file(path: str | Path, filename: str) -> ParsedDocument:
    """Parse a stored upload by its extension, drop empty units, and refuse files with
    almost no text (under 20 characters, e.g. scanned PDFs).
    """
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        doc = parse_pdf(path)
    elif ext in (".md", ".markdown"):
        doc = parse_markdown(_read_text(path))
    elif ext == ".txt":
        doc = parse_text(_read_text(path))
    else:
        raise ParseError(f"Unsupported file type '{ext}'. Use PDF, TXT or MD.")
    doc.units = [u for u in doc.units if u.text.strip()]
    if sum(len(u.text) for u in doc.units) < 20:
        raise ParseError("No extractable text found. Scanned PDFs (images) need OCR, "
                         "which is not supported.")
    return doc


def _read_text(path) -> str:
    """Read a text file as UTF-8 (with or without BOM), else UTF-16, else Windows-1252."""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _clean(s: str) -> str:
    """Tidy one unit: one bullet style, no "(cid:N)" glyph codes from PDFs, single spaces."""
    s = BULLET_RE.sub("• ", s)
    s = re.sub(r"\(cid:\d+\)", "", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def _table_rows(rows: list[list[str | None]]) -> list[str]:
    """Flatten a table: each body row becomes 'Header: value; Header: value'."""
    rows = [[re.sub(r"\s+", " ", c or "").strip() for c in r] for r in rows if r]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    if not body:
        return [" | ".join(header)]
    out = []
    for r in body:
        pairs = [f"{h}: {v}" if h else v for h, v in zip(header, r) if v]
        out.append("; ".join(pairs))
    return out


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------
def parse_pdf(path) -> ParsedDocument:
    """Parse a PDF with pdfplumber.

    Font size and bold mark headings, tables are flattened row by row, lines that
    repeat on most pages (headers, footers) are dropped, and lines are joined into
    paragraphs by the vertical gap between them.
    """
    import pdfplumber

    try:
        pdf = pdfplumber.open(path)
    except Exception as e:  # pdfminer raises many types for broken files
        raise ParseError(f"Could not open PDF: {e}") from e
    with pdf:
        meta_title = (pdf.metadata or {}).get("Title")
        pages_lines = []  # per page: list of (kind, top, payload)
        for pno, page in enumerate(pdf.pages, start=1):
            items = []
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]

            def outside(obj, boxes=boxes):
                """True if the object's centre is outside every table (tables are read separately)."""
                cx = (obj["x0"] + obj["x1"]) / 2
                cy = (obj["top"] + obj["bottom"]) / 2
                return not any(x0 <= cx <= x1 and t <= cy <= b for x0, t, x1, b in boxes)

            for line in page.filter(outside).extract_text_lines(return_chars=True):
                chars = [c for c in line["chars"] if c["text"].strip()]
                if not chars:
                    continue
                size = statistics.median(c["size"] for c in chars)
                bold = all("bold" in c["fontname"].lower() for c in chars)
                items.append(("line", line["top"], {"text": line["text"], "size": size,
                                                    "bold": bold, "bottom": line["bottom"]}))
            for t in tables:
                items.append(("table", t.bbox[1], _table_rows(t.extract())))
            items.sort(key=lambda it: it[1])
            pages_lines.append((pno, items))
        n_pages = len(pdf.pages)

    # Lines that repeat on most pages are running headers/footers.
    def norm(s):
        """Key for spotting repeated lines: lower-case, digits replaced, so "Page 3" == "Page 4"."""
        return re.sub(r"\d+", "#", s.strip().lower())
    counts = Counter()
    for _, items in pages_lines:
        counts.update({norm(p["text"]) for kind, _, p in items if kind == "line"})
    repeated = {k for k, c in counts.items() if n_pages >= 3 and c >= 0.6 * n_pages} | \
        {k for k in counts if re.fullmatch(r"(page )?#( of #)?", k)}

    sizes = [p["size"] for _, items in pages_lines for kind, _, p in items
             if kind == "line" and norm(p["text"]) not in repeated]
    body = statistics.mode(round(s, 1) for s in sizes) if sizes else 10

    units: list[Unit] = []
    title, section = None, None
    for pno, items in pages_lines:
        para, last_bottom, gap_ref = [], None, body * 1.6
        def flush():
            """End the current paragraph and store it as a unit."""
            if para:
                units.append(Unit(_clean(" ".join(para)), pno, section))
                para.clear()
        for kind, top, p in items:
            if kind == "table":
                flush()
                units.extend(Unit(row, pno, section) for row in p)
                last_bottom = None
                continue
            text = p["text"].strip()
            if norm(text) in repeated:
                continue
            is_heading = len(text) <= 90 and not text.endswith((".", ",", ";")) and (
                p["size"] >= body * 1.15 or (p["bold"] and len(text) <= 70))
            if is_heading:
                flush()
                if title is None and p["size"] >= body * 1.5:
                    title = text
                else:
                    section = text
                last_bottom = p["bottom"]
                continue
            new_para = (last_bottom is None or top - last_bottom > gap_ref - p["size"]
                        or BULLET_RE.match(text) or NUMBERED_RE.match(text))
            if new_para:
                flush()
            para.append(text)
            last_bottom = p["bottom"]
        flush()
    return ParsedDocument(title=title or meta_title, units=units, pages=n_pages)


# --------------------------------------------------------------------------
# Markdown and plain text
# --------------------------------------------------------------------------
def parse_markdown(text: str) -> ParsedDocument:
    """Parse Markdown: the first '#' heading is the title, other headings are sections,
    tables are flattened, and blank lines or list items start new units.
    """
    units, title, section = [], None, None
    lines = text.splitlines()
    para: list[str] = []

    def flush():
        """End the current paragraph and store it as a unit."""
        if para:
            units.append(Unit(_clean(" ".join(para)), None, section))
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            flush()
            heading = m.group(2).strip().strip("#").strip()
            if len(m.group(1)) == 1 and title is None:
                title = heading
            else:
                section = heading
        elif line.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
                    rows.append([re.sub(r"\*\*|__|`", "", c) for c in cells])
                i += 1
            units.extend(Unit(r, None, section) for r in _table_rows(rows))
            continue
        elif not line.strip():
            flush()
        elif BULLET_RE.match(line) or NUMBERED_RE.match(line):
            flush()
            para.append(line.strip())
        else:
            para.append(line.strip())
        i += 1
    flush()
    for u in units:  # strip inline emphasis
        u.text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), u.text)
        u.text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", u.text)
    return ParsedDocument(title=title, units=units)


SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with"}


def smart_title(text: str) -> str:
    """'TRAVEL AND EXPENSE POLICY' -> 'Travel and Expense Policy'."""
    def cap(w: str) -> str:   # first letter, even after "(" or a number
        return re.sub(r"[a-z]", lambda m: m.group().upper(), w, count=1)
    words = text.lower().split()
    return " ".join(w if i and w in SMALL_WORDS else cap(w) for i, w in enumerate(words))


TXT_HEADING = re.compile(r"^(\d+(\.\d+)*[.)]?\s+)?[A-Z0-9][A-Z0-9 &/,()'\-]{2,80}$")


def parse_text(text: str) -> ParsedDocument:
    """Parse plain text: the first line is the title, short ALL-CAPS lines (optionally
    numbered) are sections, and blank lines or list items start new units.
    """
    lines = text.splitlines()
    nonblank = [l.strip() for l in lines if l.strip()]
    title = nonblank[0] if nonblank and len(nonblank[0]) <= 100 else None
    units, section, para = [], None, []

    def flush():
        """End the current paragraph and store it as a unit."""
        if para:
            units.append(Unit(_clean(" ".join(para)), None, section))
            para.clear()

    skipped_title = False
    for raw in lines:
        line = raw.strip()
        if not skipped_title and title and line == title:
            skipped_title = True
            continue
        if not line:
            flush()
        elif TXT_HEADING.match(line) and any(c.isalpha() for c in line):
            flush()
            section = smart_title(line) if line.isupper() else line
        elif BULLET_RE.match(line) or NUMBERED_RE.match(line):
            flush()
            para.append(line)
        else:
            para.append(line)
    flush()
    return ParsedDocument(title=smart_title(title) if title and title.isupper() else title, units=units)
