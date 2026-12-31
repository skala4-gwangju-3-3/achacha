from decimal import Decimal

import pytest
from samples import make, survey

from doejipi.find import block_numbers, find_spots, numbers, person_counts, statistic_places, table_totals
from doejipi.schema import Change


def values(text, role="value"):
    return [(n.value, n.unit) for n in numbers(text) if n.role == role]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("120명", [(120, "명")]),
        ("120 명", [(120, "명")]),
        ("120여 명", [(120, "명")]),
        ("1,200명", [(1200, "명")]),
        ("백이십 명", [(120, "명")]),
        ("이백삼십오 명", [(235, "명")]),
        ("만 이천 명", [(12000, "명")]),
        ("1만 2천 명", [(12000, "명")]),
        ("3백 명", [(300, "명")]),
        ("두 명", [(2, "명")]),
        ("열두 명", [(12, "명")]),
        ("스물다섯 명", [(25, "명")]),
        ("스무 명", [(20, "명")]),
        ("세 가지", [(3, "가지")]),
        ("(N=118)", [(118, "명")]),
        ("n = 59", [(59, "명")]),
        ("80.0%", [(Decimal("80.0"), "%")]),
        ("p<.05", [(Decimal(".05"), "통계")]),
        ("삼 점 구일", [(Decimal("3.91"), None)]),
        ("일일팔 명", [(118, "명")]),
        ("칠 할이", [(70, "%")]),
        ("절반 이상", [(50, "%")]),
        ("5분의 1이", [(20, "%")]),
        ("eighteen명", [(18, "명")]),
        ("420mA", [(420, "mA")]),
        ("28 °C", [(28, "°C")]),
        ("설문 시간 120분", [(120, "분")]),
        ("120부를 회수", [(120, "부")]),
    ],
)
def test_숫자를_읽는다(text, expected):
    assert values(text) == expected


@pytest.mark.parametrize(
    "text",
    ["이 부분은", "세 부분으로", "사회적 기업", "이 분석은", "만일 회의가", "두 개발자", "오인하기 쉽다", "수백 명", "구체적인 사람", "이 명칭은", "일부 사람"],
)
def test_보통_낱말을_숫자로_보지_않는다(text):
    assert [n for n in numbers(text) if n.unit in ("명", "부", "분", "회", "인")] == []


def test_번호와_연도는_값이_아니다():
    assert [n.role for n in numbers("표 3")] == ["ref"]
    assert [n.role for n in numbers("3.2절에서")] == ["ref"]
    assert [n.role for n in numbers("in Chapter 3 and Section 3.2")] == ["ref", "ref"]
    assert [n.role for n in numbers("김가온(2023)")] == ["cite"]
    assert [n.role for n in numbers("2.1 연구 방법", heading=True)] == ["list"]
    assert [n.role for n in numbers("2026.03.02.")] == ["date"]


def test_표_칸은_머리행에서_단위를_얻는다():
    doc = make([("table", [["구분", "빈도(%)", "평균"], ["남", "60(50.0)", "3.5"]])])
    assert [(n.value, n.unit) for n in block_numbers(doc, doc.get("t1r2c2p0"))] == [(60, "명"), (50, "%")]
    assert block_numbers(doc, doc.get("t1r2c3p0"))[0].unit == "통계"


def test_분석_인원의_자리를_모두_찾는다():
    spots, excluded = find_spots(survey(), [Change("분석 인원", "120명", "118명", is_count=True)])
    assert {s.block_id for s in spots if s.why == "value"} == {"p1", "p3", "p10", "fn1p0"}
    assert [s.text for s in spots if s.block_id == "p10"] == ["백이십"]
    assert any(s.why == "ratio" and s.text == "80.0" for s in spots)
    assert [(x.block_id, x.why) for x in excluded] == [("p4", "단위가 다름(분)")]


def test_용어는_띄어쓰기가_달라도_찾는다():
    spots, _ = find_spots(survey(), [Change("용어", "이용 만족도", "서비스 만족도")])
    assert [s.block_id for s in spots] == ["p1", "p7", "p8", "p10"]


def test_이미_바뀐_표현은_빼고_알린다():
    doc = make([("para", "이용 의도와 지속 이용 의도를 보았다.")])
    spots, excluded = find_spots(doc, [Change("용어", "이용 의도", "지속 이용 의도")])
    assert len(spots) == 1 and spots[0].start == 0
    assert excluded[0].why == "이미 바뀐 표현"


