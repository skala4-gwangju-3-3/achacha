"""둘째 예시: 설문과 회귀분석을 쓴 학위논문 축약본과 심사위원 의견을 만든다.

사람, 학교, 문헌, 수치는 모두 지어낸 것이다.

  uv run python -m example.thesis.build

글 속 표시: {i:글} 기울임, {fn:번호} 각주, {c:글} 메모를 다는 자리.
"""

import re
from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

HERE = Path(__file__).resolve().parent
MANUSCRIPT, FEEDBACK = HERE / "학위논문_축약본.docx", HERE / "피드백.txt"

TITLE = "대학원생의 시간 관리 행동과 지도교수 의사소통이 학업 소진에 미치는 영향"
HEADER = "대학원생의 학업 소진 (심사용 원고)"
NOTES = {
    1: "학업 번아웃은 외국 문헌의 말을 그대로 옮긴 것으로, 이 논문의 학업 소진과 같은 뜻이다.",
    2: "회수한 312부 가운데 한 번호만 이어서 고른 9부와 문항의 절반 이상을 비운 5부를 뺐다.",
}
BODY = [
    ("center", "가온대학교 대학원 교육학과 한가온"),
    ("h1", "국문초록"),
    ("p", "본 연구는 대학원생의 시간 관리 행동과 지도교수 의사소통이 학업 소진에 어떤 영향을 미치는지 살펴보았다. 이를 위해 가온대학교와 다솜대학교의 대학원생을 대상으로 온라인과 종이 설문을 실시하고 312명의 응답을 분석하였다. 수집한 자료는 기술통계, 상관분석, 다중회귀분석으로 살펴보았다."),
    ("p", "연구 결과는 다음과 같다. 첫째, 시간 관리 행동은 학업 소진을 유의하게 낮추었다({i:β}=-.34, {i:p}<.001). 둘째, 지도교수 의사소통도 학업 소진을 유의하게 낮추었다({i:β}=-.28, {i:p}<.001). 셋째, 성별과 학위 과정은 유의한 영향이 없었다. 두 변수를 포함한 모형은 학업 소진 변량의 26%를 설명하였다. 이 결과는 대학원생의 소진을 줄이려면 개인의 시간 관리와 지도 관계를 함께 살펴야 함을 보여 준다."),
    ("p", "주요어: 대학원생, 학업 소진, 시간 관리 행동, 지도교수 의사소통"),
    ("break", ""),
    ("h1", "Abstract"),
    ("p", "This study examined how time management behavior and communication with advisors affect academic burnout among graduate students. Survey responses from 298 graduate students at two universities were analyzed using descriptive statistics, correlation analysis, and multiple regression."),
    ("p", "The results were as follows. First, time management behavior significantly reduced academic burnout ({i:β} = -.43, {i:p} < .001). Second, communication with advisors also significantly reduced academic burnout ({i:β} = -.28, {i:p} < .001). Third, gender and degree program had no significant effect. The model explained 26% of the variance in academic burnout. These findings suggest that both personal time management and the advising relationship should be considered in order to reduce burnout."),
    ("p", "Keywords: graduate students, academic burnout, time management behavior, advisor communication"),
    ("break", ""),
    ("h1", "제1장 서론"),
    ("h2", "제1절 연구의 필요성"),
    ("p", "대학원생은 수업, 연구, 조교 업무를 함께 맡는 일이 많다. 해야 할 일의 끝이 분명하지 않고 성과가 늦게 나타나기 때문에 지치기 쉽다. 이러한 상태가 이어지면 학업에 대한 흥미를 잃고 스스로를 낮게 평가하게 되는데, 이를 학업 소진이라고 한다. 학업 소진은 논문 진행을 늦추고 학업을 그만두려는 생각으로 이어질 수 있다."),
    ("p", "그동안의 연구는 학부생의 소진을 주로 다루었다. 대학원생은 지도교수와 오랜 기간 일대일로 일한다는 점에서 학부생과 처지가 다르다. 따라서 개인이 시간을 다루는 방식과 함께 지도교수와 주고받는 말의 질을 살펴볼 필요가 있다."),
    ("h2", "제2절 연구 문제"),
    ("p", "본 연구의 가설은 두 가지이다. 가설 1은 시간 관리 행동이 학업 소진을 낮춘다는 것이고, 가설 2는 지도교수 의사소통이 학업 소진을 낮춘다는 것이다."),
    ("h1", "제2장 이론적 배경"),
    ("h2", "제1절 대학원생의 학업 소진"),
    ("p", "학업 소진은 학업에서 오는 부담이 오래 쌓여 몸과 마음이 지친 상태를 말한다. 가상문헌 저자인 나가상(2019)은 학업 소진을 정서적 탈진, 학업에 대한 냉소, 효능감 저하의 세 요인으로 나누었다.{fn:1} 이 가운데 정서적 탈진은 가장 먼저 나타나는 요인으로 알려져 있다. 다가상(2021)은 대학원생의 학업 번아웃이 학위 과정의 중간 시기에 가장 높다고 하였다."),
    ("h2", "제2절 시간 관리 행동"),
    ("p", "시간 관리 행동은 목표를 정하고 순서를 매겨 계획대로 시간을 쓰는 행동이다. 나가상(2019)은 할 일을 작게 나누어 계획하는 학생이 그렇지 않은 학생보다 덜 지친다고 하였다. 계획을 세우면 남은 일의 양을 어림할 수 있어 막연한 불안이 줄어들기 때문이다."),
    ("h2", "제3절 지도교수 의사소통"),
    ("p", "지도교수 의사소통은 학생이 지도교수와 연구의 방향, 진행 상황, 어려움을 터놓고 주고받는 정도를 뜻한다. 라가상(2020)은 되돌려 주는 말이 구체적이고 때맞춰 이루어질수록 학생이 연구를 스스로 이끈다고 느낀다고 하였다. 그러나 이것이 학업 탈진을 얼마나 줄이는지는 충분히 밝혀지지 않았다."),
    ("h1", "제3장 연구 방법"),
    ("h2", "제1절 연구 대상과 자료 수집"),
    ("p", "가온대학교와 다솜대학교의 일반대학원에 다니는 학생을 대상으로 2026년 3월 9일부터 4월 3일까지 설문을 실시하였다. 설문지는 330부를 배포하여 312부를 회수하였으며, 불성실하게 응답한 14부를 제외하고 298명의 자료를 최종 분석에 사용하였다.{fn:2} 분석 대상 가운데 재학생은 289명, 휴학생은 9명이다."),
    ("p", "설문에 앞서 연구의 목적, 응답한 내용의 보관 기간, 언제든 그만둘 수 있다는 점을 알리고 동의를 받았다. 이름과 학번은 묻지 않았다."),
    ("h2", "제2절 측정 도구"),
    ("p", "모든 문항은 5점 척도로 물었다. 시간 관리 행동은 9문항, 지도 소통은 8문항, 학업 소진은 12문항으로 이루어져 있다. 문항은 앞선 연구의 도구를 대학원 상황에 맞게 다듬었고, 전문가 세 명이 내용이 알맞은지 살펴보았다."),
    ("p", "{c:신뢰도(Cronbach의 α)는 시간 관리 행동 .88, 지도교수 의사소통 .89, 학업 소진 .87로 나타났다.} 학업 소진의 평균이 3.5점 이상이면 소진 위험 집단으로 보았다."),
    ("h2", "제3절 분석 방법"),
    ("p", "먼저 응답자의 특성과 주요 변수의 평균을 구하고, 변수 사이의 상관을 살펴보았다. 다음으로 성별과 학위 과정을 통제한 뒤 시간 관리 행동과 지도교수 의사소통이 학업 소진에 미치는 영향을 다중회귀분석으로 검증하였다. 유의수준은 .05로 하였다."),
    ("h1", "제4장 연구 결과"),
    ("h2", "제1절 응답자의 특성"),
    ("p", "응답자의 특성은 <표 1>과 같다. 여성이 167명(56.0%)으로 남성보다 많았고, 석사 과정이 187명(62.8%)이었다. 전일제 학생은 203명(68.1%)이었다."),
    ("cap", "<표 1> 응답자의 특성 (N=298)"),
    ("t", [
        ["구분", "항목", "빈도(명)", "비율(%)"],
        ["성별", "남성", "131", "44.0"], [None, "여성", "167", "56.0"],
        ["학위 과정", "석사", "187", "62.8"], [None, "박사", "111", "37.2"],
        ["나이", "30세 미만", "142", "47.7"], [None, "30세 이상 40세 미만", "108", "36.2"], [None, "40세 이상", "48", "16.1"],
        ["학업 방식", "전일제", "203", "68.1"], [None, "시간제", "95", "31.9"],
    ], [((1, 0), (2, 0)), ((3, 0), (4, 0)), ((5, 0), (7, 0)), ((8, 0), (9, 0))]),
    ("h2", "제2절 주요 변수의 기술통계와 상관"),
    ("p", "주요 변수의 평균과 신뢰도, 상관은 <표 2>와 같다. 학업 소진의 평균은 2.86점({i:SD}=0.71)이었다. 학업 소진은 시간 관리 행동({i:r}=-.43)과 지도교수 의사소통({i:r}=-.39) 모두와 부적 상관을 보였다. 학업 소진의 평균이 3.0점 이상인 소진 위험 집단은 나이가 많을수록 줄어드는 경향이 있었다."),
    ("cap", "<표 2> 주요 변수의 기술통계, 신뢰도, 상관 (N=298)"),
    ("t", [
        ["변수", "평균", "표준편차", "신뢰도", "1", "2", "3"],
        ["1. 시간 관리 행동", "3.42", "0.68", ".88", "1", "", ""],
        ["2. 지도교수 의사소통", "3.57", "0.74", ".91", ".31***", "1", ""],
        ["3. 학업 소진", "2.86", "0.71", ".87", "-.43***", "-.39***", "1"],
    ]),
    ("note", "주. *** p<.001"),
    ("h2", "제3절 가설 검증"),
    ("p", "회귀분석에 앞서 변수들이 서로 지나치게 겹치지 않는지 확인하였다. 분산팽창계수(VIF)는 1.02에서 1.12 사이로 모두 10보다 작아 다중공선성의 문제는 없었다. 더빈-왓슨 값은 1.94로 잔차도 서로 독립이었다."),
    ("p", "회귀분석 결과는 <표 3>과 같다. 모형은 통계적으로 유의하였고({i:F}=25.74, {i:p}<.001), 학업 소진 변량의 26%를 설명하였다. 시간 관리 행동({i:β}=-.34, {i:t}=-6.45, {i:p}<.001)과 지도교수 의사소통({i:β}=-.28, {i:t}=-5.27, {i:p}<.001)은 학업 소진을 유의하게 낮추었다. 따라서 가설 1과 가설 2는 모두 지지되었다. 통제 변수인 성별과 학위 과정은 유의하지 않았다."),
    ("cap", "<표 3> 학업 소진에 대한 다중회귀분석 결과 (N=298)"),
    ("t", [
        ["변수", "B", "SE", "β", "t", "p"],
        ["(상수)", "4.949", "0.241", "", "20.54", "<.001"],
        ["성별(여성=1)", "0.084", "0.070", ".06", "1.20", ".231"],
        ["학위 과정(박사=1)", "0.103", "0.072", ".07", "1.43", ".154"],
        ["시간 관리 행동", "-0.355", "0.055", "-.34", "-6.45", "<.001"],
        ["지도교수 의사소통", "-0.269", "0.051", "-.28", "-5.27", "<.001"],
    ]),
    ("note", "주. R²=.260, 수정된 R²=.250, F=25.74, p<.001. 종속변수는 학업 소진이다."),
    ("h1", "제5장 논의 및 결론"),
    ("h2", "제1절 논의"),
    ("p", "본 연구는 대학원생 312명의 자료를 분석하여 시간 관리 행동과 지도교수 의사소통이 학업 소진을 낮추는지 살펴보았다. 분석 결과 두 변수 모두 학업 번아웃을 유의하게 낮추었으며, 시간 관리 행동의 영향이 조금 더 컸다. 이는 할 일을 나누어 계획하는 학생이 덜 지친다고 한 나가상(2019)의 결과와 같은 방향이다."),
    ("p", "지도교수 의사소통의 영향은 지도 관계가 연구의 진행뿐 아니라 마음의 상태와도 이어져 있음을 보여 준다. 정기적으로 만나 진행 상황을 나누고 구체적인 의견을 주는 것만으로도 막막함을 덜 수 있을 것이다. 성별과 학위 과정에 따른 차이가 없었다는 점은 소진을 특정 집단의 문제로 볼 수 없음을 뜻한다."),
    ("h2", "제2절 결론과 제언"),
    ("p", "대학원생의 학업 탈진을 줄이려면 시간 관리 교육과 지도 문화의 개선이 함께 이루어져야 한다. 대학원은 입학 초기에 시간 관리 과정을 열고, 지도교수와 학생이 만나는 횟수와 방식을 미리 정해 두도록 도울 수 있다."),
    ("p", "본 연구에는 한계가 있다. 한 시점에 모은 자료이므로 원인과 결과를 단정하기 어렵고, 두 학교의 학생만 다루었다. 다음 연구에서는 여러 시점에 걸쳐 자료를 모으고 학교의 범위를 넓힐 필요가 있다."),
    ("h1", "참고문헌"),
    ("ref", "나가상(2019). 학업 소진의 세 요인과 시간 계획. 가상교육연구, 11(2), 1-24."),
    ("ref", "다가상(2021). 대학원생의 학업 번아웃 변화 과정. 가상대학원학보, 5(1), 33-58."),
    ("ref", "라가상(2020). 지도교수의 되돌림 말과 학생의 연구 주도감. 가상교육연구, 12(4), 77-101."),
]
COMMENT = ("심사위원 2", "여기 적은 신뢰도가 표 2와 다릅니다. 표에 맞추세요.")
FEEDBACK_TEXT = """주제가 분명하고 글의 흐름이 좋습니다. 아래 사항을 고쳐 주세요.
1. 분석에 쓴 인원이 곳마다 다릅니다. 연구 방법과 표에 적은 인원으로 맞추세요. (심사위원 1)
2. '학업 소진', '학업 번아웃', '학업 탈진'을 섞어 쓰고 있습니다. '학업 소진'으로 통일하세요. (심사위원 1)
3. 연구 대상은 재학생인데 휴학생 9명이 들어 있습니다. 휴학생을 빼고 다시 분석하세요. (심사위원 1)
4. '지도교수 의사소통'은 길고 낯섭니다. 모두 '지도 소통'으로 줄여 쓰세요. (심사위원 1)
5. 영문초록의 회귀계수가 국문초록과 다릅니다. 확인해서 고치세요. (심사위원 2)
6. 가설 2의 근거가 약합니다. 최근 3년 안에 나온 선행연구를 두 편 이상 더해 보강하세요. (심사위원 2)
7. 다중공선성을 확인했는지 밝히세요. (심사위원 3)
8. 소진 위험 집단을 나누는 기준이 앞뒤가 다릅니다. 하나로 맞추세요. (심사위원 3)
9. '지도교수 의사소통'은 이 분야에서 쓰는 말이니 그대로 두고, 3장의 '지도 소통'을 여기에 맞추세요. (심사위원 3)
"""

