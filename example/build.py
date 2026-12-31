"""예시 원고와 피드백을 만든다. 내용은 모두 지어낸 것이다.

  uv run python -m example.build
"""

from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt

HERE = Path(__file__).resolve().parent
MANUSCRIPT, FEEDBACK = HERE / "캡스톤_보고서.docx", HERE / "피드백.txt"

COMMENT_AT = "평균이 3.5점 이상이면 만족한 것으로 해석하였다."
COMMENT = "2.2절에는 4.0점으로 적혀 있습니다. 어느 기준으로 할지 저와 정하고 고치세요."

FEEDBACK_TEXT = """전체 흐름이 지난번보다 훨씬 좋아졌습니다.
1. 분석 인원이 표와 본문이 다릅니다. 표에 맞추세요.
2. 4학년 응답자 가운데 5명은 시범 운영을 도운 학생이니 빼고 다시 보세요.
3. '대기 시간', '기다리는 시간', '웨이팅 시간'을 섞어 쓰고 있습니다. '대기 시간'으로 통일하세요.
4. 설문을 언제 했는지 적으세요.
5. 대기 시간이 몇 퍼센트 줄었는지 초록에도 넣으세요.
"""

TITLE = "교내 식당 줄 안내 앱 「한줄」의 설계와 사용자 평가"
BODY = [
    ("h1", "초록"),
    ("p", "점심시간의 교내 식당은 줄이 길어 이용자가 불편을 겪는다. 본 연구는 식당별 줄의 길이를 알려 주는 앱 「한줄」을 만들고, 가온대학교 학생 120명을 분석하여 효과를 살펴보았다. 앱을 쓴 뒤 평균 대기 시간은 14.2분에서 9.6분으로 줄었다."),
    ("h1", "1. 서론"),
    ("p", "가온대학교에는 식당이 세 곳 있으나 이용자는 한곳에 몰린다. 어느 식당의 줄이 짧은지 가 보기 전에는 알 수 없기 때문이다."),
    ("p", "김가온(2023)은 기다리는 시간을 미리 알려 주는 것만으로도 이용자의 불만이 줄어든다고 하였다. 이 연구는 그 결과를 교내 식당에 적용해 본다."),
    ("h1", "2. 연구 방법"),
    ("h2", "2.1 앱의 구성"),
    ("p", "「한줄」은 식당 입구에서 센 사람 수로 웨이팅 시간을 계산해 보여 준다. 계산한 값은 1분마다 새로 고친다."),
    ("h2", "2.2 설문"),
    ("p", "설문은 2026년 10월 12일부터 10월 23일까지 점심시간 120분 동안 식당 앞에서 진행하였다. 설문지 150부를 나누어 주고 120부를 돌려받았으며, 빈칸이 많은 2부를 뺀 118명의 응답을 분석하였다."),
    ("p", "만족도는 5점 척도로 물었고, 평균이 4.0점 이상이면 만족한 것으로 보았다."),
    ("h1", "3. 연구 결과"),
    ("h2", "3.1 응답자 특성"),
    ("p", "응답자의 학년과 성별은 표 1과 같다."),
    ("cap", "표 1. 응답자 특성 (N=118)"),
    ("t", [["구분", "항목", "인원(명)", "비율(%)"], ["학년", "1학년", "28", "23.7"], ["학년", "2학년", "33", "28.0"], ["학년", "3학년", "35", "29.7"], ["학년", "4학년", "22", "18.6"], ["합계", "", "118", "100.0"]]),
    ("h2", "3.2 줄 서는 시간의 변화"),
    ("p", "앱을 쓰기 전과 쓴 뒤에 식당에서 줄을 선 시간을 비교하였다. 평균은 14.2분에서 9.6분으로 줄었고, 이 차이는 통계적으로 유의하였다(t=11.48, p<.001)."),
    ("cap", "표 2. 앱 사용 전후의 대기 시간"),
    ("t", [["구분", "N", "평균(분)", "표준편차"], ["사용 전", "118", "14.2", "4.1"], ["사용 후", "118", "9.6", "3.5"]]),
    ("h2", "3.3 만족도"),
    ("p", "앱의 만족도는 표 3과 같다. " + COMMENT_AT + " 세 항목 가운데 화면 보기 편함이 가장 높았다."),
    ("cap", "표 3. 항목별 만족도"),
    ("t", [["항목", "평균", "표준편차"], ["화면 보기 편함", "4.21", "0.66"], ["정보의 정확성", "3.72", "0.81"], ["다시 쓸 뜻", "4.05", "0.74"]]),
    ("h1", "4. 결론"),
    ("p", "학생 백이십 명의 응답을 분석한 결과, 줄의 길이를 미리 알려 주면 기다리는 시간이 줄어드는 것을 확인하였다. 이는 김가온(2023)의 결과와 같은 방향이다."),
    ("p", "다만 한 학교의 식당 세 곳만 살펴본 점은 이 연구의 한계이다."),
    ("h1", "참고문헌"),
    ("p", "김가온(2023). 대기 정보 제공이 이용자 불만에 미치는 영향. 가온학회지, 12(3), 1-20."),
]


def _font(style, size: float) -> None:
    style.font.name, style.font.size = "Malgun Gothic", Pt(size)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "맑은 고딕")


def build() -> None:
    d = docx.Document()
    for name, size in (("Normal", 10.5), ("Title", 18), ("Heading 1", 14), ("Heading 2", 12), ("Caption", 9.5)):
        _font(d.styles[name], size)
    d.add_paragraph(TITLE, style="Title")
    for kind, value in BODY:
        if kind == "t":
            t = d.add_table(len(value), len(value[0]), style="Table Grid")
            for r, row in enumerate(value):
                for c, text in enumerate(row):
                    t.cell(r, c).text = text
            d.add_paragraph()
        elif kind in ("h1", "h2"):
            d.add_heading(value, int(kind[1]))
        elif kind == "cap":
            d.add_paragraph(value, style="Caption").alignment = WD_ALIGN_PARAGRAPH.CENTER
        else:
            p = d.add_paragraph()
            head, mark, tail = value.partition(COMMENT_AT)
            p.add_run(head)
            if mark:
                run = p.add_run(mark)
                p.add_run(tail)
                d.add_comment(runs=run, text=COMMENT, author="지도교수", initials="교")
    d.save(str(MANUSCRIPT))
    FEEDBACK.write_text(FEEDBACK_TEXT, "utf-8")


if __name__ == "__main__":
    build()
    print("만들었습니다:", MANUSCRIPT.name, FEEDBACK.name)
