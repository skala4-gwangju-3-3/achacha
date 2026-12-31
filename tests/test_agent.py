import json
from pathlib import Path

import pytest
from samples import survey

from doejipi.agent import MAX_SUBMITS, MAX_TURNS, Tools, first_message, solve, split_feedback
from doejipi.docx_read import read_docx
from doejipi.models import Budget, BudgetExceeded, ModelError, Recorded, Reply, Usage, cost_of
from doejipi.pipeline import collect_opinions
from doejipi.schema import Opinion
from doejipi.verify import Context


class Fake:
    """정해 둔 답을 차례로 내놓는 가짜 모델."""

    name = "fake"

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def complete(self, system, messages):
        self.seen.append([dict(m) for m in messages])
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return Reply(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False))


def call(tool, **args):
    return {"note": "", "calls": [{"tool": tool, "args": args}]}


def spot(block, text):
    s = survey().get(block).text.index(text)
    return f"{block}:{s}-{s + len(text)}"


SRC = [{"kind": "block", "ref": "t1r4c2p0", "value": "118"}]
GOOD = dict(
    decision="fix", ways=["의견대로 고칩니다."],
    reason="표에는 118명입니다.",
    changes=[{"what": "분석 인원", "old": "120명", "new": "118명", "is_count": True}],
    edits=[{"block_id": "p1", "old": "120명", "new": "118명", "sources": SRC}, {"block_id": "p10", "old": "백이십 명", "new": "백십팔 명", "sources": SRC}],
    spots=[{"spot_id": spot("p3", "120"), "answer": "keep", "reason": "회수한 부수"}, {"spot_id": spot("p3", "80.0"), "answer": "keep", "reason": "회수율"}],
)
ALIGN = Opinion("o1", "분석 인원이 표와 본문이 다릅니다. 표에 맞추세요.")


def test_조사하고_고치고_통과한다():
    m = Fake(call("outline"), {"note": "", "calls": [{"tool": "read", "args": {"ids": ["p1", "t1"]}}, {"tool": "find", "args": {"changes": GOOD["changes"]}}]}, call("submit", **GOOD))
    r = solve(m, survey(), ALIGN)
    assert (r.status, r.attempts, len(r.steps)) == ("fix", 1, 3)
    assert [(e.block_id, e.old, e.new) for e in r.submission.edits] == [("p1", "120", "118"), ("p10", "백이십", "백십팔")]
    assert any("각주" in t.text for t in r.submission.todos)
    assert spot("p10", "백이십") in m.seen[2][-1]["content"]


def test_검증에_걸리면_이유를_받고_다시_푼다():
    m = Fake(call("submit", **{**GOOD, "edits": GOOD["edits"][:1]}), call("submit", **GOOD))
    r = solve(m, survey(), ALIGN)
    assert (r.status, r.attempts) == ("fix", 2)
    assert len(r.first_submission.edits) == 1 and len(r.submission.edits) == 2
    assert "아직 답하지 않은 자리" in m.seen[1][-1]["content"]


def test_계속_틀리면_풀지_못함으로_넘긴다():
    r = solve(Fake(call("submit", decision="fix", reason="x")), survey(), ALIGN)
    assert (r.status, r.attempts) == ("unsolved", MAX_SUBMITS) and r.issues


def test_제출하지_않고_헤매면_멈춘다():
    r = solve(Fake(call("outline")), survey(), ALIGN)
    assert (r.status, len(r.steps)) == ("unsolved", MAX_TURNS)


@pytest.mark.parametrize("bad", ["죄송합니다", '{"note": "x"}', '{"calls": "submit"}', "[1, 2]", '{"calls": [{"tool": "rm", "args": {}}]}'])
def test_형식이_틀린_답에도_죽지_않는다(bad):
    assert solve(Fake(bad, call("submit", **GOOD)), survey(), ALIGN).status == "fix"


def test_제출은_혼자_불러야_한다():
    both = {"note": "", "calls": [{"tool": "outline", "args": {}}, {"tool": "submit", "args": GOOD}]}
    r = solve(Fake(both, call("submit", **GOOD)), survey(), ALIGN)
    assert (r.status, r.attempts, len(r.steps)) == ("fix", 1, 2)


def test_계산은_출처가_있는_숫자만_쓴다():
    t = Tools(Context(survey(), ALIGN))
    ok = t.run("calc", {"expression": "59/118*100", "inputs": [{"kind": "block", "ref": "t1r2c2p0", "value": "59"}, *SRC]})
    assert ok == "calc1: 59/118*100 = 50"
    assert "출처를 확인하지 못했습니다" in t.run("calc", {"expression": "118-7", "inputs": SRC})
    for bad in ("__import__('os')", "2**99999999", "1/0", "", "'a'*9"):
        assert "계산할 수 없는" in t.run("calc", {"expression": bad})


