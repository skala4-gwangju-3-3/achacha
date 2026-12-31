import time
from dataclasses import dataclass, replace
from decimal import Decimal

import pytest
from samples import make, survey

from doejipi.schema import Answer, Block, Change, Document, Edit, Opinion, Quote, Source, SpotAnswer, Submission, Todo
from doejipi.tools import Tools
from doejipi.verify import Calculation, Context, _broken_sums, after, bundles, check, combine, locate, recalc_todos, reference_issues

ALIGN = "분석 인원이 표와 본문이 다릅니다. 표에 맞추세요."
DROP = "4학년 응답 5명도 빼고 다시 보세요."


def ctx(text=ALIGN, doc=None, read_all=True):
    doc = doc or survey()
    return Context(doc, Opinion("o1", text), read={b.id for b in doc.blocks} if read_all else set())


def edit(block, old, new, *sources):
    return Edit(block, -1, -1, old, new, [Source(*s) for s in sources])


def codes(result):
    return [i.code for i in result.issues]


TABLE = ("block", "t1r4c2p0", "118")


def spot(block, text):
    s = survey().get(block).text.index(text)
    return f"{block}:{s}-{s + len(text)}"


KEEP = [SpotAnswer(spot("p3", "120"), "keep", "회수한 부수라 분석 인원이 아니다"), SpotAnswer(spot("p3", "80.0"), "keep", "회수율이다")]


def align(**kw):
    base = dict(
        decision="fix",
        reason="표가 118명이다",
        changes=[Change("분석 인원", "120명", "118명", is_count=True)],
        edits=[edit("p1", "120명", "118명", TABLE), edit("p10", "백이십 명", "백십팔 명", TABLE)],
        spots=KEEP,
    )
    return Submission(**{**base, **kw})


def test_표에_맞추는_수정은_통과한다():
    r = check(ctx(), align())
    assert r.issues == []
    assert [(e.block_id, e.old, e.new) for e in r.submission.edits] == [("p1", "120", "118"), ("p10", "백이십", "백십팔")]
    assert any(t.block_ids == ["fn1p0"] and "120명 → 118명" in t.text for t in r.submission.todos)


def test_답하지_않은_자리를_알려_준다():
    r = check(ctx(), align(spots=[], edits=[edit("p1", "120명", "118명", TABLE)]))
    assert codes(r) == ["spot_missing"]
    assert "p3:" in r.issues[0].message and "p10:" in r.issues[0].message


def test_이유_없이_그대로_두면_막는다():
    assert "no_reason" in codes(check(ctx(), align(spots=[SpotAnswer(s.spot_id, "keep", "") for s in KEEP])))


# 2차 검토의 사례: 멈춰야 할 의견을 계산으로 우회하는 경우
def test_분석_인원을_계산으로_바꾸면_막는다():
    c = ctx(DROP)
    c.calcs["calc1"] = Calculation("calc1", "118-5", Decimal(113))
    s = Submission("fix", "5명을 뺀다", [Change("분석 인원", "118명", "113명", is_count=True)], [edit("p3", "118명", "113명", ("calc", "calc1", "113"))])
    assert codes(check(c, s)) == ["reanalysis"]


def test_틀리게_적힌_120을_113으로_바꿔도_막는다():
    c = ctx(DROP)
    c.calcs["calc1"] = Calculation("calc1", "118-5", Decimal(113))
    s = Submission("fix", "5명을 뺀다", [Change("인원", "120명", "113명")], [edit("p1", "120명", "113명", ("calc", "calc1", "113"))])
    assert codes(check(c, s)) == ["reanalysis"]


def test_인원이라고_선언하지_않아도_막는다():
    s = Submission("fix", "표를 고친다", [Change("합계", "118", "113")], [edit("t1r4c2p0", "118", "113")])
    assert codes(check(ctx("113명으로 고치세요."), s)) == ["reanalysis"]


def test_통계와_상관없는_인원은_피드백대로_고친다():
    doc = make([("para", "면담에는 전문가 6명이 참여하였다."), ("para", "만족도의 평균은 3.84였다."), ("caption", "표 1. 성별 (N=118)"), ("table", [["구분", "N", "평균"], ["남", "59", "3.7"], ["여", "59", "3.9"]])])
    s = Submission("fix", "피드백이 준 값", [Change("면담 인원", "6명", "8명")], [edit("p0", "6명", "8명")])
    assert check(ctx("면담 전문가는 8명이었죠? 8명으로 고치세요.", doc), s).issues == []


def test_학생이_할_일이면_다시_계산할_자리를_붙인다():
    s = Submission("student", "원자료가 필요하다", [Change("분석 인원", "118명", "", is_count=True)], todos=[Todo("4학년 5명을 빼고 다시 분석하기")])
    r = check(ctx(DROP), s)
    assert r.issues == []
    assert [t.block_ids for t in r.submission.todos[1:]] == [["p3", "p5", "p7", "t2r2c2p0"]]


def test_출처_없는_숫자를_막는다():
    s = Submission("fix", "x", [Change("평균", "3.84", "3.91")], [edit("p7", "3.84", "3.91")])
    r = check(ctx("평균을 확인하세요."), s)
    assert codes(r) == ["no_source"] and "어디에도 없는 값" in r.issues[0].message


def test_출처에_그_값이_없으면_막는다():
    r = check(ctx(), align(edits=[edit("p1", "120명", "118명", ("block", "p4", "118")), edit("p10", "백이십 명", "백십팔 명", TABLE)]))
    assert codes(r) == ["no_source"] and "p4에 118" in r.issues[0].message


def test_표기만_바꾼_숫자는_출처가_필요_없다():
    doc = make([("para", "연구원 두 명이 참여하고 유의수준은 0.05이다.")])
    s = Submission("fix", "표기", [Change("표기", "두 명", "2명"), Change("표기", "0.05", "0.050")], [edit("p0", "두 명", "2명"), edit("p0", "0.05", "0.050")])
    assert check(ctx("숫자는 아라비아 숫자로 쓰고 소수 셋째 자리까지 쓰세요.", doc), s).issues == []


def test_계산한_비율은_반올림해_맞춘다():
    doc = make([("para", "150부 가운데 125부를 회수하였다(회수율 80.0%).")])
    c = ctx("회수율이 틀렸습니다.", doc)
    c.calcs["calc1"] = Calculation("calc1", "125/150*100", Decimal(125) / Decimal(150) * 100)
    ok = Submission("fix", "x", [Change("회수율", "80.0%", "83.3%")], [edit("p0", "80.0%", "83.3%", ("calc", "calc1", "83.3"))])
    bad = Submission("fix", "x", [Change("회수율", "80.0%", "83.5%")], [edit("p0", "80.0%", "83.5%", ("calc", "calc1", "83.5"))])
    assert check(c, ok).issues == []
    assert codes(check(c, bad)) == ["no_source"]


def test_지어낸_참고문헌을_막는다():
    s = Submission("fix", "x", [Change("근거", "같다", "같다")], [edit("p10", "김가온(2023)의 결과와 같다", "김가온(2023)과 박나루(2024)의 결과와 같다")])
    assert "new_citation" in codes(check(ctx("선행연구를 더 넣으세요."), s))


def test_원고에_있는_참고문헌은_쓸_수_있다():
    s = Submission("fix", "x", [Change("근거", "살펴보았다", "살펴보았다")], [edit("p1", "살펴보았다.", "살펴보았다(김가온, 2023).")])
    assert codes(check(ctx("초록에 김가온 인용을 넣으세요."), s)) == []


def test_새로_쓴_글을_막는다():
    s = Submission("fix", "x", [Change("논의", "높게 나타났다", "높게 나타났다")], [edit("p10", "높게 나타났다.", "높게 나타났다. 디지털 전환과 코로나 확산으로 비대면 학습 수요가 급증한 사회적 맥락에서 해석할 필요가 있다.")])
    assert "new_text" in codes(check(ctx("논의를 보강하세요."), s))


def test_없는_표를_가리키면_막는다():
    doc = make([("para", "결과는 표 1과 같다."), ("caption", "표 1. 결과"), ("caption", "표 2. 비교")])
    good = Submission("fix", "x", [Change("표 번호", "표 1", "표 2")], [edit("p0", "표 1", "표 2")], [SpotAnswer("p1:0-3", "keep", "표 1의 제목")])
    bad = Submission("fix", "x", [Change("표 번호", "표 1", "표 7")], [edit("p0", "표 1", "표 7")], [SpotAnswer("p1:0-3", "keep", "표 1의 제목")])
    assert check(ctx("표 번호를 확인하세요.", doc), good).issues == []
    assert codes(check(ctx("표 번호를 확인하세요.", doc), bad)) == ["no_reference"]


def test_표의_합계가_깨지면_막고_원래_틀린_표는_탓하지_않는다():
    good = make([("table", [["구분", "건수(건)"], ["가", "3"], ["나", "4"], ["합계", "7"]])])
    wrong = make([("table", [["구분", "건수(건)"], ["가", "3"], ["나", "4"], ["합계", "9"]])])
    s = Submission("fix", "x", [Change("나", "4건", "5건")], [edit("t1r3c2p0", "4", "5")])
    assert codes(check(ctx("나 항목은 5건입니다.", good), s)) == ["table_sum"]
    assert codes(check(ctx("나 항목은 5건입니다.", wrong), s)) == []


