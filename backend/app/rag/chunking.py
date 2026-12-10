"""Group parsed units into chunks for embedding.

- Chunks never cross a section boundary, so a citation points at one section.
- Target ~900 characters; a unit longer than the hard limit is split on sentences.
- Consecutive chunks of a section overlap by the last unit (if it is short), so a
  rule split across two chunks is still readable in either.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .parsing import ParsedDocument, Unit

TARGET_CHARS = 900
MAX_CHARS = 1400
OVERLAP_MAX = 250


@dataclass
class Chunk:
    """One piece of a document, stored as one row of document_chunks."""
    index: int
    content: str
    page: int | None
    section: str | None

    def embedding_text(self, title: str | None) -> str:
        """What gets embedded: the content plus where it sits in the document."""
        where = " > ".join(x for x in (title, self.section) if x)
        return f"{where}\n{self.content}" if where else self.content


def _split_long(u: Unit) -> list[Unit]:
    """Split a unit longer than MAX_CHARS at sentence ends into ~TARGET_CHARS parts;
    a single huge sentence is cut every MAX_CHARS characters.
    """
    if len(u.text) <= MAX_CHARS:
        return [u]
    parts, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", u.text):
        if cur and len(cur) + len(sent) + 1 > TARGET_CHARS:
            parts.append(cur)
            cur = ""
        while len(sent) > MAX_CHARS:            # one enormous "sentence"
            parts.append(sent[:MAX_CHARS])
            sent = sent[MAX_CHARS:]
        cur = f"{cur} {sent}".strip()
    if cur:
        parts.append(cur)
    return [Unit(p, u.page, u.section) for p in parts]


def chunk_document(doc: ParsedDocument) -> list[Chunk]:
    """Group a parsed document's units into chunks.

    A chunk ends at a section change or near TARGET_CHARS. The next chunk starts
    with the previous chunk's last unit when that unit is short (the overlap).
    """
    units = [s for u in doc.units for s in _split_long(u)]
    chunks: list[Chunk] = []
    cur: list[Unit] = []

    def emit():
        """Close the current chunk, if any, and give it the next index."""
        if cur:
            chunks.append(Chunk(len(chunks), "\n".join(u.text for u in cur), cur[0].page, cur[0].section))

    for u in units:
        if cur and u.section != cur[0].section:
            emit()
            cur = []
        size = sum(len(x.text) + 1 for x in cur)
        if cur and size + len(u.text) > TARGET_CHARS:
            emit()
            tail = cur[-1]
            cur = [tail] if len(tail.text) <= OVERLAP_MAX and len(tail.text) + len(u.text) <= MAX_CHARS else []
        cur.append(u)
    emit()
    return chunks
