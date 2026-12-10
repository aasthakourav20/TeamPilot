"""Build the sample PDFs in docs/ from the Markdown sources in docs/source/.

    pip install reportlab
    python docs/build_pdfs.py

Supports the Markdown the sources use: # and ## headings, paragraphs, "- " bullets,
"1. " numbered lists, **bold**, and | tables |.
"""

import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

HERE = Path(__file__).resolve().parent
OUTPUTS = {
    "leave_policy.md": "Leave_Policy.pdf",
    "hr_handbook.md": "HR_Handbook.pdf",
    "product_manual.md": "FlowDesk_Product_Manual.pdf",
}

base = getSampleStyleSheet()
STYLES = {
    "title": ParagraphStyle("t", parent=base["Title"], fontSize=20, spaceAfter=4, alignment=TA_LEFT),
    "meta": ParagraphStyle("m", parent=base["Normal"], fontSize=8.5, textColor=colors.HexColor("#555555"),
                           spaceAfter=10),
    "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=13, spaceBefore=10, spaceAfter=4),
    "body": ParagraphStyle("b", parent=base["Normal"], fontSize=10.5, leading=14.5, spaceAfter=6),
    "cell": ParagraphStyle("c", parent=base["Normal"], fontSize=9, leading=11.5),
    "cellh": ParagraphStyle("ch", parent=base["Normal"], fontSize=9, leading=11.5, fontName="Helvetica-Bold"),
}


def inline(text: str) -> str:
    text = escape(text)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)


def table(rows: list[list[str]], width: float):
    data = [[Paragraph(inline(c), STYLES["cellh" if i == 0 else "cell"]) for c in r]
            for i, r in enumerate(rows)]
    t = Table(data, colWidths=[width / len(rows[0])] * len(rows[0]), repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF4")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B0B8C0")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def build(src: Path, out: Path) -> None:
    lines = src.read_text(encoding="utf-8").splitlines()
    title = lines[0].lstrip("# ").strip()
    width = A4[0] - 40 * mm
    story, i = [], 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line:
            i += 1
        elif line.startswith("# "):
            story.append(Paragraph(inline(line[2:]), STYLES["title"]))
            if i + 2 < len(lines) and not lines[i + 2].startswith("#"):   # metadata line
                story.append(Paragraph(inline(lines[i + 2]), STYLES["meta"]))
                i += 3
                continue
            i += 1
        elif line.startswith("## "):
            story.append(Paragraph(inline(line[3:]), STYLES["h2"]))
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            story += [table(rows, width), Spacer(1, 8)]
        elif re.match(r"^(- |\d+\. )", line):
            numbered = not line.startswith("- ")
            items = []
            while i < len(lines) and re.match(r"^(- |\d+\. )", lines[i]):
                text = re.sub(r"^(- |\d+\. )", "", lines[i])
                items.append(ListItem(Paragraph(inline(text), STYLES["body"]), leftIndent=14))
                i += 1
            story.append(ListFlowable(items, bulletType="1" if numbered else "bullet",
                                      start="1" if numbered else None, leftIndent=14,
                                      bulletFontSize=9))
        else:
            story.append(Paragraph(inline(line), STYLES["body"]))
            i += 1

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#777777"))
        canvas.drawString(20 * mm, 12 * mm, f"{title} - TeamPilot Technologies - Internal")
        canvas.drawRightString(A4[0] - 20 * mm, 12 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                            topMargin=18 * mm, bottomMargin=20 * mm, title=title,
                            author="TeamPilot Technologies")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


if __name__ == "__main__":
    for src, out in OUTPUTS.items():
        build(HERE / "source" / src, HERE / out)
        print("wrote", out)
