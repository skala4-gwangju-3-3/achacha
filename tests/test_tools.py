import pytest
from samples import make, survey

from doejipi.schema import Answer, Block, Document, Opinion
from doejipi.tools import Tools
from doejipi.verify import Context


def calc(expression, *inputs, doc=None, feedback="값을 확인하세요.", answers=()):
    tools = Tools(Context(doc or survey(), Opinion("o1", feedback), answers=list(answers)))
    return tools.run("calc", {"expression": expression, "inputs": [{"kind": k, "ref": r, "value": v} for k, r, v in inputs]})


@pytest.mark.parametrize("tool,args", [("calc", {"expression": "1+1", "inputs": 3}), ("calc", {"expression": "1", "inputs": [3]}), ("calc", {"expression": None}), ("calc", {"expression": "1e999999*2"}), ("calc", {"expression": "1/0"}), ("find", {"changes": 3}), ("find", {"changes": [3]}), ("read", {"ids": 3}), ("read", {"from": []}), ("read", {"section": 3}), ("없는 도구", {})])
def test_모양이_틀린_값을_받아도_멈추지_않는다(tool, args):
    said = Tools(Context(survey(), Opinion("o1", "확인하세요."))).run(tool, args)
    assert isinstance(said, str) and not said.startswith("calc")


M, SD, N, P = ("block", "p7", "3.84"), ("block", "p7", "0.62"), ("block", "p3", "118"), ("block", "p3", "120")


@pytest.mark.parametrize(
    "expression,inputs",
    [
        ("(1+1+1+1+1+1+1+1+1+1)*118", [N]),
        ("100-1", []),
        ("100", []),
        ("(100+100-1)/100", []),
        ("3.84+1/100", [M]),
        ("3.84+1", [M]),
        ("3.84*100", [M]),
        ("118-2", [N]),
        ("118*2", [N]),
        ("118*60", [N]),
        ("118-3.84", [N, M]),
        ("118-7", [N]),
        ("60+24", []),
    ],
)
def test_출처_없는_숫자를_쌓아_만든_식은_받지_않는다(expression, inputs):
    assert "출처를 확인하지 못했습니다" in calc(expression, *inputs)


@pytest.mark.parametrize(
    "expression,inputs,want",
    [
        ("120/150*100", [P, ("block", "p3", "150")], "80"),
        ("100*120/150", [P, ("block", "p3", "150")], "80"),
        ("100-80.0", [("block", "p3", "80.0")], "20"),
        ("(150/120-1)*100", [P, ("block", "p3", "150")], "25"),
        ("118*50.0/100", [N, ("block", "t1r2c3p0", "50.0")], "59"),
        ("120/60", [("block", "p4", "120")], "2"),
        ("3.84-0.62", [M, SD], "3.22"),
    ],
)
def test_뜻이_있는_식은_받는다(expression, inputs, want):
    assert calc(expression, *inputs).endswith(f"= {want}")


def test_길이와_온도의_단위를_바꾼다():
    doc = make([("para", "길이는 52cm이고 차이는 -0.21이다.")])
    assert calc("52*10", ("block", "p0", "52"), doc=doc).endswith("= 520")
    assert calc("0.21+0.21", ("block", "p0", "-0.21"), doc=doc).endswith("= 0.42")


def test_돌려보낸_이유의_숫자로는_계산하지_못한다():
    for by, ok in (("returned", False), ("student", True)):
        said = calc("118-7", N, ("answer", "a1", "7"), answers=[Answer(by, "7명 아닌가요?")])
        assert said.startswith("calc1") is ok


def test_자유도는_구하지만_사람_수로는_쓰지_못한다():
    tools = Tools(Context(survey(), Opinion("o1", "자유도를 확인하세요.")))
    men, women = ({"kind": "block", "ref": f"t2r{r}c2p0", "value": "59"} for r in (2, 3))
    assert tools.run("calc", {"expression": "59+59-2", "inputs": [men, women]}).endswith("= 116")
    assert tools.run("calc", {"expression": "118-1", "inputs": [{"kind": "block", "ref": "p3", "value": "118"}]}).endswith("= 117")
    from doejipi.find import numbers
    from doejipi.schema import Source
    from doejipi.verify import source_problem

    assert source_problem(tools.ctx, numbers("t(116)=2.31")[0], [Source("calc", "calc1", "116")]) is None
    assert source_problem(tools.ctx, numbers("117명")[0], [Source("calc", "calc2", "117")])


def test_표의_칸을_센다():
    doc = make([("para", "하위 주제는 2개이다. 평균은 5.5이다."), ("table", [["주제", "하위 주제"], *([str(i), f"내용 {i}번"] for i in range(3)), ["빈", ""]])])
    tools = Tools(Context(doc, Opinion("o1", "세어 보세요.")))
    ids = [f"t1r{r}c2p0" for r in (2, 3, 4)]
    assert tools.run("count", {"of": "하위 주제", "ids": ids}).startswith("count1: 3")
    assert tools.ctx.calcs["count1"].result == 3
    for bad in ([], 3, [3], ["t1"], ["없음"], [*ids, ids[0]], ["t1r5c2p0"], ["t1r1c2p0"], ["t1r2c1p0", "t1r2c2p0"], ["p0", ids[0]]):
        assert not tools.run("count", {"of": "하위 주제", "ids": bad}).startswith("count")
    assert not tools.run("count", {"ids": ids}).startswith("count") and list(tools.ctx.calcs) == ["count1"]
    assert tools.run("calc", {"expression": "3", "inputs": [{"kind": "calc", "ref": "count1", "value": "3"}]}).startswith("calc1")


def test_자동_번호는_글과_따로_보여_주고_번호가_있든_없든_읽는다():
    one, two = ("제1장 방법",), ("제1장 방법", "1.1 연구 방법")
    blocks = [
        Block("p0", "heading", "방법", one, number="제1장"),
        Block("p1", "heading", "연구 방법", two, number="1.1"),
        Block("p2", "para", "설문하였다.", two, number="가."),
        Block("t1r1c1p0", "cell", "구분", two, table="t1", row=1, col=1),
        Block("t1r2c1p0", "cell", "여백", two, table="t1", row=2, col=1, rows=3),
        Block("p3", "heading", "결론", ("결론",)),
        Block("p4", "para", "끝이다.", ("결론",)),
        Block("fn1p0", "footnote", "각주 글", editable=False, number="1"),
    ]
    tools = Tools(Context(Document("시험", blocks), Opinion("o1", "확인하세요.")))
    assert "[p1] (제목, 자동 번호 1.1) 연구 방법" in tools.run("outline", {})
    whole = tools.run("read", {"section": "1.1 연구 방법"})
    assert whole.split("\n") == ["[p1] (제목, 자동 번호 1.1) 연구 방법", "[p2] (자동 번호 가.) 설문하였다.", "표 t1", "[t1r1c1p0] 구분", "[t1r2c1p0] (아래로 3행 합침) 여백"]
    for name in ("연구 방법", "제1장 방법 > 1.1 연구 방법", "방법 > 연구 방법"):
        assert tools.run("read", {"section": name}) == whole
    assert tools.run("read", {"section": "방법"}).startswith("[p0] (제목, 자동 번호 제1장) 방법\n[p1]")
    assert "없습니다" in tools.run("read", {"section": "1.2 연구 방법"})
    assert tools.run("read", {"ids": ["p3", "fn1p0"]}) == "[p3] (제목) 결론\n[fn1p0] (각주, 번호 1) 각주 글"
