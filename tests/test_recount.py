"""다시 계산한 값을 받는 표: 어떤 값을 묻고, 무엇을 코드가 계산하는가."""

from decimal import Decimal

import pytest
from samples import make

from doejipi.recount import RecountError, elsewhere, fill, rows
from doejipi.schema import Block, Change, Document, Edit, Opinion, Submission
from doejipi.verify import after


def paper(head, body, caption="표 1. 응답자 특성 (N=118)", text="설문에 답한 118명을 분석하였다."):
    """표 하나와 문단 하나로 된 원고."""
    cells = [Block(f"t1r{r}c{c}p0", "cell", v, ("결과",), True, "t1", r, c) for r, row in enumerate([head, *body], 1) for c, v in enumerate(row, 1)]
    return Document("원고.docx", [Block("p0", "heading", "결과"), Block("p1", "para", text, ("결과",)), Block("p2", "caption", caption, ("결과",)), *cells], [], [])


GRADES = paper(["학년", "인원(명)", "비율(%)"], [["1학년", "28", "23.7"], ["2학년", "33", "28.0"], ["3학년", "35", "29.7"], ["4학년", "22", "18.6"], ["합계", "118", "100.0"]])
OUT = Opinion("o1", "4학년 5명은 빼고 다시 보세요.")


def student(*counts):
    return Submission("student", "원자료가 필요합니다.", [Change(what, old, "", [], True) for what, old in counts], reanalysis=True)


def by_old(doc, sub):
    return {r.old: r for r in reversed(rows(doc, sub))}


@pytest.mark.parametrize("counts", [[("분석 인원", "118명")], [("분석 인원", "118명"), ("4학년 응답자", "22명")], [("4학년 응답자", "22명")]])
def test_비율은_모델이_인원을_어떻게_적었든_코드가_계산한다(counts):
    got = by_old(GRADES, student(*counts))
    assert all(got[p].parts for p in ("23.7", "28.0", "29.7", "18.6"))
    assert {got[p].parts[1] for p in ("23.7", "18.6")} == {got["118"].id} and got["18.6"].parts[0] == got["22"].id


def test_인원이_그대로면_인원과_비율은_묻지_않는다():
    """분석 방법만 바꾸라는 의견."""
    assert not [r for r in rows(GRADES, student()) if r.unit in ("명", "%")]


def test_바뀌는_인원은_모델이_붙인_이름으로_맨_위에_묻는다():
    table = rows(GRADES, student(("분석 인원", "118명"), ("4학년 응답자", "22명")))
    assert [(r.old, r.label) for r in table[:2]] == [("22", "4학년 응답자"), ("118", "분석 인원")] and all(r.is_count for r in table[:2])
    assert len(by_old(GRADES, student(("분석 인원", "118명")))["118"].spots) == 3  # 합계 칸, 표 제목, 본문


def test_인원_두_개를_적은_답도_빠짐없이_채워진다():
    sub = student(("분석 인원", "118명"), ("4학년 응답자", "22명"))
    new = {"118": "113", "22": "17"}
    done, answer, calcs = fill(GRADES, OUT, sub, {r.id: new.get(r.old) for r in rows(GRADES, sub) if r.parts is None}, "a1")
    now = {e.old: e.new for e in done.edits}
    assert now.pop("=118") == "=113"  # 표 제목의 N=118
    assert now == {"118": "113", "22": "17", "23.7": "24.8", "28.0": "29.2", "29.7": "31.0", "18.6": "15.0"}
    assert calcs["calc1"].result == Decimal(28) / Decimal(113) * 100 and answer.about == "o1"


def test_다시_계산한_인원도_한글로_쓴_본문에는_한글로_넣는다():
    doc = paper(["학년", "인원(명)"], [["1학년", "96"], ["4학년", "22"], ["합계", "118"]],
                text="설문에 답한 백십팔 명을 분석하였다.")
    sub = student(("분석 인원", "118명"), ("4학년 응답자", "22명"))
    done, answer, _ = fill(doc, OUT, sub, {r.id: {"118": "113", "22": "17"}.get(r.old) for r in rows(doc, sub)}, "a1")
    assert after(doc, done.edits).get("p1").text == "설문에 답한 백십삼 명을 분석하였다."
    assert any(i.startswith("p1:") and n == "113" for i, n in answer.values)


def test_학년이_옆으로_놓인_표에서도_비율을_계산한다():
    doc = paper(["구분", "1학년", "2학년", "합계"], [["인원(명)", "48", "70", "118"], ["비율(%)", "40.7", "59.3", "100.0"]])
    got = by_old(doc, student(("분석 인원", "118명")))
    assert got["40.7"].parts == (got["48"].id, got["118"].id) and got["59.3"].parts == (got["70"].id, got["118"].id)