# --- 워드 파일 만들기 ---

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MARK = re.compile(r"\{(i|fn|c):([^}]*)\}")


def _font(style, size):
    style.font.name, style.font.size = "Batang", Pt(size)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "바탕")


def _escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _footnotes(d, notes):
    sup = '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
    body = "".join(
        f'<w:footnote w:id="{i}"><w:p><w:r>{sup}<w:footnoteRef/></w:r><w:r><w:rPr><w:sz w:val="17"/></w:rPr>'
        f'<w:t xml:space="preserve"> {_escape(t)}</w:t></w:r></w:p></w:footnote>'
        for i, t in notes.items()
    )
    xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes {NS}>'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
        f"{body}</w:footnotes>"
    )
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
    d.part.relate_to(Part(PackURI("/word/footnotes.xml"), kind, xml.encode(), d.part.package), RT.FOOTNOTES)


def _fill(d, p, text, comment, size=None):
    at = 0
    for m in [*MARK.finditer(text), None]:
        plain = text[at : m.start() if m else len(text)]
        runs = [p.add_run(plain)] if plain else []
        if m:
            at = m.end()
            if m[1] == "fn":
                r = p.add_run()
                r.font.superscript = True
                ref = OxmlElement("w:footnoteReference")
                ref.set(qn("w:id"), m[2])
                r._r.append(ref)
            else:
                r = p.add_run(m[2])
                r.italic = True if m[1] == "i" else None
                runs.append(r)
                if m[1] == "c":
                    d.add_comment(runs=r, text=comment[1], author=comment[0], initials="심")
        for r in runs:
            if size:
                r.font.size = Pt(size)