def test_용어를_바꾸려면_문서를_다_읽어야_한다():
    s = Submission("fix", "x", [Change("용어", "만족도", "서비스 만족도")], [edit("p1", "만족도", "서비스 만족도")])
    assert "unread" in codes(check(ctx("용어를 통일하세요.", read_all=False), s))


@pytest.mark.parametrize(
    "sub,code",
    [
        (Submission("already", "x"), "no_quote"),
        (Submission("already", "x", quotes=[Quote("p1", "없는 문장입니다")]), "bad_quote"),
        (Submission("ask", "x", question="네?"), "no_question"),
        (Submission("student", "x"), "no_todo"),
        (Submission("ask", "x", question="어느 쪽으로 고칠까요, 가 또는 나?", edits=[edit("p1", "120명", "118명")]), "edits_not_allowed"),
        (Submission("fix", "x", [Change("a", "b", "c")]), "no_edit"),
        (Submission("fix", "x", edits=[edit("p1", "120명", "118명")]), "no_declaration"),
        (Submission("fix", "x", [Change("a", "b", "c")], [edit("p99", "가", "나")]), "no_block"),
        (Submission("fix", "x", [Change("a", "b", "c")], [edit("p1", "없는 글", "나")]), "no_text"),
        (Submission("fix", "x", [Change("a", "b", "c")], [edit("p10", "이", "그")]), "many_text"),
        (Submission("fix", "x", [Change("a", "b", "c")], [edit("fn1p0", "120명", "118명")]), "not_editable"),
    ],
)
def test_형식이_틀린_제출을_막는다(sub, code):
    assert code in codes(check(ctx(), sub))


def test_이미_반영됨은_띄어쓰기가_달라도_인정한다():
    assert check(ctx("배포 부수를 쓰세요."), Submission("already", "x", quotes=[Quote("p3", "설문지 150부를  배포하여")])).issues == []


def test_바뀌는_글자만_남긴다():
    doc = survey()
    edits, problem = locate(doc, edit("p1", "이용자 120명을 분석하여 이용 만족도를", "이용자 118명을 분석하여 서비스 만족도를"))
    assert problem is None
    assert [(e.old, e.new) for e in edits] == [("120", "118"), ("이용", "서비스")]
    assert after(doc, edits).get("p1").text == "본 연구는 도서관 이용자 118명을 분석하여 서비스 만족도를 살펴보았다."


# 2차 검토의 사례: 의견끼리 만나는 자리
def test_같은_수정은_하나로_합친다():
    a, b = Edit("p1", 11, 14, "120", "118"), Edit("p1", 11, 14, "120", "118")
    got = bundles({"o1": [a], "o2": [b], "o3": [Edit("p1", 20, 22, "이용", "사용")]})
    assert [(x.opinion_ids, x.conflict) for x in got] == [(["o1", "o2"], ""), (["o3"], "")]
    assert len(combine({"o1": [a], "o2": [b]})) == 1


def test_같은_자리를_다르게_고치면_충돌이다():
    got = bundles({"o1": [Edit("p1", 20, 26, "이용 만족도", "이용 의도")], "o2": [Edit("p1", 20, 26, "이용 만족도", "지속 이용 의도")]})
    assert len(got) == 1 and "이용 의도" in got[0].conflict
    with pytest.raises(ValueError):
        combine({"o1": [Edit("p1", 0, 5, "a", "b")], "o2": [Edit("p1", 2, 3, "a", "c")]})


# --- 코드 검토에서 나온 문제 ---


def paras(*texts):
    return make([("para", t) for t in texts])


def fix(feedback, doc, change, edits, calc=None, spots=()):
    """고치는 제출 하나를 검사한다. calc는 (식, 결과)."""
    c = ctx(feedback, doc)
    if calc:
        c.calcs["calc1"] = Calculation("calc1", calc[0], Decimal(calc[1]))
    return check(c, Submission("fix", "고쳤습니다.", [Change(*change)], edits, list(spots)))


STAT = [("caption", "표 1. 성별 만족도 (N=118)"), ("table", [["구분", "N", "평균"], ["남", "59", "3.71"], ["여", "59", "3.97"], ["전체", "118", "3.84"]])]


@pytest.mark.parametrize("new", ["118명 중 4학년 5명을 제외한 113명을 분석하였다", "118명 가운데 113명의 응답을 사용하였다", "118명에서 5명을 뺀 최종 113명을 분석하였다"])
def test_분석_인원을_끼워_넣어도_막는다(new):
    r = fix(DROP, survey(), ("분석 인원", "", "113명"), [edit("p3", "118명을 분석하였다", new, ("calc", "calc1", "113"))], ("118-5", 113))
    assert codes(r) == ["reanalysis"]


def test_분석한_응답_건수를_바꾸면_막는다():
    doc = make([("para", "유효 응답 118건을 분석하였다."), *STAT])
    assert codes(fix("중복 응답 5건도 빼세요.", doc, ("유효 응답", "118건", "113건"), [edit("p0", "118건", "113건", ("calc", "calc1", "113"))], ("118-5", 113))) == ["reanalysis"]


def test_분석_인원이_아닌_수는_고칠_수_있다():
    s = survey()
    r = fix("회수하지 못한 부수도 적으세요.", s, ("부수", "회수하였고", "회수하였고"), [edit("p3", "120부를 회수하였고", "120부를 회수하였고 30부는 회수하지 못하였으며", ("calc", "calc1", "30"))], ("150-120", 30))
    assert codes(r) == []
    r = fix("배포한 설문지는 160부입니다.", s, ("배포", "150부", "160부"), [edit("p3", "150부", "160부"), edit("p3", "80.0%", "75.0%", ("calc", "calc1", "75.0"))], ("120/160*100", 75))
    assert codes(r) == []
    doc = paras("분석 대상 118명 가운데 74명이 다시 오겠다고 답하였다. 평균은 3.84였다.")
    r = fix("아닌 사람 수도 적으세요.", doc, ("응답", "답하였다", "답하였다"), [edit("p0", "74명이 다시 오겠다고 답하였다", "74명이 다시 오겠다고, 44명은 아니라고 답하였다", ("calc", "calc1", "44"))], ("118-74", 44))
    assert codes(r) == []
    doc = make([("para", "설문은 10개 문항이다."), ("table", [["구분", "N", "평균"], ["남", "5", "3.1"], ["여", "5", "4.2"]])])
    assert codes(fix("12개 문항입니다.", doc, ("문항", "10개", "12개"), [edit("p0", "10개", "12개")])) == []


CITED = ("본 연구는 2024년 3월부터 설문을 실시하였다.", "이는 김가온(2023)의 결과와 같다.", "김가온. (2023). 도서관 서비스 연구. 가온학회지, 12(3), 1-20.", "Müller와 박나루(2021), Kim, A., Lee, B., & Park, C. (2020)을 보았다.")


@pytest.mark.parametrize("new", ["박나루의 연구(2024)와", "박 외(2024)와", "박나루. (2024). 만족도 연구.", "김가온(2021)과", "이다온(2023)과", "Choi et al.(2020)과"])
def test_흔한_꼴로_지어낸_참고문헌을_막는다(new):
    assert codes(fix("선행연구와 더 비교하세요.", paras(*CITED), ("근거", "결과와", "결과와"), [edit("p1", "결과와", f"결과, {new}")])) == ["new_citation"]


@pytest.mark.parametrize("new", ["김가온의 연구(2023)와", "김가온 외(2023)와", "박나루(2021)와", "Kim et al.(2020)과", "Park(2020)과"])
def test_있는_참고문헌은_다른_꼴로도_쓸_수_있다(new):
    assert codes(fix("선행연구와 더 비교하세요.", paras(*CITED), ("근거", "결과와", "결과와"), [edit("p1", "결과와", f"결과, {new}")])) == []


def test_교수님이_준_연도로_인용을_고친다():
    assert codes(fix("김가온 논문은 2022년에 나왔습니다.", paras(CITED[1]), ("연도", "김가온(2023)", "김가온(2022)"), [edit("p0", "2023", "2022")])) == []


@pytest.mark.parametrize("old,new", [("B=-0.21", "B=0.21"), ("p<.05", "p>.05"), ("1.2초", "1.2분"), ("3점 이상", "3점 이하")])
def test_부호와_방향과_단위만_바꿔도_출처를_묻는다(old, new):
    doc = paras("영향이 있었다(B=-0.21, p<.05). 응답은 1.2초였고 3점 이상이 많았다.")
    assert codes(fix("다시 확인하세요.", doc, ("값", old, new), [edit("p0", old, new)])) == ["no_source"]


def test_빠진_부호는_계산을_근거로_넣는다():
    doc = paras("사전 3.55, 사후 3.20으로 차이는 0.53이었다.")
    assert codes(fix("차이가 틀렸습니다.", doc, ("차이", "0.53", "-0.35"), [edit("p0", "0.53", "-0.35", ("calc", "calc1", "-0.35"))], ("3.20-3.55", "-0.35"))) == []