def test_읽은_자리만_읽었다고_센다():
    ctx = Context(survey(), ALIGN)
    t = Tools(ctx)
    t.run("find", {"changes": [{"what": "x", "old": "120명"}]})
    assert ctx.read == set()
    t.run("read", {"section": "초록"})
    assert ctx.read == {"p0", "p1"}
    assert "없습니다" in t.run("read", {"ids": ["p99"]})
    t.run("read", {"from": "p0"})
    assert len(ctx.read) == len(survey().blocks)


FEEDBACK = "전체적으로 잘 썼습니다.\n1. 분석 인원을 표에 맞추세요.\n2. 용어를 통일하고 참고문헌을 보강하세요."


def test_의견을_나눈다():
    ops = [("전체적으로 잘 썼습니다.", False), ("분석 인원을 표에 맞추세요.", True), ("용어를 통일하고", True), ("참고문헌을 보강하세요.", True)]
    got, _ = split_feedback(Fake({"opinions": [{"quote": q, "request": r} for q, r in ops]}), FEEDBACK)
    assert [(o.id, o.text, o.is_request) for o in got] == [(i, q, r) for i, (q, r) in zip(("n1", "o1", "o2-1", "o2-2"), ops)]


def test_빠뜨린_의견은_끝까지_남는다():
    m = Fake({"opinions": [{"quote": "분석 인원을 표에 맞추세요.", "request": True}]})
    got, steps = split_feedback(m, FEEDBACK)
    assert len(steps) == 3 and "빠진 글" in m.seen[1][-1]["content"]
    assert any("참고문헌을 보강하세요" in o.text and o.is_request for o in got)


def split(text, *quotes):
    got, _ = split_feedback(Fake({"opinions": [{"quote": q, "request": True} for q in quotes]}), text)
    return [(o.id, o.text) for o in got]


def test_교수님이_적은_번호를_그대로_쓴다():
    text = "서론을 다듬으세요.\n2. 표를 고치고 그림도 고치세요.\n5) 쪽수를 넣으세요."
    assert split(text, "서론을 다듬으세요.", "표를 고치고", "그림도 고치세요.", "쪽수를 넣으세요.") == [("o6", "서론을 다듬으세요."), ("o2-1", "표를 고치고"), ("o2-2", "그림도 고치세요."), ("o5", "쪽수를 넣으세요.")]


@pytest.mark.parametrize(
    "text, quotes, want",
    [
        ("2.2절에는 4.0점으로 적혀 있습니다. 어느 기준으로 할지 저와 정하고 고치세요.", ("2.2절에는 4.0점으로 적혀 있습니다. 어느 기준으로 할지 저와 정하고", "고치세요."), 1),
        ("시범 운영을 도운 학생이니 빼고 다시 보세요.", ("시범 운영을 도운 학생이니 빼고", "다시 보세요."), 1),
        ("2.2절에는 4.0점으로 적혀 있습니다. 고치세요.", ("2.2절에는 4.0점으로 적혀 있습니다.", "고치세요."), 1),
        ("용어를 통일하고 참고문헌을 보강하세요.", ("용어를 통일하고", "참고문헌을 보강하세요."), 2),  # 고칠 것이 따로 있다
        ("그림 2는 빼고 표 3 넣으세요.", ("그림 2는 빼고", "표 3 넣으세요."), 2),
        ("서론을 줄이세요\n다시 쓰세요", ("서론을 줄이세요", "다시 쓰세요"), 2),  # 줄이 다르면 따로 적은 것이다
    ],
)
def test_무엇을_고칠지_없는_조각은_앞_의견에_붙인다(text, quotes, want):
    got = split(text, *quotes)
    assert len(got) == want and " ".join(t for _, t in got) == " ".join(text.split("\n"))


def test_인사는_앞_의견에_붙이지_않는다():
    ops = [("표를 고치세요.", True), ("수고했습니다.", False)]
    got, _ = split_feedback(Fake({"opinions": [{"quote": q, "request": r} for q, r in ops]}), "표를 고치세요. 수고했습니다.")
    assert [(o.text, o.is_request) for o in got] == ops


def test_번호가_겹치면_새로_붙이고_이름_줄은_의견으로_세지_않는다():
    text = "심사위원 1\n1. 표를 고치세요.\n심사위원 2:\n1. 쪽수를 넣으세요."
    assert split(text, "표를 고치세요.", "쪽수를 넣으세요.") == [("o1", "표를 고치세요."), ("o2", "쪽수를 넣으세요.")]


