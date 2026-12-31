"""걸린 의견 찾기. 모델을 부르지 않는다."""

from decimal import Decimal

import pytest
from samples import make, survey

from doejipi.links import Link, analysis, links, order, unsure
from doejipi.schema import Change, Edit, Opinion, Quote, Result, Source, SpotAnswer, Submission
from doejipi.verify import Calculation, Context, locate

DOC = survey()


def redo(i="o2", changes=(Change("분석 인원", "118명", "113명", [], True),), spots=(), doc=DOC):
    return Result(i, Submission("student", "다시 분석해야 합니다.", changes=list(changes), spots=list(spots)), "student")


def fix(block, old, new, *sources, i="o5", calcs=(), doc=DOC, spots=()):
    ctx = Context(doc, Opinion(i, "고치세요."), calcs={c.id: c for c in calcs})
    found, issue = locate(doc, Edit(block, -1, -1, old, new, [Source(*s) for s in sources]))
    assert issue is None, issue
    return Result(i, Submission("fix", "고칩니다.", edits=found, spots=list(spots)), "fix", context=ctx)


def spot(block, text, answer="recalc", doc=DOC):
    s = doc.get(block).text.index(text)
    return SpotAnswer(f"{block}:{s}-{s + len(text)}", answer, "이유")


def pairs(*results, doc=DOC):
    return [(x.before, x.after, x.block_ids) for x in links(doc, results)]


def test_바뀔_인원을_출처로_쓴_의견이_걸린다():
    got = links(DOC, [redo(), fix("p1", "120명", "118명", ("block", "p3", "118명"))])
    assert got == [Link("o2", "o5", ["p3"], "2번 의견대로 다시 분석하면 여기에 쓴 118명도 바뀔 수 있습니다.")]


@pytest.mark.parametrize("block, old, new", [("p7", "3.84", "3.8"), ("t2r2c3p0", "3.71", "3.7"), ("t1r2c3p0", "50.0", "50"), ("p7", "t=2.31", "t=2.3")])
def test_바뀔_통계값을_고친_의견이_걸린다(block, old, new):
    assert pairs(redo(), fix(block, old, new)) == [("o2", "o5", [block])]


@pytest.mark.parametrize("block, old, new", [("p3", "150부", "160부"), ("p3", "120부를 회수", "121부를 회수"), ("p3", "80.0%", "80%"), ("p3", "설문지", "질문지"), ("p7", "이용 만족도의", "이용만족도의"), ("p4", "5점", "7점"), ("p10", "2023", "2022"), ("p7", "유의하였다", "통계적으로 유의하였다")])
def test_같은_문단이라도_바뀔_값과_상관없으면_걸리지_않는다(block, old, new):
    assert pairs(redo(), fix(block, old, new)) == []


def test_출처도_값으로_본다():
    assert pairs(redo(), fix("p1", "120명", "150명", ("block", "p3", "150부"))) == []
    both = fix("p1", "120명", "2부", ("block", "p3", "불성실 응답 2부를 제외한 118명"))
    assert pairs(redo(), both) == []


def test_계산에_넣은_값과_계산을_거친_출처까지_따라간다():
    one = Calculation("calc1", "118-59", Decimal(59), [Source("block", "p3", "118명"), Source("block", "t1r2c2p0", "59")])
    two = Calculation("calc2", "59/150*100", Decimal("39.33"), [Source("calc", "calc1", "59"), Source("block", "p3", "150부")])
    assert pairs(redo(), fix("p3", "80.0%", "39.3%", ("calc", "calc2", "39.3"), calcs=[one, two])) == [("o2", "o5", ["p3", "t1r2c2p0"])]


def test_식에_쓰지_않은_재료와_상관없는_계산은_걸리지_않는다():
    c = Calculation("calc1", "120/150*100", Decimal(80), [Source("block", "p3", "120부"), Source("block", "p3", "150부"), Source("block", "p5", "118")])
    assert pairs(redo(), fix("p3", "80.0%", "80%", ("calc", "calc1", "80"), calcs=[c])) == []


def test_서로_부르는_계산에도_멈추지_않는다():
    a = Calculation("calc1", "118+1", Decimal(119), [Source("calc", "calc2", "118")])
    b = Calculation("calc2", "119-1", Decimal(118), [Source("calc", "calc1", "119")])
    assert pairs(redo(), fix("p1", "120명", "119명", ("calc", "calc1", "119"), calcs=[a, b])) == []


def test_출처_없이_의견의_값을_넣어도_걸린다():
    assert [x[:2] for x in pairs(redo(), fix("p1", "120명", "118명"))] == [("o2", "o5")]
    assert [x[:2] for x in pairs(redo(), fix("p1", "120명", "118명", ("feedback", "o5", "118명")))] == [("o2", "o5")]


def test_다시_계산으로_남긴_자리를_쓴_의견이_걸린다():
    left = fix("p1", "120명", "118명", i="o1", spots=[spot("p7", "3.84")])
    got = links(DOC, [left, fix("p7", "3.84", "3.8"), fix("p7", "0.62", "0.6", i="o6")])
    assert [(x.before, x.after, x.why) for x in got] == [("o1", "o5", "1번 의견에서 남겨 둔 값을 다시 계산하면 여기에 쓴 3.84도 바뀔 수 있습니다.")]