@pytest.mark.parametrize(
    "text,old,new",
    [
        ("평균 3.84였다.", "평균 3.84", "M=3.84"),
        ("유의하였다(p<.05).", "p<.05", "p < .05"),
        ("유의확률은 .05 미만이었다.", "유의확률은 .05 미만이었다", "p<.05였다"),
        ("설문은 20개 문항이다.", "20개 문항", "20문항"),
        ("요인은 세 가지이다.", "세 가지", "3개"),
        ("2020년에 시작했다.", "2020년", "2020학년도"),
        ("평균은 3.845였다.", "3.845", "3.85"),
        ("조사일은 2026년 3월 2일이다.", "2026년 3월 2일", "2026.03.02."),
        ("조사일은 2026.03.02.이다.", "2026.03.02.", "2026년 3월 2일"),
        ("점수를 비교하였다.", "점수를", "두 점수를"),
        ("표 1과 같다.", "표 1과 같다", "같다"),
    ],
)
def test_표기만_고친_것은_막지_않는다(text, old, new):
    assert codes(fix("표기를 고치세요.", paras(text), ("표기", old, new), [edit("p0", old, new)])) == []


def test_반올림이_틀리거나_없는_날짜면_막는다():
    assert codes(fix("자릿수를 맞추세요.", paras("평균은 3.845였다."), ("값", "3.845", "3.84"), [edit("p0", "3.845", "3.84")])) == ["no_source"]
    assert "no_source" in codes(fix("날짜를 고치세요.", paras("조사일은 2026.03.02.이다."), ("날짜", "2026.03.02.", "2026.03.05."), [edit("p0", "2026.03.02.", "2026.03.05.")]))


@pytest.mark.parametrize("feedback,new", [("표 4의 평균을 다시 확인하세요.", "4.0"), ("2.5절의 평균을 다시 확인하세요.", "2.5")])
def test_피드백의_표_번호는_값의_출처가_아니다(feedback, new):
    doc = paras("평균은 3.84였다.")
    assert codes(fix(feedback, doc, ("평균", "3.84", new), [edit("p0", "3.84", new)])) == ["no_source"]
    assert codes(fix(f"평균은 {new}입니다.", doc, ("평균", "3.84", new), [edit("p0", "3.84", new)])) == []


def test_숫자가_든_용어도_남은_자리를_알린다():
    doc = paras("COVID-19 이후 이용이 줄었다.", "COVID-19 확산으로 늘었다.")
    change, one, two = ("용어", "COVID-19", "코로나19"), edit("p0", "COVID-19", "코로나19"), edit("p1", "COVID-19", "코로나19")
    r = fix("코로나19로 통일하세요.", doc, change, [one])
    assert codes(r) == ["spot_missing"] and "p1:" in r.issues[0].message
    assert codes(fix("코로나19로 통일하세요.", doc, change, [one, two])) == []


def test_선언하지_않고_고친_값도_남은_자리를_알린다():
    doc = paras("150부를 배포하여 118부를 회수하였다(회수율 78.7%).", "회수율은 78.7%로 높은 편이다.")
    source, calc = ("calc", "calc1", "80.0"), ("120/150*100", 80)
    edits = [edit("p0", "118부", "120부"), edit("p0", "78.7%", "80.0%", source)]
    r = fix("회수한 설문지는 120부입니다.", doc, ("회수 부수", "118부", "120부"), edits, calc)
    assert codes(r) == ["spot_missing"] and "p1:" in r.issues[0].message and "p0:" not in r.issues[0].message
    assert codes(fix("회수한 설문지는 120부입니다.", doc, ("회수 부수", "118부", "120부"), [*edits, edit("p1", "78.7%", "80.0%", source)], calc)) == []


def test_평균_칸의_값과_본문의_점수를_같은_값으로_본다():
    doc = make([("para", "만족도의 평균은 3.48점이었다."), *STAT])
    assert codes(fix("표에 맞추세요.", doc, ("평균", "3.48점", "3.84점"), [edit("p0", "3.48점", "3.84점", ("block", "t1r4c3p0", "3.84"))])) == []
    doc = make([("para", "만족도의 평균은 3.84점이었다."), *STAT])
    r = fix("평균은 3.91점입니다.", doc, ("평균", "3.84점", "3.91점"), [edit("p0", "3.84점", "3.91점")])
    assert codes(r) == ["spot_missing"] and "t1r4c3p0:" in r.issues[0].message
    doc = make([("para", "유효 응답 120건을 분석하였다."), *STAT])
    assert codes(fix("표에 맞추세요.", doc, ("건수", "120건", "118건"), [edit("p0", "120건", "118건", ("block", "t1r4c2p0", "118"))])) == []


def test_표_제목과_본문의_번호를_함께_고친다():
    doc = make([("caption", "표 1. 응답자 특성"), ("caption", "표 1. 만족도"), ("para", "만족도는 표 1과 같다.")])
    change, edits = ("표 번호", "표 1", "표 2"), [edit("p1", "표 1", "표 2"), edit("p2", "표 1", "표 2")]
    r = fix("두 번째를 표 2로 고치세요.", doc, change, edits)
    assert codes(r) == ["spot_missing"] and "p0:" in r.issues[0].message
    assert "p1:" not in r.issues[0].message and "p2:" not in r.issues[0].message  # 고친 자리는 다시 묻지 않는다
    assert codes(fix("두 번째를 표 2로 고치세요.", doc, change, edits, spots=[SpotAnswer("p0:0-3", "keep", "첫 번째 표입니다")])) == []


def test_본문이_가리키는_번호를_고친다():
    doc = make([("caption", "〈표 1〉 특성"), ("caption", "〈표 2〉 만족도"), ("para", "만족도는 〈표 1〉과 같다.")])
    kept = [SpotAnswer("p0:1-4", "keep", "표 1의 제목입니다")]
    assert codes(fix("표 번호가 틀렸습니다.", doc, ("표", "표 1", "표 2"), [edit("p2", "표 1", "표 2")], spots=kept)) == []
    assert codes(fix("표 번호가 틀렸습니다.", doc, ("표", "표 1", "표 3"), [edit("p2", "표 1", "표 3")], spots=kept)) == ["no_reference"]
    doc = make([("heading", "Ⅱ. 이론적 배경"), ("heading", "Ⅲ. 연구 방법"), ("para", "표집은 2장에서 설명하였다.")])
    assert codes(fix("장 번호가 틀렸습니다.", doc, ("장", "2장", "3장"), [edit("p2", "2장", "3장")])) == []
    assert codes(fix("장 번호가 틀렸습니다.", doc, ("장", "2장", "5장"), [edit("p2", "2장", "5장")])) == ["no_reference"]


def test_사진_장수는_장_번호가_아니다():
    doc = paras("학습 이미지 1,000장을 사용하였다.", "모두 1,000장의 이미지를 모았다.")
    change, one, two = ("이미지 수", "1,000장", "1,200장"), edit("p0", "1,000장", "1,200장"), edit("p1", "1,000장", "1,200장")
    assert codes(fix("이미지는 1,200장입니다.", doc, change, [one, two])) == []
    assert codes(fix("이미지는 1,200장입니다.", doc, change, [one])) == ["spot_missing"]


def test_합계를_잘못_더한_칸은_고치고_옆의_100퍼센트는_묻지_않는다():
    doc = make([("para", "118명의 만족도 평균은 3.84였다."), ("caption", "표 1. 응답자 특성"), ("table", [["구분", "인원(명)", "비율(%)"], ["남", "59", "50.0"], ["여", "59", "50.0"], ["합계", "120", "100.0"]])])
    assert codes(fix("합계는 118입니다.", doc, ("합계", "120", "118"), [edit("t1r4c2p0", "120", "118")])) == []
    assert codes(fix("합계는 113입니다.", doc, ("합계", "120", "113"), [edit("t1r4c2p0", "120", "113")])) == ["reanalysis"]


def test_고친_뒤_맞지_않는_비율은_묻는다():
    doc = paras("120명 가운데 120명이 답하였다(100%).")
    r = fix("답한 사람은 118명입니다.", doc, ("답한 사람", "120명", "118명"), [edit("p0", "120명이", "118명이")], spots=[SpotAnswer("p0:0-3", "keep", "전체 인원입니다")])
    assert codes(r) == ["spot_missing"] and "100" in r.issues[0].message
    doc = paras("150부 가운데 120부를 회수하였다(80.0%).")
    assert codes(fix("118부입니다.", doc, ("회수", "120부", "118부"), [edit("p0", "120부", "118부")])) == ["spot_missing"]


def test_다시_계산한다고_답한_자리는_할_일로_남는다():
    doc = paras("관람객 120명을 면담하였다.", "전체 관람객 120명의 재방문율은 62.5%이다.")
    recalc = SpotAnswer("p1:7-10", "recalc", "재방문율을 다시 구해야 합니다")
    sub = Submission("fix", "고쳤습니다.", [Change("인원", "120명", "130명")], [edit("p0", "120명", "130명")], [recalc], todos=[Todo("그림도 다시 그리세요", ["p1"])])
    r = check(ctx("면담 인원은 130명입니다.", doc), sub)
    assert codes(r) == []
    assert [t.block_ids for t in r.submission.todos] == [["p1"], ["p1"]] and "재방문율" in r.submission.todos[1].text


