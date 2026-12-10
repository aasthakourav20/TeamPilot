import pytest

from app.rag.chunking import MAX_CHARS, chunk_document
from app.rag.parsing import ParsedDocument, ParseError, Unit, parse_file, parse_markdown, parse_text
from conftest import DOCS


def parse(name):
    return parse_file(DOCS / name, name)


def test_leave_policy_pdf():
    d = parse("Leave_Policy.pdf")
    assert d.title == "Leave Policy" and d.pages == 4
    texts = [u.text for u in d.units]
    # Footer ("... Internal", "Page N") repeated on every page is gone.
    assert not any("Internal" in t or t.startswith("Page ") for t in texts)
    # Table rows stay whole, with their headers.
    sl = next(u for u in d.units if u.text.startswith("Leave type: Sick Leave"))
    assert "Days per year: 12" in sl.text and sl.section == "3. Leave entitlements" and sl.page == 1
    # Bullets are kept as separate units, with their section and page.
    cl = next(u for u in d.units if "at most 3 consecutive working days" in u.text)
    assert cl.section == "5. Casual Leave (CL)" and cl.page == 2 and cl.text.startswith("• ")


def test_product_manual_pdf_sla_table():
    d = parse("FlowDesk_Product_Manual.pdf")
    row = next(u for u in d.units if u.text.startswith("Priority: High"))
    assert row.text == "Priority: High; First response: 4 hours; Resolution: 1 business day"
    assert row.section == "4. SLA policies"


def test_markdown_sections_and_emphasis():
    d = parse("WFH_Policy.md")
    assert d.title == "Work From Home Policy"
    u = next(u for u in d.units if "2 days per week" in u.text)
    assert u.section == "3. How many WFH days" and "**" not in u.text and u.page is None


def test_text_sections():
    d = parse("Travel_and_Expense_Policy.txt")
    assert d.title == "Travel and Expense Policy"
    u = next(u for u in d.units if "INR 1,500 per day" in u.text)
    assert u.section == "5. Daily Allowance (Per Diem)"


def test_markdown_table_flattened():
    d = parse_markdown("# T\n\n## Limits\n\n| Item | Limit |\n|---|---|\n| Hotel | **INR 7,000** |\n")
    assert [u.text for u in d.units] == ["Item: Hotel; Limit: INR 7,000"]


def test_scanned_or_empty_pdf_fails(tmp_path):
    from reportlab.pdfgen import canvas
    p = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(p))
    c.rect(100, 100, 300, 300, fill=1)   # a "picture", no text
    c.save()
    with pytest.raises(ParseError, match="No extractable text"):
        parse_file(p, "scan.pdf")


def test_broken_pdf_and_unsupported_type(tmp_path):
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"%PDF-1.4 garbage")
    with pytest.raises(ParseError):
        parse_file(p, "bad.pdf")
    with pytest.raises(ParseError, match="Unsupported"):
        parse_file(p, "bad.docx")


def test_text_encodings(tmp_path):
    p = tmp_path / "x.txt"
    p.write_bytes("POLICY\n\nCafé allowance is INR 300 per day for everyone.".encode("cp1252"))
    assert "Café" in parse_text(p.read_bytes().decode("cp1252")).units[0].text
    assert "Café" in parse_file(p, "x.txt").units[0].text


@pytest.mark.parametrize("name", ["Leave_Policy.pdf", "HR_Handbook.pdf", "FlowDesk_Product_Manual.pdf",
                                  "WFH_Policy.md", "Travel_and_Expense_Policy.txt"])
def test_chunks_respect_sections_and_size(name):
    d = parse(name)
    chunks = chunk_document(d)
    assert chunks and all(len(c.content) <= MAX_CHARS + 300 for c in chunks)
    assert [c.index for c in chunks] == list(range(len(chunks)))
    for c in chunks:   # every line of a chunk comes from the chunk's section
        assert all(u.section == c.section for u in d.units if u.text in c.content.split("\n"))
    assert chunks[0].embedding_text(d.title).startswith(d.title)


def test_long_paragraph_is_split():
    long = " ".join(f"Sentence number {i} explains a rule." for i in range(200))
    chunks = chunk_document(ParsedDocument("T", [Unit(long, 1, "S")]))
    assert len(chunks) > 3 and all(len(c.content) <= MAX_CHARS + 300 for c in chunks)
