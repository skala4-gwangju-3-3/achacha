"""교수님께 내는 수정대조표(워드 파일)를 만든다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

STATUSES = ("고침", "이미 반영됨", "확인 필요", "미완", "풀지 못함", "해당 없음")
FONT = "맑은 고딕"
PAGE_NOTE = "쪽 번호는 워드에서 확인해 직접 적어 주세요."
COLUMNS = (("번호", 12), ("교수님 의견", 68), ("위치", 35), ("수정 전", 64), ("수정 후", 64), ("상태", 24))  # mm
CONTROL = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]")


@dataclass
class ReportRow:
    no: int | str
    opinion: str
    where: str
    before: str
    after: str
    status: str  # STATUSES 중 하나


def _clean(text) -> str:
    return CONTROL.sub("", str(text))


def _flag(parent, tag: str, **attrs):
    e = OxmlElement(tag)
    for k, v in attrs.items():
        e.set(qn(f"w:{k}"), v)
    parent.append(e)


def _setup(doc):
    doc.settings.element.find(qn("w:zoom")).set(qn("w:percent"), "100")  # python-docx의 기본 틀에 빠져 있는 값
    s = doc.sections[0]
    s.orientation = WD_ORIENT.LANDSCAPE
    s.page_width, s.page_height = Mm(297), Mm(210)
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Mm(15)
    normal = doc.styles["Normal"]
    normal.font.size = Pt(10)
    normal.font.color.rgb = RGBColor(0, 0, 0)
    fonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{key}"), FONT)


def _line(doc, text: str, size: int = 10, bold: bool = False):
    para = doc.add_paragraph()
    if bold:
        para.paragraph_format.space_before = Pt(8)  # 표와 소제목이 붙지 않게
    run = para.add_run(_clean(text))
    run.font.size, run.bold = Pt(size), bold


def _table(doc, rows):
    table = doc.add_table(rows=1 + len(rows), cols=len(COLUMNS), style="Table Grid")
    table.autofit = False
    space = OxmlElement("w:tblCellMar")  # 글이 위아래 선에 붙지 않게
    for side in ("top", "bottom"):
        _flag(space, f"w:{side}", w="45", type="dxa")
    table._tbl.tblPr.find(qn("w:tblLook")).addprevious(space)
    for column, (_, width) in zip(table.columns, COLUMNS):
        column.width = Mm(width)
    values = [[name for name, _ in COLUMNS]]
    for n, r in enumerate(rows):  # 한 의견으로 여러 곳을 고치면 긴 의견을 되풀이하지 않는다
        again = n and (rows[n - 1].no, rows[n - 1].opinion) == (r.no, r.opinion)
        values.append([r.no, "위와 같음" if again else r.opinion, r.where, r.before, r.after, r.status])
    for n, (row, texts) in enumerate(zip(table.rows, values)):
        props = row._tr.get_or_add_trPr()
        _flag(props, "w:cantSplit")  # 한 행이 두 쪽에 나뉘지 않게
        if n == 0:
            _flag(props, "w:tblHeader")  # 쪽마다 머리행 되풀이
        for cell, text, (_, width) in zip(row.cells, texts, COLUMNS):
            cell.width = Mm(width)
            cell.text = _clean(text)
            if n == 0:
                _flag(cell._tc.get_or_add_tcPr(), "w:shd", val="clear", color="auto", fill="D9D9D9")
                cell.paragraphs[0].runs[0].bold = True


def write_report(dst, title, rows, questions, todos) -> None:
    for r in rows:
        if r.status not in STATUSES:
            raise ValueError(f"status는 {', '.join(STATUSES)} 중 하나여야 합니다: {r.status!r}")
    doc = Document()
    _setup(doc)
    _line(doc, title, 16, True)
    _line(doc, PAGE_NOTE)
    _table(doc, rows)
    for heading, items in (("교수님께 여쭤볼 것", questions), ("남은 일", todos)):
        if not items:
            continue
        _line(doc, heading, 12, True)
        for item in items:
            doc.add_paragraph(_clean(item), style="List Bullet")
    doc.save(dst)