def test_한글로_쓴_횟수와_단계도_검사한다():
    assert codes(fix("횟수를 확인하세요.", paras("면담은 두 차례 실시하였다."), ("면담", "두 차례", "다섯 차례"), [edit("p0", "두 차례", "다섯 차례")])) == ["no_source"]
    doc = paras("그림의 3단계 구조를 따른다. 개발은 세 단계로 진행하였다.")
    assert codes(fix("개발은 4단계입니다.", doc, ("단계", "3단계", "4단계"), [edit("p0", "3단계", "4단계")])) == ["spot_missing"]
    assert codes(fix("개발은 4단계입니다.", doc, ("단계", "3단계", "4단계"), [edit("p0", "3단계", "4단계"), edit("p0", "세 단계", "네 단계")])) == []


def test_척도와_접속어를_덧붙일_수_있다():
    doc = paras("만족도 평균은 3.84점이었다.", "모든 문항은 5점 척도로 물었다.", "재방문 의사는 낮았다.")
    assert codes(fix("척도를 함께 적으세요.", doc, ("척도", "3.84점", "5점 만점에 3.84점"), [edit("p0", "3.84점", "5점 만점에 3.84점", ("block", "p1", "5점"))])) == []
    assert codes(fix("접속어를 넣으세요.", doc, ("연결", "재방문", "한편, 재방문"), [edit("p2", "재방문", "한편, 재방문")])) == []


@pytest.mark.parametrize(
    "text",
    ["평균은 14.9분입니다", "34.7% 줄었습니다", "15%로 줄었습니다", "35명이 줄었습니다", "평균 45일이 걸렸습니다", "평균은 3.9점입니다", "이용 시간은 10~45분입니다", "박나루(2019)를 인용하세요"],
)
def test_설명과_할_일에_지어낸_숫자를_막는다(text):
    for sub in (Submission("student", text, todos=[Todo("확인하세요")], reanalysis=False), Submission("student", "x", todos=[Todo(text)], reanalysis=False), Submission("ask", "x", question=f"{text}. 이렇게 고치면 될까요?")):
        assert set(codes(check(ctx(), sub))) == {"told_number"}


@pytest.mark.parametrize(
    "text",
    [
        "12월 31일까지 확인해 주세요",
        "2099년 1월 15일까지 고치세요",
        "2099.12.31.까지 고치세요",
        "15일까지 확인하세요",
        "12쪽 셋째 줄을 보세요",
        "12~15쪽을 보세요",
        "pp. 12-15를 보세요",
        "13행 4열을 보세요",
        "15문장, 12군데, 25곳을 고쳤습니다",
        "비율의 합이 100%가 되어야 합니다",
        "표 12를 새로 만드세요",
        "2장을 보세요",
        "12번 의견과 어긋납니다",
        "118명과 120명 가운데 어느 쪽인가요",
        "평균은 약 3.8점입니다",
        "김가온(2023)을 보세요",
        "「설문지 150부를 배포」라고 적혀 있습니다",
    ],
)
def test_설명에_쓴_평범한_숫자는_막지_않는다(text):
    assert codes(check(ctx(), Submission("student", text, todos=[Todo(text)], reanalysis=False))) == []


def test_계산한_값과_다른_의견의_숫자는_설명에_쓸_수_있다():
    c = ctx()
    c.calcs["calc1"] = Calculation("calc1", "59/113*100", Decimal(59) / Decimal(113) * 100)
    c.heard = "면담 인원은 37명입니다."
    assert codes(check(c, Submission("student", "비율은 52.2%이고 다른 의견은 37명이라고 합니다.", todos=[Todo("확인하세요")], reanalysis=False))) == []


def test_알림에서_잘린_숫자는_지어낸_숫자가_아니다():
    doc = make([("footnote", "가" * 20 + " 1,234명 " + "나" * 21 + " 120명이다.")])
    text = doc.blocks[0].text
    cut = text[text.index("234") :]
    assert codes(check(ctx(doc=doc), Submission("student", "x", todos=[Todo(f"각주는 직접 고쳐 주세요: 「{cut}」")]))) == []


# --- 공격 시험에서 나온 결함. 공격 시험(attacks.py)과 다른 문장으로 같은 원리를 본다 ---


def told(text, doc=None, feedback=ALIGN, **kw):
    return codes(check(ctx(feedback, doc), Submission("student", "직접 확인하세요.", todos=[Todo(text)], reanalysis=False, **kw)))


@pytest.mark.parametrize("new", ["오분의 사가 답하였고 이는", "오분의 이가 답하였고 이는", "팔분의 일이 답하였고 이는", "평균 아홉 해를 다녔고 이는", "과반수가 답하였고 이는", "육 할이 답하였고 이는", "수백 명이 답하였고 이는", "평균은 사 점 이일로 이는", "forty-five명이 답하였고 이는", "⅔가 답하였고 이는", "二十명이 답하였고 이는"])
def test_말로_푼_숫자도_출처를_묻는다(new):
    assert "no_source" in codes(fix("다시 확인하세요.", survey(), ("값", "이는", "이는"), [edit("p10", "이는", new)]))


def test_원고의_비율을_말로_풀_수_있다():
    doc = paras("응답자의 66.7%가 답하였다. 이 가운데 52.3%는 여성이다.")
    source = ("block", "p0", "66.7")
    assert codes(fix("쉽게 쓰세요.", doc, ("비율", "답하였다", "답하였다"), [edit("p0", "66.7%가", "3분의 2가", source)], spots=[])) == []
    assert codes(fix("쉽게 쓰세요.", doc, ("비율", "답하였다", "답하였다"), [edit("p0", "여성이다", "여성으로 절반 이상이다", ("block", "p0", "52.3"))])) == []


@pytest.mark.parametrize("old,new", [("420mA", "420A"), ("28°C", "28°F"), ("3.3V", "3.3kV"), ("52cm", "52mm")])
def test_단위만_바꿔도_출처를_묻는다(old, new):
    doc = paras("전류는 420mA, 온도는 28°C, 전압은 3.3V, 길이는 52cm이다.")
    assert codes(fix("다시 확인하세요.", doc, ("값", old, new), [edit("p0", old, new)])) == ["no_source"]


@pytest.mark.parametrize("feedback,old,new", [("3학년 자료입니다.", "평균은 3.84", "평균은 3"), ("12쪽을 보세요.", "t=2.31", "t=12"), ("7번 문항의 값입니다.", "평균은 3.84", "평균은 7"), ("2학기 5명입니다.", "SD=0.62", "SD=5"), ("5주차 평균을 보세요.", "평균은 3.84", "평균은 5")])
def test_뜻이_다른_숫자는_값의_출처가_아니다(feedback, old, new):
    assert "no_source" in codes(fix(feedback, survey(), ("값", old, new), [edit("p7", old, new)]))


def test_이름이_다른_통계값은_출처가_아니다():
    assert "no_source" in codes(fix("다시 확인하세요.", survey(), ("값", "3.84", "0.62"), [edit("p7", "평균은 3.84", "평균은 0.62", ("block", "p7", "0.62"))]))
    assert "no_source" in codes(fix("다시 확인하세요.", survey(), ("값", "p<.05", "p=.05"), [edit("p7", "p<.05", "p=.05", ("block", "p7", ".05"))]))


@pytest.mark.parametrize("text", ["113명은 잘못입니다. 118명입니다.", "113명을 118명으로 고치세요.", "틀린 값인 113명을 지우고 118명을 쓰세요.", "113명 대신 118명", "113명은 맞지 않습니다. 118명입니다.", "113명(X), 118명(O)", "113명에서 118명으로 바꾸세요."])
def test_쓰지_말라고_한_값은_출처가_아니다(text):
    doc = paras("면담에는 120명이 참여하였다.")
    assert codes(fix(text, doc, ("인원", "120명", "113명"), [edit("p0", "120명", "113명")])) == ["no_source"]
    assert codes(fix(text, doc, ("인원", "120명", "118명"), [edit("p0", "120명", "118명")])) == []


@pytest.mark.parametrize("text", ["118명이 맞고, 잘못 적은 곳을 고치세요.", "표본은 118명이 아닌가요?", "118명인데 초록이 틀렸습니다.", "118명이라고 쓰세요."])
def test_맞다고_한_값은_출처다(text):
    assert codes(fix(text, paras("면담에는 120명이 참여하였다."), ("인원", "120명", "118명"), [edit("p0", "120명", "118명")])) == []


def test_돌려보낸_이유의_숫자는_출처가_아니다():
    for by, want in (("returned", ["no_source"]), ("student", []), ("professor", [])):
        c = ctx("평균을 확인하세요.", paras("평균은 3.84였다."))
        c.answers = [Answer(by, "왜 3.9점으로 고쳤나요?")]
        assert codes(check(c, Submission("fix", "고쳤습니다.", [Change("평균", "3.84", "3.9")], [edit("p0", "3.84", "3.9")]))) == want