LEAD = "아래 사항을 고쳐 주세요."
LISTED = f"글의 흐름이 좋습니다. {LEAD}\n1. 분석 인원을 표에 맞추세요.\n2. 쪽수를 넣으세요."


def pieces(*quotes, no=()):
    return {"opinions": [{"quote": q, "request": q not in no} for q in quotes]}


def told(got):
    return [(o.id, o.text) for o in got if o.is_request]


STUCK = pieces("글의 흐름이 좋습니다.", f"{LEAD}\n1. 분석 인원을 표에 맞추세요.", "2. 쪽수를 넣으세요.", no=["글의 흐름이 좋습니다."])
OWN_NUMBERS = [("o1", "분석 인원을 표에 맞추세요."), ("o2", "쪽수를 넣으세요.")]


@pytest.mark.parametrize(("end", "tail", "gap", "requested", "shown_tail"), [
    (",", "독자를 위해 표의 근거를 보여 줍니다. 다 읽었습니다.", " ", False, " 독자를 위해 표의 근거를 보여 줍니다."),
    (",", "줄을 더 띄울 필요가 있는지요? 다음은 참고입니다.", " ", False, " 줄을 더 띄울 필요가 있는지요?"),
    (".", "독자를 위해 표의 근거를 보여 줍니다.", " ", False, ""),
    (",", "독자를 위해 표의 근거를 보여 줍니다.", "\n", False, ""),
    (",", "결론의 수치를 표 값으로 맞추세요.", " ", True, ""),
], ids=["period", "question", "complete", "linebreak", "another-request"])
def test_잘린_문장은_카드에만_온전히_보인다(end, tail, gap, requested, shown_tail):
    lead = f"표 제목을 다듬고{end}"
    feedback = lead + gap + tail
    got, _ = split_feedback(Fake(pieces(lead, tail, no=[] if requested else [tail])), feedback)
    first, rest = got
    assert (first.is_request, rest.is_request) == (True, requested)
    assert first.text == lead and first.spans == [(0, len(lead))]
    assert f'<의견 번호="1번">\n{lead}\n</의견>' in first_message(survey(), first)
    visible = first.display_text or first.text
    assert visible == lead + shown_tail


def test_안내_문장과_1번을_한_조각으로_주면_따로_나누라고_돌려보낸다():
    m = Fake(STUCK, pieces("글의 흐름이 좋습니다.", LEAD, "1. 분석 인원을 표에 맞추세요.", "2. 쪽수를 넣으세요.", no=["글의 흐름이 좋습니다.", LEAD]))
    got, steps = split_feedback(m, LISTED)
    assert len(steps) == 2 and LEAD in m.seen[1][-1]["content"] and "따로" in m.seen[1][-1]["content"]
    assert told(got) == OWN_NUMBERS


def test_세_번_다_안내_문장을_붙여_주면_코드가_번호_자리에서_나눈다():
    got, steps = split_feedback(Fake(STUCK), LISTED)
    assert len(steps) == 3 and told(got) == OWN_NUMBERS
    assert [o.text for o in got if not o.is_request] == ["글의 흐름이 좋습니다.", LEAD]


@pytest.mark.parametrize("quote", ["3. 다음을 고치세요.\n (1) 표 제목\n (2) 그림 번호", "다음을 고치세요.\n (1) 표 제목\n (2) 그림 번호"])
def test_번호가_붙은_의견_안의_아래_목록은_나누지_않는다(quote):
    m = Fake(pieces(quote, "4. 쪽수를 넣으세요."))
    got, steps = split_feedback(m, "3. 다음을 고치세요.\n (1) 표 제목\n (2) 그림 번호\n4. 쪽수를 넣으세요.")
    assert len(steps) == 1 and told(got) == [("o3", "다음을 고치세요.\n (1) 표 제목\n (2) 그림 번호"), ("o4", "쪽수를 넣으세요.")]


@pytest.mark.parametrize("fixed", [True, False])
def test_번호_앞의_글이_요청이면_의견으로_남는다(fixed):
    lead, first, second = "전체적으로 문장을 다듬으세요.", "1. 표를 고치세요.", "2. 쪽수를 넣으세요."
    stuck = pieces(f"{lead}\n{first}", second)
    got, _ = split_feedback(Fake(stuck, pieces(lead, first, second)) if fixed else Fake(stuck), f"{lead}\n{first}\n{second}")
    assert told(got) == [("o3", lead), ("o1", "표를 고치세요."), ("o2", "쪽수를 넣으세요.")]