def test_그대로_두기로_한_자리는_바뀔_값이_아니다():
    assert pairs(redo(spots=[spot("p3", "118", "keep")]), fix("p1", "120명", "118명", ("block", "p3", "118명"))) == []


def test_이미_반영됨의_근거에_바뀔_값이_있으면_걸린다():
    def already(text):
        return Result("o3", Submission("already", "있습니다.", quotes=[Quote("p3", text)]), "already")

    got = links(DOC, [redo(), already("불성실 응답 2부를 제외한 118명을 분석하였다")])
    assert [x.why for x in got] == ["2번 의견대로 다시 분석하면 근거로 든 문장의 118명도 바뀔 수 있습니다."]
    assert pairs(redo(), already("설문지 150부를 배포하여")) == []


def test_인원이_바뀌지_않는_의견과_풀지_못한_의견은_앞이_되지_않는다():
    after = fix("p7", "3.84", "3.8")
    assert pairs(redo(changes=[Change("제목", "만족도", "의도")]), after) == []
    failed = redo()
    failed.status = "unsolved"
    assert pairs(failed, after) == []


def test_몇_명인지_적지_않아도_표를_만든_인원으로_찾는다():
    blank = redo(changes=[Change("1학년 응답", "", "", [], True)])
    assert pairs(blank, fix("p1", "120명", "118명", ("block", "p3", "118명"))) == [("o2", "o5", ["p3"])]


def test_분석_방법만_바뀌면_통계값만_바뀌고_인원과_구성_비율은_그대로다():
    way = redo(changes=[Change("검정 방법", "t검정", "분산분석")])
    assert pairs(way, fix("p7", "3.84", "3.8")) == []  # 다시 분석한다고 적지 않았다
    way.submission.reanalysis = True
    assert pairs(way, fix("p7", "3.84", "3.8")) == [("o2", "o5", ["p7"])]
    assert pairs(way, fix("t2r2c3p0", "3.71", "3.7")) == [("o2", "o5", ["t2r2c3p0"])]
    assert pairs(way, fix("p1", "120명", "118명", ("block", "p3", "118명"))) == []
    assert pairs(way, fix("t1r2c3p0", "50.0", "50")) == []
    assert {n.text for _, n in analysis(DOC, [])} >= {"3.84", "0.62", "2.31", "3.97"} and not {"118", "59", "120"} & {n.text for _, n in analysis(DOC, [])}


def test_인원이_적히지_않은_원고에서도_통계값을_찾는다():
    doc = make([("heading", "결과"), ("para", "만족도의 평균은 4.10이었다. 면담한 3명은 만족했다고 답하였다.")])
    assert [n.text for _, n in analysis(doc, [])] == ["4.10"]


OTHER = make(
    [
        ("heading", "1. 방법"),  # p0
        ("para", "예비조사는 30명에게 하였고 평균은 3.20이었다. 본조사는 200명을 분석하였다."),  # p1
        ("caption", "표 1. 예비조사 결과 (N=30)"),  # p2
        ("table", [["구분", "평균"], ["만족도", "3.20"]]),
        ("caption", "표 2. 본조사 결과 (N=200)"),  # p3
        ("table", [["구분", "평균(점)"], ["만족도", "4.10"]]),
        ("para", "만족도는 4.10점이었다. 김가온(2020)은 평균 3.95를 보고하였다. 평균 3.5점 이상을 높다고 보았다."),  # p4
    ]
)


@pytest.mark.parametrize("block, old, hit", [("p1", "3.20", False), ("t1r2c2p0", "3.20", False), ("t2r2c2p0", "4.10", True), ("p4", "4.10점", True), ("p4", "3.95", False), ("p4", "3.5점", False), ("p1", "30명", False)])
def test_다른_조사와_다른_논문의_값과_기준은_바뀔_값이_아니다(block, old, hit):
    got = pairs(redo(changes=[Change("분석 인원", "200명", "190명", [], True)]), fix(block, old, "9.99", doc=OTHER), doc=OTHER)
    assert bool(got) is hit


def test_값이_여럿이면_둘만_보이고_자기_자신은_걸리지_않는다():
    many = fix("p7", "3.84(SD=0.62)였고, 성별 차이는 유의하였다(t=2.31", "3.8(SD=0.6)였고, 성별 차이는 유의하였다(t=2.3")
    got = links(DOC, [redo(), many])
    assert got[0].why == "2번 의견대로 다시 분석하면 여기에 쓴 3.84, 0.62 등도 바뀔 수 있습니다."
    assert pairs(fix("p7", "3.84", "3.8", spots=[spot("p7", "3.84")])) == []