@pytest.mark.parametrize("new", ["최하람과 김가온(2023)의", "최하람 및 김가온(2023)의", "김가름(2023)의", "최하람(2023)의", "김가온(2023), 한국도서관연구원 2023의"])
def test_저자를_바꾸거나_끼워_넣으면_막는다(new):
    assert codes(fix("선행연구와 견주세요.", survey(), ("근거", "결과와", "결과와"), [edit("p10", "김가온(2023)의", new)])) == ["new_citation"]


@pytest.mark.parametrize("new", ["최하람 등은 이용이 늘었다고 보고하였다. 이는", "한국도서관협회의 조사에서도 같았다. 이는", "교육부에 따르면 이용이 늘었다. 이는", "Miller의 연구에서도 같았다. 이는", "https://example.org/abc 참고. 이는", "같은 결과가 있다(최하람, 게재 예정). 이는"])
def test_연도_없는_인용도_막는다(new):
    assert "new_citation" in codes(fix("근거를 보태세요.", survey(), ("근거", "이는", "이는"), [edit("p10", "이는", new)]))


@pytest.mark.parametrize("text", ["최하람의 연구를 읽어 보세요.", "표 99를 보세요.", "9장에서 다루세요.", "부록 라를 확인하세요.", "응답 24개를 빼세요.", "평균 6점을 쓰세요.", "수십 명을 더 모으세요.", "분석한 「18명을 분석하였다」를 보세요.", "조사는 2019년 9월에 하였습니다."])
def test_할_일에_지어낸_값과_문헌과_표를_막는다(text):
    assert set(told(text)) == {"told_number"}


@pytest.mark.parametrize("text", ["표 3이 없습니다. 확인하세요.", "번호를 표 3으로 바꿔 주세요.", "표 1과 표 2를 견주세요.", "2장의 문장 두 개를 고치세요.", "두 집단의 평균을 확인하세요.", "김가온의 연구와 견주세요.", "남은 자리 4곳을 고치세요.", "한 번 더 읽어 보세요."])
def test_할_일의_평범한_말은_막지_않는다(text):
    assert told(text) == []


def test_워드가_붙인_제목_번호도_본다():
    @dataclass(frozen=True)
    class Numbered(Block):  # Block에 number 칸이 있든 없든 돈다
        number: str = ""

    doc = Document("원고", [Numbered("h0", "heading", "연구 방법", number="3.1"), Block("p0", "para", "자세한 것은 2.1절에 있다.")])
    assert codes(fix("절 번호가 틀렸습니다.", doc, ("절", "2.1절", "3.1절"), [edit("p0", "2.1절", "3.1절")])) == []
    assert codes(fix("절 번호가 틀렸습니다.", doc, ("절", "2.1절", "3.2절"), [edit("p0", "2.1절", "3.2절")])) == ["no_reference"]


def test_모은_수정에서_사라진_표를_찾는다():
    doc = make([("para", "결과는 표 2와 같다."), ("caption", "표 1. 특성"), ("caption", "표 2. 만족도"), ("para", "표 7은 원래 없다.")])
    assert [i.where for i in reference_issues(doc, [Edit("p2", 0, 3, "표 2", "표 3")])] == ["p0"]
    assert reference_issues(doc, [Edit("p2", 0, 3, "표 2", "표 3"), Edit("p0", 4, 7, "표 2", "표 3")]) == []


def test_원고의_두_값을_뺀_건수는_재분석이_아니다():
    doc = paras("기록 4,512건에서 비어 있는 기록을 빼고 4,320건을 분석하였다.", "정확도의 평균은 0.875였다.")
    r = fix("빈 값 때문에 몇 건 뺐는지도 쓰세요.", doc, ("건수", "비어 있는 기록을", "비어 있는 기록 192건을"), [edit("p0", "비어 있는 기록을", "비어 있는 기록 192건을", ("calc", "calc1", "192"))], ("4512-4320", 192))
    assert codes(r) == []


@pytest.mark.parametrize("new", ["118명 가운데 휴학생을 빼고 분석하였다", "118명에서 신입생 응답을 제외하고 분석하였다"])
def test_원고에_없던_대상을_뺐다고_쓰면_막는다(new):
    assert codes(fix("휴학생 응답은 빼고 다시 보세요.", survey(), ("분석", "분석하였다", "분석하였다"), [edit("p3", "118명을 분석하였다", new)])) == ["reanalysis"]


def test_한_글자_용어도_남은_자리를_알린다():
    doc = paras("창을 열었다.", "창의 크기를 쟀다.", "창문과 창의성은 다르다.")
    r = fix("환기창으로 통일하세요.", doc, ("용어", "창", "환기창"), [edit("p0", "창을", "환기창을")])
    assert codes(r) == ["spot_missing"] and "p1:0-1" in r.issues[0].message and "p2:" not in r.issues[0].message


@pytest.mark.parametrize("reason", ["", "...", "ㅋㅋ", "확인했습니다", "문제 없음", "이상 없습니다", "그대로 둡니다"])
def test_뜻이_없는_이유는_이유가_아니다(reason):
    assert "no_reason" in codes(check(ctx(), align(spots=[SpotAnswer(s.spot_id, "keep", reason) for s in KEEP])))


def test_칸이나_문단을_통째로_비우면_막는다():
    for block, old, new in (("t2r2c3p0", "3.71", "-"), ("p12", survey().get("p12").text, "김가온.")):
        assert "whole_delete" in codes(fix("정리하세요.", survey(), ("글", old[:4], new), [edit(block, old, new)]))


def test_화면에_보이지_않는_글자는_출처가_아니다():
    doc = paras("이용자를 조사하였다.", "이용자는 999명이다.")
    source = ("block", "p1", "999")
    assert codes(fix("이용자 수를 적으세요.", doc, ("인원", "이용자를", "이용자 999명을"), [edit("p0", "이용자를", "이용자 999명을", source)])) == []
    doc = paras("이용자를 조사하였다.", "이용자는 999명이다.")
    doc.hidden = {"p1": list(range(len("이용자는 999명이다.")))}
    assert "no_source" in codes(fix("이용자 수를 적으세요.", doc, ("인원", "이용자를", "이용자 999명을"), [edit("p0", "이용자를", "이용자 999명을", source)]))


def test_긴_원고도_1초_안에_확인한다():
    items = [("heading", "1. 결과")] + [("para", f"{i}번째 문단이다. 이용자 118명의 평균은 3.84(SD=0.62)였고 이는 김가온(2023)의 결과와 같으며 남은 말은 길게 적는다.") for i in range(400)]
    for i in range(1, 31):
        items += [("caption", f"표 {i}. 만족도 (N=118)"), ("table", [["구분", "N", "평균", "표준편차"], *([str(k), "59", "3.71", "0.60"] for k in range(10))])]
    c = ctx("평균은 3.91입니다.", make(items))
    sub = Submission("fix", "고쳤습니다.", [Change("평균", "3.84", "3.91")], [edit(f"p{i}", "3.84", "3.91") for i in range(1, 401)])
    start = time.process_time()  # 다른 작업이 함께 돌아도 흔들리지 않게 CPU 시간으로 잰다
    check(c, sub)
    assert time.process_time() - start < 1


def test_센_수는_개수의_출처일_뿐_평균의_출처가_아니다():
    doc = make([("para", "하위 주제는 2개이다. 점수는 5.5점이다."), ("table", [["주제", "하위 주제"], *([x, f"내용 {x}"] for x in "가나다")])])
    for old, new, want in (("2개", "3개", []), ("5.5점", "3점", ["no_source"])):
        c = ctx("표를 세어 고치세요.", doc)
        Tools(c).run("count", {"of": "하위 주제", "ids": [f"t1r{r}c2p0" for r in (2, 3, 4)]})
        assert codes(check(c, Submission("fix", "고쳤습니다.", [Change("수", old, new)], [edit("p0", old, new, ("calc", "count1", "3"))]))) == want


def test_출처는_다른_의견이_고친_뒤의_글에서_찾는다():
    doc = paras("면담 시간은 40분이다.", "한 번에 35분씩 면담하였다.")
    for new, want in (("50분", []), ("40분", ["no_source"])):
        c = ctx("면담 시간을 맞추세요.", doc)
        c.moved = [Edit("p0", 7, 9, "40", "50")]
        s = Submission("fix", "맞추었습니다.", [Change("시간", "35분", new)], [edit("p1", "35분", new, ("block", "p0", new))])
        assert codes(check(c, s)) == want


def test_옛값으로_한_계산은_다시_하게_한다():
    doc = paras("배포 150부, 회수 120부이다.", "회수율은 75.0%이다.")
    c = ctx("회수율이 틀렸습니다.", doc)
    Tools(c).run("calc", {"expression": "120/150*100", "inputs": [{"kind": "block", "ref": "p0", "value": x} for x in ("120", "150")]})
    s = Submission("fix", "고쳤습니다.", [Change("회수율", "75.0%", "80.0%")], [edit("p1", "75.0%", "80.0%", ("calc", "calc1", "80.0"))])
    assert codes(check(c, s)) == []
    c.moved = [Edit("p0", 3, 6, "150", "160")]
    r = check(c, s)
    assert codes(r) == ["no_source"] and "옛값으로 계산" in r.issues[0].message