def _table(d, rows, merges):
    t = d.add_table(len(rows), len(rows[0]), style="Table Grid")
    t.alignment = 1
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            cell = t.cell(r, c)
            if text is None:  # 합쳐질 칸
                continue
            p = cell.paragraphs[0]
            p.paragraph_format.line_spacing = 1.1
            p.paragraph_format.space_after = Pt(1)
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT if len(text) > 14 else WD_ALIGN_PARAGRAPH.CENTER
            _fill(d, p, text, None, 9)
    for (r1, c1), (r2, c2) in merges:
        t.cell(r1, c1).merge(t.cell(r2, c2))


def write(path, title, body, notes=None, comment=None, header=""):
    """body는 (종류, 값) 목록. 종류: h1 h2 h3 p(본문) q(인용문) cap t note ref center break"""
    d = docx.Document()
    s = d.sections[0]
    s.page_width, s.page_height = Cm(21), Cm(29.7)
    s.left_margin = s.right_margin = Cm(3)
    s.top_margin = s.bottom_margin = Cm(2.8)
    for name, size in (("Normal", 10.5), ("Title", 17), ("Heading 1", 14), ("Heading 2", 12), ("Heading 3", 11), ("Caption", 9.5)):
        _font(d.styles[name], size)
        d.styles[name].font.color.rgb = docx.shared.RGBColor(0, 0, 0)
    d.styles["Normal"].paragraph_format.line_spacing = 1.6
    if notes:
        _footnotes(d, notes)
    s.header.paragraphs[0].text = header
    f = s.footer.paragraphs[0]
    f.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "1"
    r.append(t)
    field.append(r)
    f._p.append(field)
    d.add_paragraph(title, style="Title").alignment = WD_ALIGN_PARAGRAPH.CENTER
    new_page = False
    for item in body:
        kind, value = item[0], item[1]
        if kind == "t":
            _table(d, value, item[2] if len(item) > 2 else [])
        elif kind in ("h1", "h2", "h3"):
            h = d.add_heading(value, int(kind[1]))
            h.paragraph_format.page_break_before, new_page = new_page, False
        elif kind == "break":  # 다음 제목부터 새 쪽
            gap = d.add_paragraph().paragraph_format
            gap.line_spacing, gap.space_after = Pt(1), Pt(0)
            new_page = True
        else:
            p = d.add_paragraph(style="Caption" if kind == "cap" else None)
            pf = p.paragraph_format
            if kind in ("cap", "center"):
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                pf.keep_with_next = kind == "cap"
            elif kind == "q":
                pf.left_indent = pf.right_indent = Cm(1)
            elif kind == "ref":
                pf.left_indent, pf.first_line_indent = Cm(1), Cm(-1)
            elif kind == "p":
                pf.first_line_indent = Cm(0.35)
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _fill(d, p, value, comment, 9 if kind == "note" else None)
    d.save(str(path))


def build() -> None:
    write(MANUSCRIPT, TITLE, BODY, NOTES, COMMENT, HEADER)
    FEEDBACK.write_text(FEEDBACK_TEXT, "utf-8")


if __name__ == "__main__":
    build()
    print("만들었습니다:", MANUSCRIPT.name, FEEDBACK.name)