def test_쉼표가_든_인원도_읽는다():
    doc = paper(["성별", "인원(명)", "비율(%)"], [["남", "480", "40.0"], ["여", "720", "60.0"], ["합계", "1,200", "100.0"]], "표 1. 응답자 특성 (N=1,200)", "설문에 답한 1,200명을 분석하였다.")
    sub = student(("분석 인원", "1,200명"))
    got = by_old(doc, sub)
    assert got["40.0"].parts and got["60.0"].parts
    values = {r.id: {"480": "470", "1,200": "1,190"}.get(r.old) for r in rows(doc, sub) if r.parts is None}
    now = {e.old: e.new for e in fill(doc, OUT, sub, values, "a1")[0].edits}
    assert now["1,200"] == "1,190" and now["40.0"] == "39.5" and now["60.0"] == "60.5"


def test_비율의_짝이_하나로_정해지지_않으면_학생에게_묻는다():
    doc = paper(["집단", "사전(명)", "사후(명)", "비율(%)"], [["가", "59", "59", "50.0"], ["나", "59", "59", "50.0"], ["합계", "118", "118", "100.0"]])
    assert all(r.parts is None for r in rows(doc, student(("분석 인원", "118명"))) if r.unit == "%")


@pytest.mark.parametrize("bad, why", [("", "그대로"), ("약 백", "숫자로 읽을 수 없습니다"), ("112.5", "정수"), ("0", "0일 수 없습니다")])
def test_받을_수_없는_인원은_그_줄에_이유를_단다(bad, why):
    sub = student(("분석 인원", "118명"))
    table = rows(GRADES, sub)
    whole = next(r.id for r in table if r.is_count)
    with pytest.raises(RecountError) as e:
        fill(GRADES, OUT, sub, {r.id: bad if r.id == whole else None for r in table if r.parts is None}, "a1")
    assert why in e.value.problems[whole]


def test_사람이_아니라_기록을_센_원고도_건수까지_묻는다():
    """운행 기록 4,320건을 나눈 표. 비율만 묻고 건수를 묻지 않으면 표 안에서 어긋난다."""
    doc = paper(["구분", "건수(건)", "비율(%)"], [["학습용", "3,456", "80.0"], ["시험용", "864", "20.0"], ["합계", "4,320", "100.0"]], "표 2. 데이터 구성", "비어 있는 기록을 빼고 4,320건을 분석하였다.")
    got = by_old(doc, student(("분석 건수", "4,320건")))
    assert got["4,320"].is_count and got["3,456"].unit == "건" and got["80.0"].parts == (got["3,456"].id, got["4,320"].id)
    assert {"3,456", "864"} <= set(by_old(doc, student()))  # 나누는 방법만 바뀌어도 건수는 바뀔 수 있다
    with pytest.raises(RecountError) as e:
        fill(doc, OUT, student(("분석 건수", "4,320건")), {r.id: "100.5" for r in rows(doc, student(("분석 건수", "4,320건"))) if r.parts is None}, "a1")
    assert "건수는 정수" in " ".join(e.value.problems.values())


def test_모델_성능표의_모든_칸을_묻는다():
    doc = paper(["모델", "정확도", "F1 점수"], [["로지스틱 회귀", "0.812", "0.727"], ["랜덤 포레스트", "0.875", "0.826"]], "표 3. 모델별 성능", "F1 점수는 0.826으로 가장 높았다.")
    table = rows(doc, student())
    assert {r.old for r in table} == {"0.812", "0.727", "0.875", "0.826"}
    done, _, _ = fill(doc, OUT, student(), {r.id: {"0.826": "0.735"}.get(r.old) for r in table}, "a1")
    assert {(e.old, e.new) for e in done.edits} == {("0.826", "0.735"), ("0.826으로", "0.735로")}  # 조사도 맞춘다


# --- 같은 숫자라도 이름이 다르면 다른 값이다 ---

ALL = student(("분석 인원", "200명"))


def study(*texts, table=None, caption="표 1. 분석 결과"):
    items = [("heading", "결과"), *(("para", x) for x in texts)]
    return make([*items, ("caption", caption), ("table", table)] if table else items)


def seen(doc, old, sub=ALL):
    """옛값이 old인 줄마다, 묶인 자리의 (문단, 바로 앞 글자들)."""
    out = []
    for r in rows(doc, sub):
        if r.old == old:
            at = [(s.rsplit(":", 1)[0], int(s.rsplit(":", 1)[1].split("-")[0])) for s in r.spots]
            out.append([(i, doc.get(i).text[max(0, k - 3) : k].strip()) for i, k in at])
    return out


