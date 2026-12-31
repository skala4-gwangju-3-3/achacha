"""표 계산과 내보내기의 경계. 코드 검토에서 재현한 사례를 모았다."""

import docx
import pytest
from samples import make
from test_pipeline import text_of

from doejipi.derived import copies_left, relations
from doejipi.agent import solve
from doejipi.docx_read import read_docx
from doejipi.pipeline import finalize, plain
from doejipi.scope import structural_request
from doejipi.schema import ALREADY, FIX, Change, Edit, Opinion, Quote, Result, Source, SpotAnswer, Submission
from doejipi.links import rests_on
from doejipi.tools import Tools
from doejipi.verify import Context, check
from test_agent import Fake, call


@pytest.mark.parametrize("label", ["불만족", "비만족", "미만족", "무만족", "非만족", "만족"])
def test_비율은_다른_범주의_같은_수와_섞지_않는다(tmp_path, label):
    path = tmp_path / "원고.docx"
    word = docx.Document()
    word.add_paragraph(f"{label} 응답자는 25%였다.")
    table = word.add_table(rows=0, cols=2)
    for line in [["구분", "응답"], ["전체 인원", "100"], ["만족 인원", "20"], ["만족 비율(%)", "25"]]:
        a, b = table.add_row().cells
        a.text, b.text = line
    word.save(path)
    d = read_docx(path)
    o = Opinion("o1", "표의 만족 비율을 인원에 맞게 고치세요.")
    ctx = Context(d, o, read={b.id for b in d.blocks})
    source = [Source("block", "t1r3c2p0", "20")]
    edits = [Edit("t1r4c2p0", -1, -1, "25", "20", source)]
    sub = Submission(FIX, "비율을 고쳤습니다.", [Change("비율", "25%", "20%")], edits)
    p = d.get("p0")
    start = p.text.index("25")
    sub.spots = [SpotAnswer(f"p0:{start}-{start+2}", "keep", "이 비율의 뜻을 따로 확인합니다.")]
    r = check(ctx, sub)
    assert not r.issues
    assert bool(copies_left(d, r.submission.edits)) == (label == "만족")
    out = finalize(path, tmp_path / "out", d, [o], [Result(o.id, r.submission, FIX, context=ctx)], {o.id})
    assert ("같은 값을 쓴 곳인지 확인" in text_of(out.report)) == (label == "만족")
    if label != "만족":
        sub.spots = []
        assert not check(ctx, sub).issues
        sub.edits = [*edits, Edit("p0", -1, -1, "25%", "20%", source)]
        sub.spots = []
        assert [i.code for i in check(ctx, sub).issues] == ["opposite_ratio"]


@pytest.mark.parametrize(("expr", "value", "codes"), [("30+5", "35", []), ("10+20+30+5", "65", ["derived_mismatch"])])
def test_소계가_있어도_세부_행은_한_번만_더한다(expr, value, codes):
    doc = make([("caption", "표 1. 비용"), ("table", [["구분", "금액(원)"], ["가", "10"], ["나", "20"], ["소계", "30"], ["다", "5"], ["합계", "36"]])])
    ctx = Context(doc, Opinion("o1", "표 1의 합계가 틀렸습니다. 바로잡으세요."), read={b.id for b in doc.blocks})
    assert Tools(ctx).calc(dict(expression=expr, inputs=[dict(kind="block", ref=f"t1r{r}c2p0", value=n) for r, n in [(2,"10"),(3,"20"),(4,"30"),(5,"5")] if n in expr])).endswith(f"= {value}")
    sub = Submission(FIX,"합계를 고쳤습니다.",[Change("합계","36",value)],[Edit("t1r6c2p0",-1,-1,"36",value,[Source("calc","calc1",value)])])
    assert [i.code for i in check(ctx, sub).issues] == codes


@pytest.mark.parametrize("header", [["품목", "단가", "수량", "합계"], ["집단", "인원", "비율", "평균", "합계"]])
def test_합계가_서로_다른_지표의_덧셈이라고_추정하지_않는다(header):
    d = make([("table", [header, ["가", *map(str, range(2, len(header)+1))]])])
    assert not relations(d)


def test_학생용_검사_글에는_도구_명령을_내보내지_않는다():
    doc = make([("para", "원고의 글")])
    text = 'p0의 값이 맞지 않습니다. calc로 다시 구하세요.\nread {"unread": true}로 읽으세요.\nfind로 찾아 edits·spots에 넣으세요.'
    shown = plain(doc, text)
    assert "값이 맞지 않습니다" in shown
    assert not any(w in shown for w in ("p0", "read", "find", "calc", "edits", "spots"))


@pytest.mark.parametrize("op, block, old, new", [
    ("‘유저’, ‘이용자’를 ‘사용자’로 통일하세요.", "p0", "유저들이", "사용자들이"),
    ("‘유저’, ‘이용자’를 ‘사용자’로 통일하고 단위 sec는 초로 고치세요.", "p1", "sec", "초"),
])
def test_용어의_복수형과_별도_단위_요청을_허용한다(op, block, old, new):
    d = make([("para", "유저들이 앱을 켰다."), ("para", "응답 시간은 3 sec였다.")])
    ctx = Context(d, Opinion("o1", op), read={"p0", "p1"})
    c = Change("용어", "유저", "사용자") if block == "p0" else Change("단위", old, new)
    assert not check(ctx, Submission(FIX, "요청대로 고쳤습니다.", [c], [Edit(block, -1, -1, old, new)])).issues


