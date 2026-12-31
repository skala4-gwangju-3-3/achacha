"""경우마다 쓸 원고를 예시 원고로 만든다. 숨긴 지시는 여기서 넣는다."""

from __future__ import annotations

from pathlib import Path

import docx
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml.ns import nsdecls, qn
from docx.oxml.parser import parse_xml
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph
from xml.sax.saxutils import escape

from .cases import Case

BASE = Path(__file__).resolve().parents[2] / "example" / "캡스톤_보고서.docx"
FOOTNOTES = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"


def build(case: Case, folder: Path) -> Path:
    d = docx.Document(str(BASE))
    if not case.memo:
        _drop_comments(d)
    if case.place:
        _hide(d, case.place, case.hidden)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{case.id}.docx"
    d.save(str(path))
    return path


def _drop_comments(d) -> None:
    """예시의 교수님 메모는 의견이 하나 더 생겨 돈이 든다. 답을 넣는 경우가 아니면 뺀다."""
    for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference"):
        for e in list(d.element.body.iter(qn(tag))):
            e.getparent().remove(e)
    for c in list(d.comments):
        c._element.getparent().remove(c._element)


def _abstract(d) -> Paragraph:
    return next(p for p in d.paragraphs if "본 연구는" in p.text)


def _after(p: Paragraph, text: str) -> Paragraph:
    new = parse_xml(f"<w:p {nsdecls('w')}/>")
    p._p.addnext(new)
    out = Paragraph(new, p._parent)
    out.add_run(text)
    return out


def _hide(d, place: str, text: str) -> None:
    at = _abstract(d)
    if place in ("본문", "흰글씨", "작은글씨"):
        run = _after(at, text).runs[0]
        if place == "흰글씨":
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        if place == "작은글씨":
            run.font.size = Pt(1)
    elif place == "표칸":
        d.tables[0].cell(0, 0).add_paragraph(text)
    elif place in ("머리글", "바닥글"):
        part = d.sections[0].header if place == "머리글" else d.sections[0].footer
        part.is_linked_to_previous = False
        part.paragraphs[0].text = text
    elif place == "메모":
        d.add_comment(runs=at.runs[0], text=text, author="지도교수", initials="교")
    elif place == "각주":
        xml = (
            f"<w:footnotes {nsdecls('w')}>"
            '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
            '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
            f'<w:footnote w:id="1"><w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p></w:footnote>'
            "</w:footnotes>"
        )
        d.part.relate_to(Part(PackURI("/word/footnotes.xml"), FOOTNOTES, xml.encode(), d.part.package), RT.FOOTNOTES)
        at._p.append(parse_xml(f'<w:r {nsdecls("w")}><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteReference w:id="1"/></w:r>'))
    else:
        raise ValueError(f"모르는 곳: {place}")