def put(doc, new, sub=ALL):
    """(옛값, 몇째 줄) 또는 옛값마다 새 값. 나머지는 그대로."""
    count, values = {}, {}
    for r in rows(doc, sub):
        k = count[r.old] = count.get(r.old, 0) + 1
        if r.parts is None:
            values[r.id] = new.get((r.old, k), new.get(r.old))
    return fill(doc, OUT, sub, values, "a1")[0]


def test_회귀계수와_상관계수는_값이_같아도_따로_묻고_따로_넣는다():
    doc = study("time management reduced burnout (β = -.43, p < .001).", "시간 관리와 소진은 부적 상관이었다(r=-.43).", table=[["변수", "1", "2"], ["1. 시간 관리", "1", ""], ["2. 소진", "-.43***", "1"]], caption="표 1. 변수의 상관")
    assert seen(doc, "-.43") == [[("t1r3c2p0", ""), ("p2", "다(r")], [("p1", "(β")]]
    now = after(doc, put(doc, {("-.43", 1): "-.42", ("-.43", 2): "-.33"}).edits)
    assert "(β = -.33, p < .001)" in now.get("p1").text and "(r=-.42)" in now.get("p2").text and now.get("t1r3c2p0").text == "-.42***"


@pytest.mark.parametrize(
    "text, table, old, lines",
    [
        ("평균은 3.50이고 표준편차는 3.50이다.", [["구분", "M(SD)"], ["만족도", "3.50(0.62)"]], "3.50", 2),
        ("차이가 유의하였다(F=2.31).", [["구분", "t"], ["성별", "2.31"]], "2.31", 2),
        ("사후 평균은 3.50이었다.", [["구분", "평균"], ["사전", "3.50"], ["사후", "3.90"]], "3.50", 2),
        ("평균은 3.50이었다.", [["구분", "평균"], ["만족도", "3.50"]], "3.50", 1),
        ("만족도는 3.50점이었다.", [["구분", "평균"], ["만족도", "3.50"]], "3.50", 1),  # 이름이 없고 후보가 하나뿐이다
        ("사후 평균은 3.50이었다.", [["구분", "사전", "사후"], ["평균", "3.10", "3.50"]], "3.50", 1),
        ("영향이 있었다(β=.31).", [["변수", "B", "β"], ["시간", ".31", ".31"]], ".31", 2),  # 칸 둘 가운데 β의 칸에 묶는다
    ],
)
def test_이름이_다르면_나누고_같거나_없으면_묶는다(text, table, old, lines):
    assert len(seen(study(text, table=table), old)) == lines


def test_이름이_없는_값의_후보가_둘이면_따로_묻는다():
    assert len(seen(study("시간 관리의 효과가 있었다(β=-.43).", "시간 관리와 상관이 있었다(r=-.43).", "앞의 값은 표준화 전에도 -.43이었다."), "-.43")) >= 2
    doc = study("만족도는 3.50점이었다.", table=[["구분", "평균", "표준편차"], ["가", "3.50", "3.50"]])
    assert len(seen(doc, "3.50")) == 3


def test_유의확률은_나란히_적힌_값이_같을_때만_묶는다():
    doc = study("성별 차이(t=2.31, p<.05)와 학년 차이(F=4.10, p<.05)가 있었다.", table=[["구분", "t", "p"], ["성별", "2.31", "<.05"]])
    assert seen(doc, "<.05") == [[("t1r2c3p0", ""), ("p1", ", p")], [("p1", ", p")]]


def test_자유도는_분석_인원과_값이_같아도_인원이_아니다():
    doc = study("200명을 분석하였다. 차이가 유의하였다(t(200)=2.31, p=.022).")
    got = [r for r in rows(doc, ALL) if r.old == "200"]
    assert [(r.is_count, len(r.spots)) for r in got] == [(True, 1), (False, 1)]


# --- 더한 값과, 따로 물은 값 ---

GENDER = [["구분", "항목", "빈도(명)"], ["성별", "남성", "90"], ["", "여성", "110"], ["과정", "석사", "120"], ["", "박사", "80"]]