def test_바뀌지_않는_숫자는_찾지_않는다():
    doc = make([("para", "5점 척도 20문항"), ("para", "5점 척도")])
    spots, _ = find_spots(doc, [Change("문항 수", "5점 척도 20문항", "5점 척도 18문항")])
    assert [s.text for s in spots] == ["20"]


def test_표가_분석한_인원과_통계값_자리():
    doc = survey()
    assert table_totals(doc, "t1") == {Decimal(118)}
    assert table_totals(doc, "t2") == {Decimal(118)}  # 59 + 59
    assert Decimal(118) in person_counts(doc) and Decimal(113) not in person_counts(doc)
    assert [w[0] for w in statistic_places(doc)] == ["t1r1c1p0", "p7", "t2r1c1p0"]


def test_기준으로_말한_평균은_다시_계산할_값이_아니다():
    doc = make([("para", "평균이 4.0점 이상이면 만족한 것으로 보았다."), ("para", "평균이 3.5점 이상이면 만족이다. 전체 평균은 3.84였다."), ("para", "평균은 14.2분에서 9.6분으로 줄었다.")])
    assert [w[0] for w in statistic_places(doc)] == ["p1", "p2"]


# --- 코드 검토에서 나온 문제 ---


@pytest.mark.parametrize(
    "text",
    ["한편", "5점 만점", "백분율", "세부 항목", "한 부서", "한부모 가정", "두 점수를", "두 인물", "학생이 한 일", "흑인과 백인", "두 세대", "천장", "한 초등학교", "열세에 놓였다", "두 명제", "두 주체", "십분 활용", "이 점이 중요하다", "two-way ANOVA", "일 할 사람", "지금 반은", "스물스물"],
)
def test_흔한_낱말을_센_것으로_보지_않는다(text):
    assert [n.text for n in numbers(text) if n.text != "5"] == []


@pytest.mark.parametrize(
    "text,expected",
    [("두 차례", [(2, "차례")]), ("세 단계로", [(3, "단계")]), ("세 집단", [(3, "집단")]), ("세 편의 논문", [(3, "편")]), ("십 분", [(10, "분")]), ("5개정도", [(5, "개")]), ("120부정도", [(120, "부")]), ("3분기", [(3, None)]), ("학생 대표 12명", [(12, "명")]), ("지표 5개", [(5, "개")]), ("(N=2012)", [(2012, "명")]), ("3장의 사진", [(3, "장")]), ("이미지 1,000장", [(1000, "장")])],
)
def test_센_것은_단위까지_읽는다(text, expected):
    assert values(text) == expected


def test_부호와_방향을_읽는다():
    assert [n.value for n in numbers("B=-0.21, 차이는 −0.35, 3-5점")] == [Decimal("-0.21"), Decimal("-0.35"), 3, 5]
    assert [n.op for n in numbers("p<.05, p > .05, 3점 이상, 5명")] == ["<", ">", "≥", ""]


def test_띄어쓰기만_바꿀_때도_남은_자리를_찾는다():
    doc = make([("para", "이용의도를 보았다."), ("para", "이용 의도가 높다.")])
    spots, excluded = find_spots(doc, [Change("표기", "이용의도", "이용 의도")])
    assert [s.block_id for s in spots] == ["p0"] and [x.block_id for x in excluded] == ["p1"]


def test_표_번호는_뒤에_이어지는_번호까지_본다():
    doc = make([("para", "표 1과 같다."), ("para", "표 1-1과 같다."), ("para", "표 12와 같다."), ("para", "3.2절을 본다.")])
    assert [s.block_id for s in find_spots(doc, [Change("표", "표 1", "표 2")])[0]] == ["p0"]
    assert find_spots(doc, [Change("절", "2절", "3절")])[0] == []


def test_다시_계산할_값에_비율과_계수도_넣는다():
    doc = make([("para", "응답자의 62.7%가 재방문 의사가 있다."), ("para", "상관계수는 .45였다."), ("para", "정확도는 0.91이었다."), ("para", "95% 신뢰구간을 구하였다."), ("para", "회수율은 80.0%이다."), ("heading", "2. 평균 3.84점")])
    assert [w[0] for w in statistic_places(doc)] == ["p0", "p1", "p2", "p5"]