def test_순서는_먼저_할_일부터이고_상관없으면_원래대로다():
    def link(a, b):
        return Link(a, b, [], "")

    assert order(["o1", "o2", "o3"], []) == ["o1", "o2", "o3"]
    assert order(["o1", "o2", "o3"], [link("o3", "o1")]) == ["o2", "o3", "o1"]
    assert order(["o1", "o2", "o3", "o4"], [link("o2", "o3"), link("o3", "o2"), link("o3", "o1")]) == ["o2", "o3", "o1", "o4"]
    assert order(["o1", "o2"], [link("o1", "o2"), link("o2", "o1")]) == ["o1", "o2"]
    assert order(["o1", "o2"], [link("o9", "o1"), link("o1", "o1")]) == ["o1", "o2"]


def test_서로_물린_두_의견도_찾는다():
    a = fix("p7", "3.84", "3.8", i="o1", spots=[spot("p7", "0.62")])
    b = fix("p7", "0.62", "0.6", i="o2", spots=[spot("p7", "3.84")])
    got = links(DOC, [a, b])
    assert [(x.before, x.after) for x in got] == [("o1", "o2"), ("o2", "o1")] and order(["o1", "o2"], got) == ["o1", "o2"]


# --- 다시 분석하면 바뀌는 값을 빠뜨리지 않고, 바뀌지 않는 값은 끌어오지 않는다 ---

ALL = [Change("분석 인원", "200명", "", [], True)]


def found(text, table=None, caption="표 1. 분석 결과"):
    """(틀림없이 바뀌는 값, 학생에게 물을 값)"""
    doc = make([("heading", "결과"), ("para", text), *([("caption", caption), ("table", table)] if table else [])])
    return [n.text for _, n in analysis(doc, ALL)], [n.text for _, n in unsure(doc, ALL)]


@pytest.mark.parametrize(
    "text, sure, ask",
    [
        ("분산팽창계수(VIF)는 1.02에서 1.12 사이로 모두 10보다 작았다. 더빈-왓슨 값은 1.94였다.", ["1.02", "1.12", "1.94"], []),
        ("왜도는 -0.45~0.38이었다.", ["-0.45", "0.38"], []),
        ("평균은 각각 3.71과 3.97이었다.", ["3.71", "3.97"], []),
        ("CFI=.95, RMSEA=.05였다.", [".95", ".05"], []),
        ("신뢰도(Cronbach의 α)는 시간 관리 .88, 의사소통 .89였다.", [], [".88", ".89"]),
        ("재학생은 191명, 휴학생은 9명이다.", [], ["191", "9"]),
        ("In total, 200 students were surveyed (N = 200).", ["200", "200"], []),
        ("본 연구는 200명을 분석하였고 이는 나가상(2019)과 같다.", ["200"], []),
        ("이도담(2020)의 척도를 수정하여 사용하였고 신뢰도는 .88이었다.", [], [".88"]),
    ],
)
def test_인원이_바뀌면_바뀌는_값을_빠뜨리지_않는다(text, sure, ask):
    assert found(text) == (sure, ask)


@pytest.mark.parametrize(
    "text",
    [
        "예비조사의 신뢰도는 .81이었다.",
        "이도담(2020)이 보고한 신뢰도는 .85이다.",
        "학부생 50명의 신뢰도는 .77이었다.",  # 다른 집단. 분석한 사람은 200명이다
        "신뢰도가 .70 이상이면 믿을 만하다고 보았다.",
        "유의수준은 .05로 하였다.",
        "주. * p<.05, ** p<.01, *** p<.001",
        "앱의 버전은 3.12이고 무게는 2.4kg이다.",
    ],
)
def test_바뀌지_않는_값은_끌어오지_않는다(text):
    assert found(text) == ([], [])


def test_상관표는_별표가_있든_없든_모두_묻고_대각선은_묻지_않는다():
    assert found("표 1과 같다.", [["변수", "1", "2"], ["1. 가", "1", ""], ["2. 나", ".31***", "1"], ["3. 다", ".08", "-.12"]], "표 1. 변수의 상관")[0] == [".31", ".08", "-.12"]


TIMES = [["연결 방식", "평균(초)"], ["와이파이", "1.4"], ["LTE", "2.2"]]


@pytest.mark.parametrize(
    "text, table, asked",
    [
        ("휴대전화 2대로 사진을 100장씩 보내 시간을 쟀으며 표 1과 같다. 평균은 2.2초였다.", TIMES, False),
        ("응답 시간은 표 1과 같다.", [["연결 방식", "시험 횟수(회)", "평균(초)"], ["LTE", "100", "2.2"]], False),
        ("응답 시간은 표 1과 같다.", TIMES, True),  # 무엇을 잰 것인지 알 수 없으면 묻는다
        ("참여자가 사진을 10장씩 보내 쟀으며 표 1과 같다.", TIMES, True),  # 사람이 빠지면 바뀐다
    ],
)
def test_기기나_시행을_잰_표임이_적혀_있을_때만_묻지_않는다(text, table, asked):
    assert ("2.2" in found(text, table, "표 1. 응답 시간")[0]) is asked


def test_분석_방법이_바뀌면_시행을_잰_표도_묻는다():
    doc = make([("para", "사진을 100장씩 보내 쟀으며 표 1과 같다."), ("caption", "표 1. 응답 시간"), ("table", TIMES)])
    assert [n.text for _, n in analysis(doc, [])] == ["1.4", "2.2"]