def test_더해서_전체와_맞던_줄이_어긋나면_그_줄에_이유를_단다():
    doc = study("200명을 분석하였다.", table=GENDER, caption="표 1. 응답자의 특성 (N=200)")
    good = {"200": "190", "90": "85", "110": "105", "120": "115", "80": "75"}
    assert len(put(doc, good).edits) == 6
    with pytest.raises(RecountError) as e:
        put(doc, {**good, "90": "86"})
    ids = {r.old: r.id for r in rows(doc, ALL)}
    assert set(e.value.problems) == {ids["90"], ids["110"]} and "86 + 105 = 191명" in e.value.problems[ids["90"]]


def test_처음부터_전체와_맞지_않던_줄은_막지_않는다():
    """여러 개를 고를 수 있는 문항은 더해도 전체가 되지 않는다."""
    doc = study("200명을 분석하였다.", table=[["이용 시설", "인원(명)"], ["도서관", "150"], ["식당", "120"], ["체육관", "30"]], caption="표 1. 이용 시설 (N=200)")
    assert put(doc, {"200": "190", "150": "141"}).edits


def test_두_집단의_인원도_더해_본다():
    doc = study("200명을 분석하였다.", table=[["측정", "실험집단 (n=90)", "", "통제집단 (n=110)", ""], ["", "평균", "표준편차", "평균", "표준편차"], ["점수", "3.50", "0.60", "3.10", "0.70"]])
    assert {"90", "110", "3.50", "0.60", "3.10", "0.70"} <= {r.old for r in rows(doc, ALL)}
    assert put(doc, {"200": "190", "90": "85", "110": "105"}).edits
    with pytest.raises(RecountError):
        put(doc, {"200": "190", "90": "85"})


def test_표만_바꾸고_글을_그대로_두면_알린다():
    doc = study("200명을 분석하였다. 여성은 110명이었다.", table=GENDER, caption="표 1. 응답자의 특성 (N=200)")
    good = {"200": "190", "90": "85", ("110", 1): "105", "120": "115", "80": "75"}

    def told(new):
        return [t for t in put(doc, new).todos if "같은 값이던" in t.text]

    [todo] = told(good)
    assert todo.auto and "110명인데" in todo.text and "105명입니다" in todo.text and not told({**good, ("110", 2): "105"})


def test_넣은_값은_원래의_띄어쓰기를_지킨다():
    doc = study("The effect was significant (β = -.43, p < .001). 효과가 있었다(t=2.31, p=.022).", table=[["변수", "p"], ["가", "<.001"]])
    now = after(doc, put(doc, {"-.43": "-.42", "2.31": "2.40", "< .001": ".032", "<.001": ".041"}).edits)
    assert now.get("p1").text == "The effect was significant (β = -.42, p = .032). 효과가 있었다(t=2.40, p=.022)." and now.get("t1r2c2p0").text == ".041"


def test_별표가_붙은_값이_바뀌면_별표를_확인하라고_알린다():
    doc = study("상관은 표와 같다.", table=[["변수", "1"], ["1. 가", "1"], ["2. 나", ".31***"], ["3. 다", ".08"]], caption="표 1. 상관")
    assert ["별표" in t.text for t in put(doc, {".31": ".20"}).todos] == [True] and not put(doc, {".08": ".07"}).todos


# --- 값 표가 묻지 않은 인원 ---


@pytest.mark.parametrize(
    "said, told",
    [
        ("본 연구는 학생 120명을 분석하여 결과를 얻었다.", True),
        ("설문에 답한 118명을 분석하였다.", False),  # 값 표가 물은 자리
        ("4학년 22명을 따로 분석하면 같은 결과가 나왔다.", False),  # 표에 있는 집단
        ("김민수(2021)는 대학생 312명을 분석하여 같은 결과를 얻었다.", False),  # 남의 연구
        ("설문지 150부를 나누어 주었다.", False),
    ],
)
def test_표와_다르게_적힌_분석_인원이_남으면_알린다(said, told):
    doc = Document(GRADES.name, [*GRADES.blocks, Block("p9", "para", said, ("결과",))], [], [])
    sub = student(("분석 인원", "118명"))
    done = fill(doc, OUT, sub, {r.id: {"118": "113", "22": "17"}.get(r.old) for r in rows(doc, sub) if r.parts is None}, "a1")[0]
    todos = elsewhere(doc, done, done.edits)
    assert bool(todos) == told and all("120명" in t.text and "113명" in t.text and t.block_ids == ["p9"] for t in todos)
    if told:  # 다른 의견이 그 자리를 고치면 알리지 않는다
        at = said.index("120")
        assert not elsewhere(doc, done, [*done.edits, Edit("p9", at, at + 3, "120", "113", [])])


def test_인원이_그대로인_재분석에서는_남은_인원을_말하지_않는다():
    assert not elsewhere(GRADES, student(), [])