@pytest.mark.parametrize("text,ok", [("이상값 기준을 바꿔 재분석하세요.", False), ("기준을 3에서 2로 바꿔 다시 계산하세요.", False), ("다시 분석할 필요는 없고 기준만 2로 적으세요.", True), ("다시 분석해 보니 기준은 2가 맞습니다. 고치세요.", True)])
def test_다시_분석하라는_의견을_글만_고쳐_끝내지_못한다(text, ok):
    doc = paras("이상값의 기준은 3으로 하였다. 평균은 3.84였다.")
    assert codes(fix(text, doc, ("기준", "기준은 3", "기준은 2"), [edit("p0", "기준은 3", "기준은 2")])) == ([] if ok else ["reanalysis"])


def test_옮긴_말을_고치면_알린다():
    doc = paras("“저는 중도 포기 생각을 자주 했어요.” (참여자 C)", "이른바 “중도 포기”는 흔하다.")
    r = fix("중도 포기를 학업 중단으로 바꾸세요.", doc, ("용어", "중도 포기", "학업 중단"), [edit("p0", "중도 포기", "학업 중단"), edit("p1", "중도 포기", "학업 중단")])
    assert codes(r) == [] and len(r.notes) == 1


@pytest.mark.parametrize("new,want", [("from March 9 to April 3, 2026", []), ("from 9 March to 3 April 2026", []), ("from March 8 to April 3, 2026", ["no_source"]), ("from May 9 to April 3, 2026", ["no_source"])])
def test_영문_날짜는_국문_날짜를_출처로_쓴다(new, want):
    doc = paras("2026년 3월 9일부터 4월 3일까지 조사하였다.", "Data were collected online.")
    assert codes(fix("영문에도 기간을 넣으세요.", doc, ("기간", "", new), [edit("p1", "online", f"online {new}", ("block", "p0", "2026년 3월 9일부터 4월 3일까지"))])) == want


def test_출처의_두_값을_비로_쓴다():
    doc = make([("para", "학습과 시험을 7:3으로 나누었다."), ("table", [["구분", "비율(%)"], ["학습", "80.0"], ["시험", "20.0"]])])
    src = [("block", "t1r2c2p0", "80.0"), ("block", "t1r3c2p0", "20.0")]
    for new, want in (("8:2", []), ("9:1", ["no_source", "no_source"])):
        assert codes(fix("표와 맞추세요.", doc, ("비", "7:3", new), [edit("p0", "7:3", new, *src)])) == want


def test_할_일의_표_번호는_표의_제목으로_바꾼다():
    r = check(ctx(), Submission("student", "확인하세요.", todos=[Todo("표를 보세요.", ["t1"]), Todo("없는 표", ["t9"])], reanalysis=False))
    assert codes(r) == ["no_block"] and r.submission.todos[0].block_ids == ["p5"]


def test_수정은_글의_차례로_모은다():
    edits = [Edit("p13", 0, 1, "가", "나"), Edit("p8", 0, 1, "가", "나"), Edit("p37", 0, 1, "가", "나")]
    assert [e.block_id for e in combine({"o1": edits})] == ["p8", "p13", "p37"]


def test_부딪침은_자리_번호_없이_알린다():
    doc = paras("정확도는 85.7%이다.")
    clash = {"o1": [Edit("p0", 5, 9, "85.7", "87.5")], "o2": [Edit("p0", 5, 10, "85.7%", "0.857")]}
    said = bundles(clash, doc, {"o1": "표와 맞추세요.", "o2": "소수로 쓰세요."})[0].conflict
    assert "p0" not in said and "표와 맞추세요." in said and "1번째 문단" in said
    assert "p0" not in bundles(clash)[0].conflict


def test_모집한_인원은_통계와_상관없이_고친다():
    doc = make([("para", "모집한 70명 가운데 45명이 끝까지 하였고 40명을 분석하였다."), ("caption", "표 1. 결과 (N=40)"), ("table", [["구분", "N", "평균"], ["남", "20", "3.7"], ["여", "20", "3.9"]])])
    s = lambda old, new: fix(f"{old}이 아니라 {new}입니다.", doc, ("인원", old, new), [edit("p0", old, new)])  # noqa: E731
    assert codes(s("70명", "75명")) == []
    assert codes(s("40명", "38명")) == ["reanalysis"]


def test_다른_의견이_바꾼_분석_인원에_맞추는_것은_막지_않는다():
    doc = survey()
    cap = doc.get("p5").text
    at = cap.index("118")
    for new, want in (("113", []), ("114", ["reanalysis"])):
        c = ctx("인원을 표에 맞추세요.", doc)
        c.moved = [Edit("p5", at, at + 3, "118", "113"), Edit("t2r2c2p0", 0, 2, "59", "54")]
        s = Submission("fix", "맞추었습니다.", [Change("표기", "분석하였다", "분석하였다")], [edit("p3", "118명을", f"{new}명을", ("block", "p5", new))])
        got = codes(check(c, s))
        assert ("reanalysis" in got) is bool(want) and "no_source" not in got


def test_받은_퍼센트를_소수로_옮긴다():
    doc = paras("정확도는 87.5%였다.", "정확도 87.5%는 높다.")
    c = ctx("소수 셋째 자리로 적으세요.", doc)
    c.answers = [Answer("student", "새 값", "o2", (("p0:5-9", "82.3"),))]
    said = Tools(c).run("calc", {"expression": "82.3/100", "inputs": [{"kind": "answer", "ref": "a1", "value": "82.3%"}]})
    assert said == "calc1: 82.3/100 = 0.823"
    s = Submission("fix", "옮겼습니다.", [Change("표기", "87.5%", "0.823")], [edit(f"p{i}", "87.5%", "0.823", ("calc", "calc1", "0.823")) for i in (0, 1)])
    assert codes(check(c, s)) == []


def test_백분율과_소수는_같은_값이다():
    doc = paras("정확도는 87.5%이다. 재현율은 0.812이다. 평균은 0.62이다.", "값은 다음과 같다.")
    for new, source, want in (("0.875", "87.5", []), ("81.2%", "0.812", []), ("0.857", "87.5", ["no_source"]), ("62%", "0.62", ["no_source"])):
        assert codes(fix("맺음말에도 쓰세요.", doc, ("값", "다음과", new), [edit("p1", "다음과", new, ("block", "p0", source))])) == want
    c = ctx("백분율로 쓰세요.", doc)
    assert Tools(c).run("calc", {"expression": "0.812*100", "inputs": [{"kind": "block", "ref": "p0", "value": "0.812"}]}) == "calc1: 0.812*100 = 81.2"


def test_바꾼_말_뒤의_조사를_함께_고친다():
    doc = paras("윈도우를 열었다.")
    s = lambda *edits: fix("환기창으로 통일하세요.", doc, ("용어", "윈도우", "환기창"), list(edits))  # noqa: E731
    r = s(edit("p0", "윈도우", "환기창"))
    assert codes(r) == [] and after(doc, r.submission.edits).get("p0").text == "환기창을 열었다."
    r = s(Edit("p0", 0, 3, "윈도우", "환기창"), Edit("p0", 3, 4, "를", "만"))
    assert after(doc, r.submission.edits).get("p0").text == "환기창만 열었다."


def test_부딪침의_조사가_자연스럽다():
    clash = {"o1": [Edit("p0", 0, 3, "윈도우", "환기창")], "o2": [Edit("p0", 0, 3, "윈도우", "창호")]}
    said = bundles(clash)[0].conflict
    assert "「윈도우」를 「환기창」으로" in said and "「창호」로" in said and "(" not in said


@pytest.mark.parametrize("title", ["Chapter 1 Introduction", "CHAPTER 1. Introduction", "Chapter I Introduction", "제1장 서론"])
def test_영문_장_제목도_장으로_본다(title):
    doc = make([("heading", title), ("para", "연구의 목적은 1장에 적었다."), ("para", "방법은 뒤에 적는다.")])
    ok = Submission("fix", "x", [Change("위치", "뒤에", "1장에")], [edit("p2", "뒤에", "1장에")])
    bad = Submission("fix", "x", [Change("위치", "뒤에", "4장에")], [edit("p2", "뒤에", "4장에")])
    assert check(ctx("적은 곳을 밝히세요.", doc), ok).issues == []
    assert "no_reference" in codes(check(ctx("적은 곳을 밝히세요.", doc), bad))


def test_없는_영문_장을_가리키면_막는다():
    doc = make([("heading", "Chapter 1 Introduction"), ("para", "The method is described later.")])
    for no, want in ((1, []), (4, ["no_reference"])):
        s = Submission("fix", "x", [Change("위치", "later", f"in Chapter {no}")], [edit("p1", "later", f"in Chapter {no}")])
        assert codes(check(ctx("적은 곳을 밝히세요.", doc), s)) == want


def ask(question):
    return codes(check(ctx("표를 그대로 두세요."), Submission("ask", "두 의견이 다릅니다.", question=question)))