def test_요청이_아니라고_한_조각에서_나눈_번호_의견은_버리지_않는다():
    got, _ = split_feedback(Fake(pieces("좋습니다.\n1. 표를 고치세요.", "2. 쪽수를 넣으세요.", no=["좋습니다.\n1. 표를 고치세요."])), "좋습니다.\n1. 표를 고치세요.\n2. 쪽수를 넣으세요.")
    assert told(got) == [("o1", "표를 고치세요."), ("o2", "쪽수를 넣으세요.")]


def test_번호_사이에_적은_글도_다음_번호와_나눈다():
    text = "1. 표를 고치세요.\n형식도 살펴 주세요.\n2. 쪽수를 넣으세요."
    got, steps = split_feedback(Fake(pieces("1. 표를 고치세요.", "형식도 살펴 주세요.\n2. 쪽수를 넣으세요.")), text)
    assert len(steps) == 3 and told(got) == [("o1-1", "표를 고치세요."), ("o1-2", "형식도 살펴 주세요."), ("o2", "쪽수를 넣으세요.")]


def test_이름_줄이_앞에_붙은_의견도_제_번호를_쓴다():
    text = "심사위원 1\n1. 표를 고치세요.\n심사위원 2\n2. 쪽수를 넣으세요."
    got, steps = split_feedback(Fake(pieces("심사위원 1\n1. 표를 고치세요.", "심사위원 2\n2. 쪽수를 넣으세요.")), text)
    assert len(steps) == 1 and told(got) == [("o1", "표를 고치세요."), ("o2", "쪽수를 넣으세요.")]


def test_심사자와_날짜는_모델이_요청으로_내도_번호를_밀지_않는다():
    name, date = "심사위원 A/B/C", "작성일: 2026-12-26"
    first, praise, second = "1. 표를 고치세요.", "2. 잘 읽었습니다.", "3. 문헌을 확인하세요."
    feedback = "\n".join([name, date, first, praise, "심사위원 B", second])
    got, steps = split_feedback(Fake(pieces(name, date + "\n" + first, praise, "심사위원 B", second, no=[praise])), feedback)
    assert len(steps) == 1
    assert [(o.id, o.text) for o in got] == [("o1", "표를 고치세요."), ("n1", "잘 읽었습니다."), ("o3", "문헌을 확인하세요.")]


@pytest.mark.parametrize("tail", ["현장 양식 원제는 둡니다.", "발췌문에서 화자가 쓴 말까지 바꾸지는 마세요.", "참여자가 한 말은 손대지 말 것.", "초록·논의는 아래 별도 의견대로 맞추세요.", "뒷장은 별도 의견을 따를 것."])
def test_번호_안의_명시적_예외와_안내는_앞_요청과_함께_둔다(tail):
    first = "1. 저자 서술의 용어를 고치세요."
    text = f"{first} {tail}\n2. 각주를 확인하세요."
    got, _ = split_feedback(Fake(pieces(first, tail, "2. 각주를 확인하세요.")), text)
    assert told(got) == [("o1", f"저자 서술의 용어를 고치세요. {tail}"), ("o2", "각주를 확인하세요.")]


def test_심사위원마다_1번부터_시작하면_전처럼_차례로_붙인다():
    text = "아래를 고치세요.\n1. 표를 고치세요.\n심사위원 2\n1. 쪽수를 넣으세요."
    got, steps = split_feedback(Fake(pieces("아래를 고치세요.\n1. 표를 고치세요.", "1. 쪽수를 넣으세요.")), text)
    assert len(steps) == 1 and [o.id for o in got] == ["o1", "o2"]


@pytest.mark.parametrize("fixed", [True, False])
def test_논문_예시의_피드백은_교수님_번호_그대로고_워드_메모는_10번이다(fixed):
    folder = Path(__file__).parents[1] / "example" / "thesis"
    feedback, doc = (folder / "피드백.txt").read_text("utf-8").strip(), read_docx(folder / "학위논문_축약본.docx")
    head, *items = feedback.split("\n")
    praise = head.removesuffix(LEAD).strip()
    memos = [c.text for c in doc.comments if c.text.strip() and not c.done]
    stuck, right = pieces(praise, f"{LEAD}\n{items[0]}", *items[1:], no=[praise]), pieces(praise, LEAD, *items, no=[praise, LEAD])
    m = Fake(*([stuck, right] if fixed else [stuck] * 3), *(pieces(x) for x in memos))
    got = collect_opinions(m, doc, feedback)
    assert len(items) == 9 and len(memos) == 1
    assert told(got) == [(f"o{n}", x.split(". ", 1)[1]) for n, x in enumerate(items, 1)] + [("o10", memos[0])]
    assert next(o for o in got if o.id == "o10").block_id


