"""제목 스타일 없이 글자만 굵게 한 원고."""
from test_docx import make, p, r

from doejipi.docx_read import read_docx


BOLD = "<w:b/>"
PROSE = "The draft describes how the data were gathered and checked."


def test_굵은_한_줄이_절을_나누고_문단_좌표는_그대로다(tmp_path):
    src = make(tmp_path, p(r("Abstract", BOLD)) + p(r(PROSE))
               + p(r("Present", BOLD), r(" "), r("study", '<w:b w:val="true"/>')) + p(r(PROSE))
               + p(r("Methods", BOLD)) + p(r("Participants", BOLD)) + p(r(PROSE))
               + p(r("How did participants describe their experience?", BOLD)) + p(r(PROSE)))
    blocks = read_docx(src).blocks
    assert [(b.id, b.kind, b.text, b.section) for b in blocks] == [
        ("p0", "heading", "Abstract", ()),
        ("p1", "para", PROSE, ("Abstract",)),
        ("p2", "heading", "Present study", ()),
        ("p3", "para", PROSE, ("Present study",)),
        ("p4", "heading", "Methods", ()),
        ("p5", "heading", "Participants", ()),
        ("p6", "para", PROSE, ("Participants",)),
        ("p7", "heading", "How did participants describe their experience?", ()),
        ("p8", "para", PROSE, ("How did participants describe their experience?",)),
    ]


def test_강조_저자_캡션_목록_표_서식만_굵은_줄은_제목이_아니다(tmp_path):
    mark_only = '<w:pPr><w:rPr><w:b/></w:rPr></w:pPr>'
    author_flag = '<w:b/><w:vertAlign w:val="superscript"/>'
    list_prop = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
    style_only = '<w:rStyle w:val="Strong"/>'
    cases = [p(r("This result was surprising.", BOLD)), p(r("We found a difference", BOLD)),
             p(r("표 1. 응답 결과", BOLD)), p(r("[Table 1 here]", BOLD)),
             p(r("□ 검토 항목", BOLD)), p(r("◦ 다음 항목", BOLD)), p(r("a) Options", BOLD)),
             p(r("1. First item", BOLD)) + p(r("2. Second item", BOLD)),
             p(list_prop, r("Automatic bullet", BOLD)),
             p('<w:pPr><w:pStyle w:val="ListBullet"/></w:pPr>', r("Inherited bullet", BOLD)),
             p(r("Corresponding author: Jane Doe", BOLD)), p(r("Jane Doe", BOLD), r("1", author_flag)),
             p(mark_only, r("Only the mark")), p(r("Style alone", style_only)),
             p(r("Only ", BOLD), r("partly bold", '<w:b w:val="off"/>')),
             p(r("Two", BOLD), "<w:r><w:br/></w:r>", r("lines", BOLD)),
             p(r("Did the sample change?", BOLD)), p(r("Long " * 22 + "title", BOLD))]
    table = f'<w:tbl><w:tr><w:tc>{p(r("Bold cell", BOLD))}{p(r(PROSE))}</w:tc></w:tr></w:tbl>'
    src = make(tmp_path, p(r("Jane Doe", BOLD)) + p(r(PROSE)) + p(r("Methods", BOLD)) + p(r(PROSE))
               + "".join(c + p(r(PROSE)) for c in cases)
               + p(r("Before a table", BOLD)) + table + p(r(PROSE)) + p(r("No text follows", BOLD)))
    doc = read_docx(src)
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["Methods"]
    kinds = {b.text: b.kind for b in doc.blocks}
    assert kinds["표 1. 응답 결과"] == kinds["[Table 1 here]"] == "caption"
    assert kinds["Bold cell"] == "cell"
    assert doc.blocks[-1].section == ("Methods",)


def test_정식_제목이_둘이면_굵은_줄_추정을_쓰지_않는다(tmp_path):
    def build(doc):
        doc.add_heading("Research design", 1)
        doc.add_paragraph(PROSE)
        doc.add_paragraph().add_run("Sampling frame").bold = True
        doc.add_paragraph(PROSE)
        doc.add_heading("Observed outcomes", 2)
        doc.add_paragraph(PROSE)

    blocks = read_docx(make(tmp_path, build=build)).blocks
    assert [(b.kind, b.section) for b in blocks] == [
        ("heading", ()), ("para", ("Research design",)), ("para", ("Research design",)),
        ("para", ("Research design",)), ("heading", ("Research design",)),
        ("para", ("Research design", "Observed outcomes")),
    ]
