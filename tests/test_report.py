import pytest
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn

from doejipi.report import PAGE_NOTE, STATUSES, ReportRow, write_report

ROWS = [
    ReportRow(1, "인원을 확인하세요", "3장 2절", "120명", "118명", "고침"),
    ReportRow(2, "표를 다시\n보세요", "표 1", "", "제어\x0b문자", "확인 필요"),
]


def test_layout_and_content(tmp_path):
    path = tmp_path / "r.docx"
    write_report(path, "수정대조표", ROWS, ["분석 대상은 누구인가요?"], ["표 2 다시 계산"])
    d = Document(path)
    s = d.sections[0]
    assert s.orientation == WD_ORIENT.LANDSCAPE
    assert (round(s.page_width.mm), round(s.page_height.mm)) == (297, 210)
    fonts = d.styles["Normal"].element.rPr.rFonts
    assert fonts.get(qn("w:eastAsia")) == fonts.get(qn("w:ascii")) == "맑은 고딕"

    table = d.tables[0]
    assert [c.text for c in table.rows[0].cells] == ["번호", "교수님 의견", "위치", "수정 전", "수정 후", "상태"]
    assert [c.text for c in table.rows[2].cells] == ["2", "표를 다시\n보세요", "표 1", "", "제어문자", "확인 필요"]
    assert table.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    assert table.rows[1]._tr.trPr.find(qn("w:tblHeader")) is None
    assert all(row._tr.trPr.find(qn("w:cantSplit")) is not None for row in table.rows)

    lines = [p.text for p in d.paragraphs]
    assert lines == ["수정대조표", PAGE_NOTE, "교수님께 여쭤볼 것", "분석 대상은 누구인가요?", "남은 일", "표 2 다시 계산"]
    body = [el.tag for el in d.element.body]
    assert body.index(qn("w:tbl")) == 2  # 안내문은 표 위에


def test_empty_lists_have_no_heading(tmp_path):
    path = tmp_path / "r.docx"
    write_report(path, "수정대조표", [], [], [])
    assert [p.text for p in Document(path).paragraphs] == ["수정대조표", PAGE_NOTE]


def test_unknown_status(tmp_path):
    with pytest.raises(ValueError):
        write_report(tmp_path / "r.docx", "t", [ReportRow(1, "", "", "", "", "완료")], [], [])
    assert not (tmp_path / "r.docx").exists()


def test_모든_상태를_받고_같은_의견은_한_번만_적는다(tmp_path):
    path = tmp_path / "r.docx"
    rows = [ReportRow(i, f"의견 {i}", "", "", "", s) for i, s in enumerate(STATUSES)]
    rows += [ReportRow(9, "용어를 통일하세요", "1장", "가", "나", "고침"), ReportRow(9, "용어를 통일하세요", "2장", "가", "나", "고침"), ReportRow("-", "잘 썼습니다", "", "", "", "해당 없음"), ReportRow("-", "수고했습니다", "", "", "", "해당 없음")]
    write_report(path, "수정대조표", rows, [], [])
    got = [[c.text for c in row.cells] for row in Document(path).tables[0].rows][1:]
    assert [x[5] for x in got[:len(STATUSES)]] == list(STATUSES)
    assert [(x[0], x[1], x[2]) for x in got[len(STATUSES):]] == [("9", "용어를 통일하세요", "1장"), ("9", "위와 같음", "2장"), ("-", "잘 썼습니다", ""), ("-", "수고했습니다", "")]


def test_화면_배율_값이_들어_있다(tmp_path):
    path = tmp_path / "r.docx"
    write_report(path, "수정대조표", ROWS, [], [])
    assert Document(path).settings.element.find(qn("w:zoom")).get(qn("w:percent")) == "100"