def test_한도를_넘기_전에_멈추고_쓴_돈은_남는다(tmp_path):
    p = tmp_path / "spend.json"
    b = Budget(1.0, p)
    b.hold(0.6)
    with pytest.raises(BudgetExceeded):
        b.hold(0.6)
    b.settle(0.6, 0.25)
    assert Budget(1.0, p).spent == 0.25


def test_저장된_입력과_처음_저장하는_입력의_값이_다르다():
    assert cost_of("gpt-6.1-terra", Usage(input=1_000_000)) == pytest.approx(1.0)
    assert cost_of("gpt-6.1-terra", Usage(input=1_000_000, cached=1_000_000)) == pytest.approx(0.05)
    assert cost_of("gpt-6.1-terra", Usage(input=1_000_000, cache_write=1_000_000, output=100_000)) == pytest.approx(1.75)


def test_저장한_답은_같은_반복에서만_다시_쓴다(tmp_path):
    msg = [{"role": "user", "content": "x"}]
    m = Fake("하나", "둘")
    assert not Recorded(tmp_path, m, "h01/1").complete("s", msg).replayed
    again = Recorded(tmp_path, m, "h01/1").complete("s", msg)
    assert (again.text, again.replayed) == ("하나", True)
    assert Recorded(tmp_path, m, "h01/2").complete("s", msg).text == "둘"
    with pytest.raises(ModelError):
        Recorded(tmp_path, None, "없음", "fake").complete("s", msg)


def test_피드백의_목록_번호는_떼고_소수점은_남긴다():
    text = "1. 표를 고치세요.\n2) 3.2절을 보세요."
    got, _ = split_feedback(Fake({"opinions": [{"quote": q, "request": True} for q in text.split("\n")]}), text)
    assert [o.text for o in got] == ["표를 고치세요.", "3.2절을 보세요."]


def test_지어낸_숫자로_설명하면_이유를_받고_다시_푼다():
    bad = dict(decision="student", reason="평균은 14.9분입니다.", reanalysis=True, todos=[{"text": "평균을 14.9분으로 고치세요."}])
    m = Fake(call("submit", **bad), call("submit", decision="student", reason="원자료가 필요합니다.", reanalysis=True, todos=[{"text": "평균을 다시 구하세요."}]))
    r = solve(m, survey(), ALIGN)
    assert (r.status, r.attempts) == ("student", 2) and "14.9" in m.seen[1][-1]["content"]


def test_풀지_못하면_모델이_쓴_글을_남기지_않는다():
    bad = dict(decision="fix", ways=["의견대로 고칩니다."], reason="118명으로 모두 고쳤습니다.", changes=[{"what": "인원", "old": "120명", "new": "999명"}], edits=[{"block_id": "p1", "old": "120", "new": "999"}])
    r = solve(Fake(call("submit", **bad)), survey(), ALIGN)
    assert r.status == "unsolved" and r.submission.edits == [] and "고쳤습니다" not in r.submission.reason


def test_여러_문단에_걸친_메모는_어디까지인지_알려_준다():
    assert "p1부터 p3까지 메모" in first_message(survey(), Opinion("o1", "다듬으세요.", block_id="p1", until="p3"))
    assert "p1에 메모" in first_message(survey(), Opinion("o1", "다듬으세요.", block_id="p1"))


def test_고치는_답에는_의견대로_하는_길을_적게_한다():
    none = {k: v for k, v in GOOD.items() if k != "ways"}
    m = Fake(call("submit", **none), call("submit", **GOOD))
    r = solve(m, survey(), ALIGN)
    assert r.status == "fix" and r.attempts == 2 and "ways" in m.seen[1][-1]["content"]


def test_근거_없이_고른_답은_여쭤보기로_바꾸게_한다():
    two = {**GOOD, "ways": ["118명에 맞춥니다.", "120명에 맞춥니다."]}
    ask = dict(decision="ask", reason="어느 쪽이 맞는지 적혀 있지 않습니다.", question="118명과 120명 가운데 어느 쪽에 맞출까요?", ways=two["ways"])
    m = Fake(call("submit", **two), call("submit", **ask))
    r = solve(m, survey(), ALIGN)
    assert r.status == "ask" and r.submission.ways == two["ways"] and "하나로 정한 근거가 없습니다" in m.seen[1][-1]["content"]