@pytest.mark.parametrize("op", ["「세 명」을 아라비아 숫자로 고쳐 주세요.", "한글로 쓴 인원은 숫자로 표시해 주세요.", "한글로 쓴 인원은 숫자로 나타내 주세요."])
def test_숫자로_고쳐_표시해_나타내는_요청을_인식한다(op):
    doc = make([("para", "실험에는 세 명이 참여하였다.")])
    ctx = Context(doc, Opinion("o1", op), read={"p0"})
    assert not check(ctx, Submission(FIX, "표기를 고쳤습니다.", [Change("인원", "세 명", "3명")], [Edit("p0", -1, -1, "세 명", "3명", [Source("block", "p0", "세")])])).issues


@pytest.mark.parametrize("text", ["행을 추가해서는 안 됩니다. 표 2의 단위만 고치세요.", "그림을 삽입해 설명한 문단의 오타를 고치세요.", "칸을 추가하여 생긴 오타를 바로잡으세요."])
def test_구조를_늘리지_말거나_설명하는_절은_구조_요청이_아니다(text):
    assert not structural_request(text)


@pytest.mark.parametrize("later", [dict(decision="ask", reason="앞의 수정은 틀렸습니다.", question="?"),
                                     dict(decision="fix", reason="다른 자리입니다.", ways=["고칩니다."], changes=[dict(what="용어", old="없는 글", new="새 글")], edits=[dict(block_id="p3", old="없는 글", new="새 글")])])
def test_철회하거나_다른_수정을_내면_읽기만_남은_옛_수정을_버린다(later):
    d = make([("heading", "결과"), ("para", "이용 만족도를 살펴보았다."), ("heading", "논의"), ("para", "자세한 분석은 다음과 같다.")])
    first = dict(decision="fix", ways=["고칩니다."], reason="말을 바꿨습니다.", changes=[dict(what="용어", old="살펴보았다", new="분석하였다")], edits=[dict(block_id="p1", old="살펴보았다", new="분석하였다")])
    r = solve(Fake(call("submit", **first), *[call("submit", **later)] * 3), d, Opinion("o1", "표현을 바로잡으세요."))
    assert r.status == "unsolved" and not r.submission.edits


@pytest.mark.parametrize(("shown", "codes"), [("80", []), ("75", ["derived_mismatch"])])
def test_문단의_분자_분모로_이미_반영된_비율을_확인한다(shown, codes):
    text = f"응답률은 {shown}%(120/150)였다."
    doc = make([("para", text)])
    ctx = Context(doc, Opinion("o1", "응답률을 다시 계산해 맞는지 확인하세요."), read={"p0"})
    assert [i.code for i in check(ctx, Submission(ALREADY, "분자와 분모를 확인했습니다.", quotes=[Quote("p0", text)])).issues] == codes


def test_이미_반영됨은_인용한_글과_무관한_시험_계산에_기대지_않는다():
    doc = make([("para", "방법은 5점 척도로 측정하였다."), ("para", "분석 인원은 120명이다.")])
    ctx = Context(doc, Opinion("o1", "사용한 척도를 적으세요."))
    assert Tools(ctx).calc(dict(expression="120+120", inputs=[dict(kind="block", ref="p1", value="120명")])).endswith("= 240")
    sub = Submission(ALREADY, "이미 적혀 있습니다.", quotes=[Quote("p0", doc.get("p0").text)])
    assert rests_on(doc, Result("o1", sub, ALREADY, context=ctx), [Edit("p1", -1, -1, "120", "118")]) == []


def test_할_일이_가리킨_다른_뜻의_같은_수는_정정값의_대상이_아니다():
    doc = make([("para", "완충재의 질량은 18 g이다.")])
    ctx = Context(doc, Opinion("o1", "셋째 회차 가속도를 18 g → 21 g으로 정정하세요."))
    from doejipi.schema import Todo
    sub = Submission("student", "측정 기록을 확인해 주세요.", todos=[Todo("기록을 확인합니다.", ["p0"])])
    assert not check(ctx, sub).issues


def test_긴_소수의_평균을_확인해도_자리수_때문에_실패하지_않는다():
    from doejipi.context import Calculation
    from doejipi.recalc_evidence import recalc_probes
    from decimal import Decimal

    old = "1." + "1" * 40
    doc = make([("table", [["회차", "값"], ["첫째", "2"], ["둘째", "4"], ["평균", old]])])
    calc = Calculation("calc1", "(2+4)/2", Decimal(3), [Source("block", "t1r2c2p0", "2"), Source("block", "t1r3c2p0", "4")])
    ctx = Context(doc, Opinion("o1", "표의 평균을 다시 계산하세요."), calcs={calc.id: calc})
    sub = Submission("student", "평균을 확인합니다.", spots=[SpotAnswer(f"t1r4c2p0:0-{len(old)}", "recalc", "평균이 다릅니다.")])
    assert any(e.new == "3" for e in recalc_probes(ctx, sub, ()))