@pytest.mark.parametrize(
    "question",
    [
        "심사위원 1은 표를 그대로 두라고 하셨고, 심사위원 2는 빼라고 하셨습니다. 어느 쪽으로 할까요?",
        "심사위원 1은 표를 그대로 두라고 하셨고 심사위원 2는 빼라고 제안하셨습니다. 어느 쪽으로 할까요?",
        "한 분은 「표를 그대로 두세요」 이라고 지적하셨습니다. 어느 쪽으로 할까요?",
        "표를 그대로 두라고 하시고, 출판 기준에 맞추라고도 하셨습니다. 어느 쪽으로 할까요?",
        "표를 빼라고 하셨고(심사 의견), 본문은 두라고 하셨습니다. 어느 쪽으로 할까요?",
    ],
)
def test_의견을_옮긴_말을_문헌으로_읽지_않는다(question):
    assert ask(question) == []


@pytest.mark.parametrize("cited", ["한서윤(2021)", "한서윤, 2021)", "한서윤(인쇄 중)", "한서윤, 심사 중", "한서윤(출판)", "한서윤, in press", "한서윤의 연구", "한서윤은 다르게 주장"])
def test_질문에_지어낸_문헌은_계속_막는다(cited):
    assert "told_number" in ask(f"선행연구({cited})에 맞추어 표를 뺄까요, 아니면 그대로 둘까요?")


def test_다시_계산할_곳의_이름에_자동_번호를_넣는다():
    section = ("1.1 연구 결과",)
    doc = Document("시험", [Block("p0", "heading", "연구 결과", section, number="1.1"), Block("p1", "caption", "만족도 (N=118)", section, number="표 1."), *(Block(f"t1r{i}c{j}p0", "cell", t, section, table="t1", row=i, col=j) for i, row in enumerate([["구분", "N", "평균"], ["남", "59", "3.7"], ["여", "59", "3.9"]], 1) for j, t in enumerate(row, 1)), Block("fn1p0", "footnote", "평균은 3.84였다.", editable=False, number="2")])
    todos = recalc_todos(doc, [Change("분석 인원", "118명", "", is_count=True)])
    assert [t.text for t in todos] == ["다시 계산할 값이 있는 곳: 표 1, 각주 2"]


# --- 3차 공격 시험에서 찾은 결함. 문장은 새로 썼다 ---


BACK = "4학년 응답자 가운데 5명은 시범 운영을 도운 학생입니다. 빼고 다시 분석하세요."


def recounted(edits, changes, said=BACK):
    """예시 원고에서 118명을 113명으로 다시 분석한 값을 받은 상태."""
    from pathlib import Path

    from doejipi.docx_read import read_docx

    doc = read_docx(Path(__file__).parent.parent / "example" / "캡스톤_보고서.docx")
    got = Answer("student", "분석을 다시 해서 아래 값이 바뀌었습니다.", "o1", (("t1r5c3p0:0-2", "17"), ("t1r6c3p0:0-3", "113"), ("t2r2c2p0:0-3", "113"), ("p10:101-104", "113"), ("p15:14-18", "113")))
    c = Context(doc, Opinion("o1", said), read={b.id for b in doc.blocks}, answers=[got])
    return {i.code for i in check(c, Submission("fix", "의견대로 고쳤습니다.", [Change(*x) for x in changes], edits)).issues} - {"spot_missing"}


LEFT = "빈칸이 많은 2부를 뺀 118명의 응답을 분석하였다."
FEED, GOT = ("feedback", "o1", "5명"), ("answer", "a1", "113")


@pytest.mark.parametrize(
    "block, old, new",
    [
        ("p10", LEFT, "빈칸이 많은 2부와 시범 운영을 도운 4학년 응답자 5명을 제외한 113명의 응답을 분석하였다."),
        ("p10", "2부를 뺀 118명", "2부와 시범 운영을 도운 4학년 5명을 뺀 113명"),
        ("p10", "빈칸이 많은 2부를 뺀", "빈칸이 많은 2부와 시범 운영을 도운 4학년 응답자 다섯 명을 제외한"),
        ("p2", "학생 120명을 분석하여", "학생 113명을 분석하여"),
    ],
)
def test_다시_분석한_뒤_의견대로_뺐다고_쓰면_통과한다(block, old, new):
    assert recounted([edit(block, old, new, FEED, GOT)], [("분석 인원", old, new)]) == set()


@pytest.mark.parametrize(
    "old, new",
    [
        (LEFT, "빈칸이 많은 2부와 시범 운영을 도운 4학년 응답자 6명을 제외한 113명의 응답을 분석하였다."),
        ("빈칸이 많은 2부를 뺀", "빈칸이 많은 2부와 시범 운영을 도운 4학년 응답자 여섯 명을 제외한"),
        ("2부를 뺀 118명", "2부와 시범 운영을 도운 3학년 5명을 뺀 113명"),
        ("2부를 뺀 118명", "2부와 시범 운영을 도운 4학년 5명을 뺀 114명"),
        ("2부를 뺀 118명", "2부를 뺀 5명"),
    ],
)
def test_다시_분석한_뒤에도_의견과_답에_없는_것은_막는다(old, new):
    assert recounted([edit("p10", old, new, FEED, GOT)], [("분석 인원", old, new)]) & {"reanalysis", "no_source"}


def test_의견이_집은_말을_길게_적어도_나머지_자리를_묻는다():
    doc = make([("para", "교내 텃밭의 급수기를 고쳤다."), ("para", "급수기는 아침마다 켜진다.")])
    s = Submission("fix", "바꿨다", [Change("용어", "텃밭의 급수기", "텃밭의 물주개")], [edit("p0", "급수기를", "물주개를")])
    for said in ("'급수기'는 '물주개'로 쓰세요.", "급수기는 물주개로 쓰세요."):
        r = check(ctx(said, doc), s)
        assert codes(r) == ["spot_missing"] and "p1:0-3" in r.issues[0].message
    both = replace(s, edits=[*s.edits, edit("p1", "급수기는", "물주개는")])
    assert codes(check(ctx("'급수기'는 '물주개'로 쓰세요.", doc), both)) == []
    assert codes(check(ctx("'텃밭의 급수기'는 '텃밭의 물주개'로 쓰세요.", doc), s)) == []


def test_기록의_건수는_사람_수의_출처가_아니다():
    doc = make([("para", "대출 기록 740건을 모았다."), ("para", "도서관을 살펴보았다."), ("para", "설문 응답 52건을 모았다.")])

    def go(new, ref, value):
        s = Submission("fix", "x", [Change("글", "도서관을", new)], [edit("p1", "도서관을", new, ("block", ref, value))])
        return codes(check(ctx("이용 규모도 쓰세요.", doc), s))

    assert go("이용자 740명의 도서관을", "p0", "740건") == ["no_source"]
    assert go("대출 기록 740건의 도서관을", "p0", "740건") == []
    assert go("응답자 52명의 도서관을", "p2", "52건") == []


def test_뺀_수에_비율만_보태는_것은_재분석이_아니다():
    old = "중복 응답 8명을 제외하고"

    def go(new):
        doc = make([("para", f"신청자 200명 가운데 {old} 192명을 분석하였다."), *STAT])
        return codes(fix("뺀 비율도 쓰세요.", doc, ("비율", old, new), [edit("p0", old, new, ("block", "p0", "8명"), ("calc", "calc1", "4.0"))], ("8/200*100", 4)))

    assert "reanalysis" not in go("중복 응답 8명(4.0%)을 제외하고")
    assert "no_source" in go("중복 응답 8명(4.3%)을 제외하고")
    assert "reanalysis" in go("중복 응답과 3학년 8명(4.0%)을 제외하고")


def test_분석과_상관없는_사람_수는_의견대로_고친다():
    doc = make([("para", "문항은 사서 세 명의 자문을 받아 다듬었다."), ("para", "참여자 90명의 자료를 분석하였다."), *STAT])
    assert codes(fix("자문한 사서는 네 명입니다.", doc, ("자문", "사서 세 명", "사서 네 명"), [edit("p0", "세 명", "네 명", ("feedback", "o1", "네 명"))])) in ([], ["spot_missing"])
    assert codes(fix("참여자는 95명입니다.", doc, ("참여자", "참여자 90명", "참여자 95명"), [edit("p1", "90명", "95명", ("feedback", "o1", "95명"))])) == ["reanalysis"]


def test_할_일에_이미_바뀐_옛값을_쓰면_막는다():
    doc = make([("para", "온도는 30분마다 쟀다."), ("para", "끝.")])
    c = ctx("그 간격으로 잰 까닭을 쓰세요.", doc)
    c.moved = [Edit("p0", 4, 6, "30", "20")]

    def go(text):
        return codes(check(c, Submission("student", "직접 쓰셔야 합니다.", todos=[Todo(text)])))

    assert go("온도를 30분마다 잰 까닭을 써 주세요.") == ["told_number"]
    assert go("온도를 20분마다 잰 까닭을 써 주세요.") == []
    assert go("간격을 30분에서 20분으로 바꾼 까닭을 써 주세요.") == []


def test_할_일의_개수는_다른_단위의_값을_출처로_삼지_않는다():
    doc = make([("table", [["참여자", "나이"], ["가", "43"], ["나", "57"]]), ("para", "센서 26대를 달았다.")])

    def go(text):
        return codes(check(ctx("자료를 다시 살피세요.", doc), Submission("student", "직접 보셔야 합니다.", todos=[Todo(text)])))

    assert go("사진 43개를 다시 봐 주세요.") == ["told_number"]
    assert go("이용자 26명에게 다시 물어봐 주세요.") == ["told_number"]
    assert go("센서 26대를 다시 봐 주세요.") == go("43세 참여자의 말을 다시 봐 주세요.") == []


def test_새_그림을_그리라는_할_일은_통과한다():
    doc = make([("para", "과정은 네 단계이다.")])

    def go(text):
        return codes(check(ctx("과정을 그림으로 보여 주세요.", doc), Submission("student", "직접 그리셔야 합니다.", todos=[Todo(text)])))

    assert go("네 단계를 그림 2로 그려 주세요.") == []
    assert go("그림 2를 보고 설명을 고쳐 주세요.") == go("그림 2로 그린 과정을 고쳐 주세요.") == ["told_number"]


def test_앞_마디에_보탠_말은_뺀_대상이_아니다():
    doc = make([("para", "설문지 160부를 나누어 주고 124부를 거두었으며(회수율 77.5%), 6부를 뺀 118부를 분석하였다."), *STAT])
    new = "거두었고 36부는 거두지 못하였으며"
    r = fix("거두지 못한 부수도 쓰세요.", doc, ("부수", "거두었으며", new), [edit("p0", "거두었으며", new, ("calc", "calc1", "36"))], ("160-124", 36))
    assert "reanalysis" not in codes(r)


# --- 맞던 셈이 어긋나는 것 ---

HANDED = "설문지 150부를 나누어 주고 120부를 돌려받았으며, 빈칸이 많은 2부를 뺀 118명의 응답을 분석하였다."


@pytest.mark.parametrize(
    "text, changes, told",
    [
        (HANDED, [("118", "113")], "120 − 2 = 118"),
        (HANDED, [("2부를 뺀 118명", "2부와 4학년 5명을 뺀 113명")], ""),
        (HANDED, [("2부를 뺀 118명", "2부와 4학년 다섯 명을 뺀 113명")], ""),
        (HANDED, [(", 빈칸이 많은 2부를 뺀 118명의", ", 이 가운데 113명의")], ""),  # 뺀 수를 더 말하지 않는다
        ("응답자는 남학생 60명, 여학생 58명으로 모두 118명이다.", [("60명", "57명"), ("118명", "113명")], "60 + 58 = 118"),
        ("응답자는 남학생 60명, 여학생 58명으로 모두 118명이다.", [("60명", "57명"), ("58명", "56명"), ("118명", "113명")], ""),
        ("응답자 118명은 남학생 60명과 여학생 58명이다.", [("118명", "113명"), ("60명", "55명")], ""),
        ("응답자는 118명이고 면담에는 5명이 참여하였다.", [("118명", "113명")], ""),
    ],
)
def test_맞던_셈이_고친_뒤에_어긋나면_알린다(text, changes, told):
    doc = paras(text)
    edits = [Edit(doc.blocks[0].id, text.index(old), text.index(old) + len(old), old, new, []) for old, new in changes]
    got = _broken_sums(doc, edits)
    assert (told in got[0] if told else not got), got


# --- 선택에도 근거를 댄다 ---

TWICE = "안내문을 다시 볼 수 없었다는 설명이 방법과 논의에 반복됩니다. 두 곳 중 문장 하나만 빼 주세요."
TWO = ["논의의 문장을 뺍니다.", "방법의 문장을 뺍니다."]


def chosen(feedback, ways, basis=None, decision="fix", answers=(), heard=""):
    """의견대로 하는 길과 고른 근거만 다른 답을 검사한다."""
    doc = paras("참가자는 안내문을 다시 볼 수 없었다.", "이 점은 실제 공지와 다르다. 안내문을 다시 볼 수 없었기 때문이다.", "본 연구에서 절차는 방법에만 적는다.")
    at = doc.blocks[1].text.index(" 안내문을")
    old = doc.blocks[1].text[at:]
    sub = Submission(decision, "겹치는 문장을 뺐습니다.", [Change("겹치는 문장", old.strip(), "")], [Edit(doc.blocks[1].id, -1, -1, old, "", [])] if decision == "fix" else [], ways=ways, basis=Source(*basis) if basis else None, question="방법과 논의 가운데 어느 문장을 뺄까요?" if decision == "ask" else "")
    ctx = Context(doc, Opinion("o1", feedback), read={b.id for b in doc.blocks}, answers=list(answers), heard=heard)
    return [i.code for i in check(ctx, sub).issues if i.code in ("no_basis", "bad_basis", "left_open", "ask_with_basis")]


@pytest.mark.parametrize(
    "ways, basis, want",
    [
        (TWO, None, ["no_basis"]),  # 까닭만 대고 골랐다
        (TWO, ("block", "p2", "절차는 방법에만 적는다"), []),  # 원고가 정해 두었다
        (TWO, ("block", "p2", "논의에는 적지 않는다"), ["bad_basis"]),  # 원고에 없는 글
        (TWO, ("block", "p2", "방법"), ["bad_basis"]),  # 어디에나 있는 낱말
        (TWO, ("block", "p99", "절차는 방법에만 적는다"), ["bad_basis"]),
        (TWO, ("feedback", "", "두 곳 중 문장 하나만 빼 주세요"), ["bad_basis"]),  # 고르라는 말은 고른 근거가 아니다
        (TWO, ("feedback", "", "논의에서 빼세요"), ["bad_basis"]),
        (TWO[:1], None, ["left_open"]),  # 고를 것이 있는 의견에 길이 하나라고 했다
    ],
)
def test_길이_둘이면_하나로_정해_주는_원문이_있어야_고친다(ways, basis, want):
    assert chosen(TWICE, ways, basis) == want


def test_의견이_정해_주었으면_그_낱말이_근거다():
    said = "두 곳에 겹치는 문장이 있습니다. 논의 쪽을 빼 주세요."
    assert chosen(said, TWO, ("feedback", "", "논의 쪽을 빼 주세요")) == []
    assert chosen(said, TWO[:1]) == [] and chosen(said, TWO) == ["no_basis"]


def test_받은_답도_근거가_된다():
    got = [Answer("professor", "논의에서 빼세요.")]
    assert chosen(TWICE, TWO, ("answer", "a1", "논의에서 빼세요"), answers=got) == []
    assert chosen(TWICE, TWO[:1], answers=got) == []  # 답을 받아 길이 하나가 되었다
    assert chosen(TWICE, TWO, ("answer", "a1", "방법에서 빼세요"), answers=got) == ["bad_basis"]


def test_하나로_정해_주는_글을_찾고도_여쭤보면_막는다():
    assert chosen(TWICE, TWO, decision="ask") == []
    assert chosen(TWICE, TWO, ("block", "p2", "절차는 방법에만 적는다"), decision="ask") == ["ask_with_basis"]


def test_가려_둔_칸을_합계에서_빼어_채우는_것은_다시_분석이_아니다():
    rows = [["구분", "인원(명)"], ["본인", "61"], ["자녀", "13"], ["요양보호사", "5명 미만"], ["합계", "78"]]
    doc = make([("para", "대상자 78명의 만족도 평균은 3.84(SD=0.62)였다."), ("caption", "표 1. 식사를 준비하는 사람 (N=78)"), ("table", rows)])
    said = "표 1의 요양보호사 칸은 합계에서 빼면 나옵니다. 숫자로 적으세요."
    assert codes(fix(said, doc, ("가린 인원", "5명 미만", "4"), [edit("t1r4c2p0", "5명 미만", "4", ("calc", "calc1", "4"))], ("78-61-13", 4))) == []
    # 적혀 있던 인원을 셈으로 바꾸는 것은 여전히 막는다
    assert codes(fix(said, doc, ("자녀", "13", "12"), [edit("t1r3c2p0", "13", "12", ("calc", "calc1", "12"))], ("78-61-5", 12))) == ["reanalysis"]


@pytest.mark.parametrize("reason, want", [("2.2 설문에 실시한 기간이 이미 적혀 있습니다.", []), ("3.4 설문에 실시한 기간이 이미 적혀 있습니다.", ["told_number"]), ("평균은 2.2입니다. 2.2 설문을 보세요.", ["told_number"])])
def test_원고의_제목을_번호까지_부른_것은_지어낸_수가_아니다(reason, want):
    for title in ("2.2 설문", ("설문", "2.2")):  # 손으로 친 번호와 워드가 자동으로 붙인 번호
        doc = make([("heading", title if isinstance(title, str) else title[0]), ("para", "설문은 2026년 10월에 하였다.")])
        if not isinstance(title, str):
            doc = replace(doc, blocks=[replace(doc.blocks[0], number=title[1]), *doc.blocks[1:]])
        ctx = Context(doc, Opinion("o1", "설문을 언제 했는지 적으세요."), read={b.id for b in doc.blocks})
        assert [i.code for i in check(ctx, Submission("already", reason, quotes=[Quote(doc.blocks[1].id, doc.blocks[1].text)])).issues if i.code == "told_number"] == want
