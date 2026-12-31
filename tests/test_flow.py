"""원고 하나의 흐름: 접수, 해결, 검토, 답 받기, 다시 계산한 값, 승인, 이어하기."""

import json
import zipfile
from threading import BoundedSemaphore, Event, Thread

import docx
import pytest
from test_pipeline import src, text_of  # noqa: F401

from doejipi import flow as F
from doejipi.docx_read import read_docx
from doejipi.docx_write import accept_all
from doejipi.flow import CLOSED, SETTLED, Flow, FlowError, Team
from doejipi.models import BudgetExceeded, ModelError, Reply
from doejipi.recount import RecountError
from doejipi.schema import FIX, Issue

COUNT = "분석 인원이 표와 본문이 다릅니다. 표에 맞추세요."
AGAIN = "4학년 응답 5명도 빼고 다시 보세요."
MEAN = "결론에도 평균을 적으세요."
SCALE = "몇 점 척도인지 밝히세요."


NOTHING_LEFT = dict(decision="fix", ways=["의견대로 고칩니다."], reason="새 값과 어긋나는 말은 없습니다.")  # 다시 계산한 값을 넣은 뒤의 마무리


def block(doc, text):
    return next(b for b in doc.blocks if text in b.text)


def source(b, value):
    return [{"kind": "block", "ref": b.id, "value": value}]


class Play:
    """의견마다 정해 둔 제출을 차례로 내는 가짜 모델. 마지막 것은 되풀이한다."""

    name = "fake"

    def __init__(self, doc, **plays):
        self.doc, self.asked = doc, []
        total = next(b for b in doc.blocks if b.kind == "cell" and b.text == "118")
        body = block(doc, "150부를")
        keep = [{"spot_id": f"{body.id}:{body.text.index(p)}-{body.text.index(p) + len(p)}", "answer": "keep", "reason": "회수한 부수입니다."} for p in ("120", "80.0")]
        count = dict(decision="fix", ways=["의견대로 고칩니다."], reason="표에는 118명입니다.", changes=[{"what": "분석 인원", "old": "120명", "new": "118명", "is_count": True}], spots=keep)
        count["edits"] = [{"block_id": block(doc, "이용자 120명").id, "old": "120", "new": "118", "sources": source(total, "118")}, {"block_id": block(doc, "백이십 명").id, "old": "백이십", "new": "백십팔", "sources": source(total, "118")}]
        again = dict(decision="student", reason="원자료가 필요합니다.", reanalysis=True, changes=[{"what": "분석 인원", "old": "118명", "new": "", "is_count": True}], todos=[{"text": "4학년 5명을 빼고 다시 분석하기"}])
        self.plays = {COUNT: [count], AGAIN: [again, NOTHING_LEFT], MEAN: [self.mean("3.84")], SCALE: [dict(decision="already", reason="방법에 적혀 있습니다.", quotes=[{"block_id": block(doc, "5점 척도").id, "text": "5점 척도를 사용하였다"}])], **plays}
        self.turn = {}

    def mean(self, value):
        b = block(self.doc, "높게 나타났다")
        return dict(decision="fix", ways=["의견대로 고칩니다."], reason="결과의 평균을 옮겼습니다.", changes=[{"what": "평균", "old": "", "new": value}], edits=[{"block_id": b.id, "old": "높게 나타났다", "new": f"평균 {value}로 높게 나타났다", "sources": source(block(self.doc, "평균은 3.84"), value)}])

    def complete(self, system, messages):
        first = messages[0]["content"]
        self.asked.append(first)
        if "나누어" in first:
            lines = first.split("<피드백>\n")[1].split("\n</피드백>")[0].split("\n")
            return say({"opinions": [{"quote": q, "request": "잘 썼" not in q} for q in lines if q]})
        if "부른다" in system and len(messages) == 1 and "read" in system and self.reads(first):
            return say({"note": "모두 읽습니다.", "calls": [{"tool": "read", "args": {"from": "p0"}}]})
        key = next(k for k in self.plays if k in first.split("</의견>")[0])
        n = self.turn[key] = self.turn.get(key, -1) + 1
        play = self.plays[key][min(n, len(self.plays[key]) - 1)]
        if isinstance(play, Exception):
            raise play
        return say({"note": "", "calls": [{"tool": "submit", "args": play}]})

    def reads(self, first):
        """낱말만 바뀌는 수정은 원고를 끝까지 읽어야 받아 준다."""
        return any(x in first.split("</의견>")[0] for x in (MEAN, "바꾸세요"))


class Critic:
    """정해 둔 지적을 차례로 내는 가짜 검토자. 다 쓰면 지적이 없다."""

    name = "critic"

    def __init__(self, *turns, ways=("의견대로 고칩니다.",), basis=None):
        self.turns, self.asked, self.ways, self.basis = list(turns), [], list(ways), basis

    def complete(self, system, messages):
        told = messages[-1]["content"]
        if len(messages) == 1 or "<검토할 답>" in told:
            if "<검토할 답>" in told:
                self.asked.append("\n".join(m["content"] for m in messages))
            return say({"note": "원고를 읽습니다.", "calls": [{"tool": "outline", "args": {}}]})
        if not any("<검토할 답>" in m["content"] for m in messages):
            return say({"note": "의견만 읽었습니다.", "ways": self.ways, "basis": self.basis})
        turn = self.turns.pop(0) if self.turns else []
        if isinstance(turn, Exception):
            raise turn
        return say({"note": "원고와 맞춰 봤습니다.", "objections": turn})


def say(data):
    return Reply(json.dumps(data, ensure_ascii=False), seconds=1.0, cost=0.01)


@pytest.fixture
def make(src):  # noqa: F811
    def build(feedback, reviewer=None, **plays):
        doc, events = read_docx(src), []
        model = Play(doc, **plays)
        flow = Flow(src, doc, events.append, workers=1)
        team = Team(model, reviewer)
        flow.run(team, feedback)
        return flow, team, events

    return build


def status(flow):
    return {i: x.result.status for i, x in flow.items.items()}


def versions(flow, *ids):
    return {i: flow.items[i].version for i in ids or flow.items}


def fresh(flow, i, change=None):
    """4학년 5명을 뺀 뒤의 값. 옛값마다 새 값을 적는다."""
    table = {"118": "113", "3.84": "3.91", "0.62": "0.60", "2.31": "2.40", "<.05": "<.05", "3.71": "3.80", "0.60": "0.58", "3.97": "4.02", "0.61": "0.59", **(change or {})}
    sums = iter(["57", "56", "57", "56"])
    return {r.id: next(sums) if r.old == "59" else table.get(r.old) for r in flow.sheet(i) if r.parts is None}


# --- 처음부터 끝까지 ---


def test_의견마다_풀고_검토하고_모든_의견이_대조표에_남는다(make, tmp_path):
    flow, _, events = make(f"잘 썼습니다.\n{COUNT}\n{AGAIN}\n{SCALE}", Critic())
    assert status(flow) == {"o1": "fix", "o2": "student", "o3": "already"}
    states = [e["state"] for e in events if e["type"] == "state" and e["opinion"] == "o1"]
    assert states == ["solving", "reviewing", "settled"]
    assert all(x.result.reviewed for x in flow.items.values())
    done = flow.finish(tmp_path / "out", versions(flow, "o1", "o3"))
    table = text_of(done.report)
    assert all(q in table for q in ("잘 썼습니다.", COUNT, AGAIN, SCALE)) and "해당 없음" in table
    assert {x.state for x in flow.items.values()} == {CLOSED}


@pytest.mark.parametrize("n", [2, 3])
def test_한_번호를_쪼개도_원문과_앞_수정안을_받아_차례로_푼다(src, n):
    from test_agent import pieces

    doc = read_docx(src)
    parts = [COUNT, "그 결과로 요약도 확인하세요.", "각주에도 같은 인원을 확인하세요."][:n]
    parent = "1. " + " ".join(parts)
    other_started = Event()
    base = Play(doc)
    got = []

    class Split(Play):
        def complete(self, system, messages):
            first = messages[0]["content"]
            if "<피드백>" in first:
                return say(pieces(*parts, SCALE))
            mine = first.split("</의견>")[0]
            if SCALE in mine:
                other_started.set()
                return super().complete(system, messages)
            i = next(i for i, part in enumerate(parts) if part in mine)
            assert parent in first and "조건과 예외를 지키고" in first
            assert f"- 2번: {SCALE}" in first and f"- 1-{i + 1}번:" not in first
            assert not any(f"- 1-{j + 1}번:" in first for j in range(n))
            got.append(i)
            if i == 0:
                assert other_started.wait(3)
                return super().complete(system, messages)
            assert "「120」 → 「118」" in first
            return say({"calls": [{"tool": "submit", "args": base.plays[SCALE][0]}]})

    critic = Critic()
    flow = Flow(src, doc, workers=2)
    flow.run(Team(Split(doc), critic), parent + "\n2. " + SCALE)
    assert got == list(range(n))
    assert status(flow) == {"o1-1": "fix", **{f"o1-{i + 1}": "already" for i in range(1, n)}, "o2": "already"}
    assert sum(parent in prompt for prompt in critic.asked) == n


def test_그대로인_값을_포함한_재계산도_이어하기에서_보존한다(make, tmp_path):
    flow, team, _ = make(AGAIN)
    values = fresh(flow, "o1")
    for i, row in enumerate(r for r in flow.sheet("o1") if r.old == "59"):
        values[row.id] = None if i % 2 == 0 else "54"
    flow.recount(team, "o1", values)
    before = flow.items["o1"].result
    assert len(before.submission.edits) == 14
    save = tmp_path / "시험.doejipi"
    flow.save(save)
    loaded = Flow.load(save, tmp_path / "다시_연_원고.docx")
    item = loaded.items["o1"]
    assert item.paused and item.result.status == "fix" and not item.result.issues
    assert item.result.context.calcs == before.context.calcs and item.result.submission.edits == before.submission.edits


@pytest.mark.parametrize(("key", "value"), [("version", "1"), ("version", True), ("leans", [1]), ("leans", {"o2": "1"})])
def test_이어하기의_판_번호와_의존_목록_형식을_검사한다(make, tmp_path, key, value):
    flow, _, _ = make(f"{COUNT}\n{SCALE}")
    path = tmp_path / "원본.doejipi"
    flow.save(path)
    with zipfile.ZipFile(path) as z:
        raw, state = z.read("원고.docx"), json.loads(z.read("상태.json"))
    state["items"]["o1"][key] = value
    target = tmp_path / "시험.doejipi"
    with zipfile.ZipFile(target, "w") as z:
        z.writestr("원고.docx", raw)
        z.writestr("상태.json", json.dumps(state))
    with pytest.raises(FlowError, match="이어하기 파일을 읽지 못했습니다"):
        Flow.load(target, tmp_path / "다시.docx")


def test_교훈을_제안하는_동안에도_파일을_만든다(make, tmp_path, monkeypatch):
    from doejipi import server as S

    flow, team, _ = make(COUNT)
    reason = "다시 봐 주세요."
    flow.say(team, "o1", "returned", reason)
    run = S.Run(tmp_path, False, slots=BoundedSemaphore(2))
    run.flow = flow
    entered, release = Event(), Event()
    answers = []

    def propose(*args):
        entered.set()
        assert release.wait(5)
        return "표를 확인한다."

    monkeypatch.setattr(S.L, "propose", propose)
    worker = Thread(target=lambda: answers.append(run.lesson(team, "o1", reason)))
    worker.start()
    try:
        assert entered.wait(5)
        assert run.finish(versions(flow))["edits"] == 2
    finally:
        release.set()
        worker.join(5)
    assert answers == ["표를 확인한다."]


def test_예시를_여러_개_열어도_실제_원고의_두_슬롯은_그대로다(tmp_path):
    from doejipi import server as S

    slots = BoundedSemaphore(2)
    examples = [S.Run(tmp_path, True, slots=slots) for _ in range(3)]
    live = S.Run(tmp_path, False, slots=slots)
    for ex in examples:
        ex.admit()
    live.admit()
    live.admit()
    with pytest.raises(S.Bad) as e:
        live.admit()
    assert e.value.status == 429
    for ex in examples:
        ex.release()
    with pytest.raises(S.Bad):
        live.admit()
    live.release()
    live.release()


def test_고쳐_달라는_말이_없으면_알린다(make):
    with pytest.raises(FlowError, match="찾지 못했습니다"):
        make("잘 썼습니다.")


@pytest.mark.parametrize("style", ["line", "paragraph", "mail"])
def test_번호_없는_줄과_문단의_조각도_원문과_앞_수정안을_받는다(src, style):
    from test_agent import pieces

    doc = read_docx(src)
    tail = "그 결과로 요약도 확인하세요."
    parent = COUNT + ("\n" if style == "paragraph" else " ") + tail
    if style == "mail":
        parent = "검토했습니다. 원고의 분석 인원을 중심으로 읽었습니다. " + parent
    feedback = parent + ("\n\n" if style == "paragraph" else "\n") + SCALE
    prompts = []

    class Split(Play):
        def complete(self, system, messages):
            first = messages[0]["content"]
            if "<피드백>" in first:
                start = parent[:parent.index(tail)].strip()
                return say(pieces(start, tail, SCALE))
            mine = first.split("</의견>")[0]
            if len(messages) == 1:
                prompts.append(first)
            if tail in mine:
                return say({"calls": [{"tool": "submit", "args": self.plays[SCALE][0]}]})
            return super().complete(system, messages)

    flow = Flow(src, doc, workers=1)
    flow.run(Team(Split(doc)), feedback)
    assert status(flow) == {"o1": "fix", "o2": "already", "o3": "already"}
    assert parent in prompts[0] and parent in prompts[1] and "「120」 → 「118」" in prompts[1]
    assert "<원항목>" not in prompts[2] and "- 1번:" not in prompts[1]


def test_표에_없는_상태로는_갈_수_없다(make):
    flow, _, _ = make(COUNT)
    item = flow.items["o1"]
    item.state = "received"
    with pytest.raises(FlowError, match="갈 수 없습니다"):
        flow._move(item, SETTLED)


def test_의견_하나가_실패해도_나머지는_끝난다(make):
    flow, _, _ = make(f"{COUNT}\n{AGAIN}\n{SCALE}", **{AGAIN: [ModelError("연결이 끊겼습니다.")], SCALE: [RuntimeError("뜻밖의 오류")]})
    assert status(flow) == {"o1": "fix", "o2": "unsolved", "o3": "unsolved"}
    assert "연결이 끊겼습니다" in flow.items["o2"].result.issues[0].message
    assert "뜻밖" not in flow.items["o3"].result.issues[0].message


# --- 검토 ---


def missed(doc):
    return [{"kind": "missed", "block_id": block(doc, "120분이").id, "quote": "120분", "why": "설문 시간도 확인해야 합니다."}]


def test_검토의_지적을_받고_다시_푼다(make, src):  # noqa: F811
    critic = Critic(missed(read_docx(src)))
    flow, team, events = make(COUNT, critic)
    r = flow.items["o1"].result
    assert r.status == FIX and r.reviewed and r.doubts == [] and r.before_review is not None
    assert len(critic.asked) == 2 and team.solver.turn[COUNT] == 1
    states = [e["state"] for e in events if e["type"] == "state"]
    assert states == ["solving", "reviewing", "solving", "reviewing", "settled"]
    # 푸는 쪽, 의견만 먼저 읽기(2), 검토(2), 다시 푸는 쪽, 다시 검토(2)
    assert [s["by"] for s in r.steps] == ["solver", *["reviewer"] * 4, "solver", *["reviewer"] * 2]
    assert r.steps[4]["objections"][0]["quote"] == "120분" and r.steps[-1]["objections"] == []


# --- 답을 보기 전에 의견만 읽기 ---

TWO_WAYS = ["표의 118명에 맞춥니다.", "본문의 120명에 맞춥니다."]


def test_답을_보지_않고_센_길이_더_많으면_근거를_대거나_여쭤본다(make, src):  # noqa: F811
    first = Play(read_docx(src)).plays[COUNT][0]
    ask = dict(decision="ask", reason="어느 쪽이 맞는지 적혀 있지 않습니다.", question="118명과 120명 가운데 어느 쪽에 맞출까요?", ways=TWO_WAYS)
    critic = Critic(ways=TWO_WAYS)
    flow, team, events = make(COUNT, critic, **{COUNT: [first, ask]})
    r = flow.items["o1"].result
    assert r.status == "ask" and r.submission.ways == TWO_WAYS and r.reviewed
    assert len(critic.asked) == 1  # 어긋난 답은 검토하기 전에 되묻는다
    assert [e["state"] for e in events if e["type"] == "state"] == ["solving", "reviewing", "solving", "reviewing", "settled"]
    # 근거를 대면 고친 답이 남는다
    flow, _, _ = make(COUNT, Critic(ways=TWO_WAYS), **{COUNT: [first, {**first, "ways": TWO_WAYS, "basis": {"kind": "feedback", "value": COUNT[-9:]}}]})
    assert status(flow) == {"o1": "fix"} and flow.items["o1"].result.submission.basis
    # 까닭을 적고 같은 답을 다시 내면 검토자가 정한다
    flow, _, _ = make(COUNT, Critic(ways=TWO_WAYS), **{COUNT: [first, first]})
    assert status(flow) == {"o1": "fix"} and flow.items["o1"].result.reviewed


def test_하나로_정해_주는_글을_찾았으면_여쭤본_답에_그_글을_보인다(make, src):  # noqa: F811
    first = Play(read_docx(src)).plays[COUNT][0]
    ask = dict(decision="ask", reason="어느 쪽이 맞는지 적혀 있지 않습니다.", question="118명과 120명 가운데 어느 쪽에 맞출까요?", ways=TWO_WAYS)
    settled = {"kind": "feedback", "value": COUNT[-9:]}
    flow, _, _ = make(COUNT, Critic(ways=TWO_WAYS, basis=settled), **{COUNT: [ask, first]})
    assert status(flow) == {"o1": "fix"}
    flow, _, _ = make(COUNT, Critic(ways=TWO_WAYS, basis=settled), **{COUNT: [ask, ask]})
    assert status(flow) == {"o1": "ask"}


def test_의견만_읽다가_끊겨도_답은_검토한다(make):
    flow, _, _ = make(COUNT, Critic(ways=[" "]))  # 끝내 길을 세지 못했다
    r = flow.items["o1"].result
    assert r.status == FIX and r.reviewed and sum(s["by"] == "reviewer" for s in r.steps) == 7


def test_끝까지_남은_지적은_합의하지_않고_보여_준다(make, src):  # noqa: F811
    doubt = missed(read_docx(src))
    flow, _, _ = make(COUNT, Critic(doubt, doubt, doubt))
    r = flow.items["o1"].result
    assert r.status == FIX and [o.quote for o in r.doubts] == ["120분"]


@pytest.mark.parametrize("error", [ModelError("인터넷 연결을 확인해 주세요."), BudgetExceeded("승인한 금액 0.30달러를 넘을 수 있어 멈췄습니다.")])
def test_검토가_끊겨도_통과한_답과_까닭은_남는다(make, tmp_path, error):
    from doejipi.server import result_view

    flow, _, _ = make(COUNT, Critic(error))
    r = flow.items["o1"].result
    assert r.status == FIX and r.reviewed is False
    assert result_view(flow.doc, r)["issues"] == [str(error)]
    report = text_of(flow.finish(tmp_path / "out", versions(flow)).report)
    assert "검토를 마치지 못했습니다" in report and str(error) in report


def test_승인해도_남은_지적은_대조표에_적는다(make, src, tmp_path):  # noqa: F811
    doubt = missed(read_docx(src))
    flow, _, _ = make(COUNT, Critic(doubt, doubt, doubt))
    table = text_of(flow.finish(tmp_path / "out", versions(flow)).report)
    assert "지적이 남았습니다" in table and "설문 시간도 확인해야 합니다." in table


def test_지적을_받고_다시_풀다_끊기면_앞의_답과_지적을_남긴다(make, src):  # noqa: F811
    doc = read_docx(src)
    first = Play(doc).plays[COUNT][0]
    flow, _, _ = make(COUNT, Critic(missed(doc)), **{COUNT: [first, ModelError("끊김")]})
    r = flow.items["o1"].result
    assert r.status == FIX and len(r.submission.edits) == 2 and [o.quote for o in r.doubts] == ["120분"]


# --- 돌려보내기와 답 ---


def test_돌려보내면_이유를_받아_다시_풀고_옛_승인은_쓸_수_없다(make, tmp_path):
    flow, team, _ = make(COUNT)
    old = versions(flow)
    assert flow.say(team, "o1", "returned", "결론은 한글로 적은 숫자를 그대로 두고 싶어요.") == ["o1"]
    asked = team.solver.asked[-1]
    assert "학생이 돌려보낸 이유" in asked and "그대로 두고 싶어요" in asked and "앞에서 낸 답" in asked
    with pytest.raises(FlowError, match="다시 승인해"):
        flow.finish(tmp_path / "out", old)
    assert flow.finish(tmp_path / "out", versions(flow)).edits


def test_다시_풀다_실패하면_앞의_답을_그대로_둔다(make, src):  # noqa: F811
    first = Play(read_docx(src)).plays[COUNT][0]
    flow, team, _ = make(COUNT, **{COUNT: [first, ModelError("끊김")]})
    flow.say(team, "o1", "returned", "다시 봐 주세요.")
    r = flow.items["o1"].result
    assert r.status == FIX and len(r.submission.edits) == 2 and "다시 풀지 못해" in r.issues[0].message


X, Y = "살펴보았다를 분석하였다로 바꾸세요.", "살펴보았다를 조사하였다로 바꾸세요."


def rename(doc, new):
    b = block(doc, "이용 만족도를 살펴보았다")
    return dict(decision="fix", ways=["의견대로 고칩니다."], reason="말을 바꿨습니다.", changes=[{"what": "용어", "old": "살펴보았다", "new": new}], edits=[{"block_id": b.id, "old": "살펴보았다", "new": new}])


def ask(*clashes):
    return dict(decision="ask", reason="두 말이 다릅니다.", question="분석하였다와 조사하였다 가운데 어느 말로 쓸까요?", clashes=list(clashes))


def test_부딪친_의견은_합쳐서_한_번_더_푼다(make, src, tmp_path):  # noqa: F811
    doc = read_docx(src)
    flow, team, _ = make(f"{X}\n{Y}", **{X: [rename(doc, "분석하였다"), rename(doc, "분석하여 조사하였다")], Y: [rename(doc, "조사하였다")]})
    assert status(flow) == {"o1": "fix", "o2": "fix"} and flow.items["o1"].result.tied == ["o2"]
    asked = team.solver.asked[-1]
    assert '번호="1·2번"' in asked and X in asked and Y in asked and "하나로 합쳐 푼다" in asked and "「살펴보았다」 → 「조사하였다」" in asked
    done = flow.finish(tmp_path / "out", versions(flow))
    assert len(done.edits) == 1 and text_of(done.report).count("분석하여 조사하였다") == 1  # 대조표에는 한 줄로 적는다
    with pytest.raises(RuntimeError, match="함께 승인하거나"):
        flow.finish(tmp_path / "out", versions(flow, "o1"))


def test_합쳐도_정할_수_없으면_질문_하나로_묻고_답_하나로_함께_푼다(make, src, tmp_path):  # noqa: F811
    doc = read_docx(src)
    flow, team, _ = make(f"{X}\n{Y}", **{X: [rename(doc, "분석하였다"), ask(), rename(doc, "조사하였다")], Y: [rename(doc, "조사하였다")]})
    assert status(flow) == {"o1": "ask", "o2": "ask"}
    assert text_of(flow.finish(tmp_path / "out", {}).report).count("어느 말로 쓸까요?") == 1
    assert flow.say(team, "o2", "professor", "조사하였다로 하세요.") == ["o1", "o2"]
    assert status(flow) == {"o1": "fix", "o2": "fix"} and [a.text for a in flow.items["o1"].answers] == ["조사하였다로 하세요."]


def test_모델이_어긋난다고_한_의견도_합쳐서_푼다(make, src):  # noqa: F811
    """하나는 묻고 하나는 고치면 답을 받기도 전에 한쪽만 반영된다."""
    doc = read_docx(src)
    flow, _, _ = make(f"{X}\n{Y}", **{X: [ask("2번"), ask("2번")], Y: [rename(doc, "조사하였다")]})
    assert status(flow) == {"o1": "ask", "o2": "ask"} and flow.items["o2"].result.tied == ["o1"]


def test_합쳐_풀다_끊기면_코드가_여쭤보기로_넘긴다(make, src):  # noqa: F811
    doc = read_docx(src)
    flow, _, _ = make(f"{X}\n{Y}", **{X: [rename(doc, "분석하였다"), ModelError("끊김")], Y: [rename(doc, "조사하였다")]})
    q = flow.items["o1"].result.submission.question
    assert status(flow) == {"o1": "ask", "o2": "ask"} and X in q and Y in q and "p1" not in q


def test_말이_안_되는_부탁은_받지_않는다(make):
    flow, team, _ = make(COUNT)
    for i, by, text, why in (("o9", "returned", "x", "없는 의견"), ("o1", "someone", "x", "누구의"), ("o1", "returned", "  ", "적어 주세요")):
        with pytest.raises(FlowError, match=why):
            flow.say(team, i, by, text)
    with pytest.raises(FlowError, match="풀지 못한 의견만"):
        flow.retry(team, "o1")
    with pytest.raises(FlowError, match="다시 계산한 값을 넣는 의견이 아닙니다"):
        flow.sheet("o1")


def test_풀지_못한_의견은_다시_풀_수_있다(make, src):  # noqa: F811
    first = Play(read_docx(src)).plays[COUNT][0]
    flow, team, _ = make(COUNT, **{COUNT: [ModelError("끊김"), first]})
    assert status(flow) == {"o1": "unsolved"}
    flow.retry(team, "o1")
    assert status(flow) == {"o1": "fix"}


# --- 다시 계산한 값 ---


@pytest.mark.parametrize("feedback", [AGAIN + " 「5점 척도」는 그대로 두세요.", "연구 결과에서 " + AGAIN])
def test_값을_채우고_내보낼_때는_보존_인용과_절의_읽기를_요구하지_않는다(make, tmp_path, feedback):
    flow, team, _ = make(feedback)
    flow.recount(team, "o1", fresh(flow, "o1"))
    r = flow.items["o1"].result
    assert r.status == FIX and not r.context.read and not r.issues
    save = tmp_path / "저장.doejipi"
    flow.save(save)
    loaded = Flow.load(save, tmp_path / "다시.docx")
    assert loaded.finish(tmp_path / "out", versions(loaded)).edits


def test_코드가_채운_수정은_글자_선언이_있어도_읽기만_면제한다(make):
    from dataclasses import replace
    from doejipi.schema import Change

    flow, _, _ = make(AGAIN)
    _, r = flow.fill("o1", fresh(flow, "o1"))
    sub = replace(r.submission, changes=[*r.submission.changes, Change("표현", "과거 표현", "새 표현")])
    assert "unread" in {x.code for x in F.check(replace(r.context, recounted=()), sub).issues}
    assert not F.recheck(r.context, replace(r, submission=sub)).issues


def test_다시_계산한_값은_코드가_모든_자리에_넣는다(make, tmp_path):
    flow, team, _ = make(AGAIN, Critic())
    flow.recount(team, "o1", fresh(flow, "o1"))
    r = flow.items["o1"].result
    assert r.status == FIX and r.reviewed and "코드가 이미 넣었다" in team.solver.asked[-1]
    assert not [t for t in r.submission.todos if "다시 분석하기" in t.text]  # 끝난 할 일은 남기지 않는다
    done = flow.finish(tmp_path / "out", versions(flow))
    accept_all(done.revised, tmp_path / "yes.docx")
    now = text_of(tmp_path / "yes.docx")
    assert "113명을 분석하였다" in now and "(N=113)" in now and "3.91(SD=0.60)" in now and "t=2.40" in now
    assert "50.4" in now and "49.6" in now  # 비율은 묻지 않고 코드가 다시 계산한다
    assert "118" not in now and "3.84" not in now
    assert "120부를 회수" in now


def excluded(doc, count="113"):
    """값을 넣은 문장에 무엇을 뺐는지 보태는 마무리. 숫자가 든 자리까지 함께 고친다."""
    b = block(doc, "불성실 응답 2부를 제외한 118명")
    return dict(decision="fix", ways=["의견대로 고칩니다."], reason="뺀 사람을 밝혔습니다.", changes=[{"what": "뺀 응답", "old": "", "new": "4학년 5명"}], edits=[{"block_id": b.id, "old": "불성실 응답 2부를 제외한 118명", "new": f"불성실 응답 2부와 4학년 5명을 제외한 {count}명", "sources": [{"kind": "feedback", "ref": "o1", "value": "5"}, {"kind": "answer", "ref": "a1", "value": count}]}])


def test_값을_넣은_뒤_남은_글은_에이전트가_마무리한다(make, src, tmp_path):  # noqa: F811
    p = Play(read_docx(src))
    third = excluded(p.doc)
    third["edits"] = [{**third["edits"][0], "new": "불성실 응답 2부와 3학년 5명을 제외한 113명"}]
    flow, team, _ = make(AGAIN, Critic(), **{AGAIN: [p.plays[AGAIN][0], excluded(p.doc, "114"), third, excluded(p.doc)]})
    flow.recount(team, "o1", fresh(flow, "o1"))
    r = flow.items["o1"].result
    refused = [c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit" and c["result"] != "통과"]
    assert len(refused) == 2 and "그 값을 그대로 두세요" in refused[0]  # 모델은 학생이 넣은 값을 바꿀 수 없다
    assert "3학년" in refused[1] or "뺐다고" in refused[1]  # 의견에 없던 사람을 뺐다고 적을 수 없다
    done = flow.finish(tmp_path / "out", versions(flow))
    accept_all(done.revised, tmp_path / "yes.docx")
    assert "불성실 응답 2부와 4학년 5명을 제외한 113명" in text_of(tmp_path / "yes.docx")


@pytest.mark.parametrize("last", [ModelError("끊김"), RuntimeError("뜻밖"), dict(decision="ask", reason="모르겠습니다.", question="어떻게 할까요?")])
def test_글을_마무리하지_못해도_넣은_값은_잃지_않는다(make, src, last):  # noqa: F811
    p = Play(read_docx(src))
    flow, team, _ = make(AGAIN, Critic(), **{AGAIN: [p.plays[AGAIN][0], last]})
    flow.recount(team, "o1", fresh(flow, "o1"))
    r = flow.items["o1"].result
    assert r.status == FIX and r.reviewed is False and any(e.new == "3.91" for e in r.submission.edits)
    assert "글은 마무리하지 못했습니다" in r.submission.todos[0].text


def test_빈_칸과_읽을_수_없는_값은_줄마다_이유를_알린다(make):
    flow, team, _ = make(AGAIN)
    values = fresh(flow, "o1")
    ids = list(values)
    values[ids[0]], values[ids[1]] = "", "약 오십"
    values.pop(ids[2])
    with pytest.raises(RecountError) as e:
        flow.recount(team, "o1", values)
    assert set(e.value.problems) == set(ids[:3]) and "숫자로 읽을 수 없습니다" in e.value.problems[ids[1]]
    assert status(flow) == {"o1": "student"}
    with pytest.raises(RecountError, match="하나도 없습니다"):
        flow.recount(team, "o1", {i: None for i in ids})


def test_합계가_맞지_않으면_받지_않는다(make):
    flow, team, _ = make(AGAIN)
    with pytest.raises(FlowError, match="합계"):
        flow.recount(team, "o1", fresh(flow, "o1", {"118": "114"}))


def test_유의수준을_넘나들면_문장을_고치라고_알린다(make):
    flow, team, _ = make(AGAIN)
    flow.recount(team, "o1", fresh(flow, "o1", {"<.05": ".083"}))
    todos = [t.text for t in flow.items["o1"].result.submission.todos]
    assert any("유의수준 .05를 넘나듭니다" in t for t in todos)


def test_의견과_다른_인원이면_확인하라고_알린다(make):
    flow, team, _ = make(AGAIN)
    values = fresh(flow, "o1", {"118": "112"})
    for r in flow.sheet("o1"):
        if r.old == "59":
            values[r.id] = "56"
    flow.recount(team, "o1", values)
    assert any("5명을 빼라고" in t.text for t in flow.items["o1"].result.submission.todos)


def test_걸린_의견은_새_값으로_다시_풀고_옛값은_쓰지_못한다(make, src, tmp_path):  # noqa: F811
    p = Play(read_docx(src))
    flow, team, _ = make(f"{AGAIN}\n{MEAN}", **{MEAN: [p.mean("3.84"), p.mean("3.84"), p.mean("3.91")]})
    assert [(x.before, x.after) for x in flow.links] == [("o1", "o2")]
    old = versions(flow, "o2")
    assert flow.recount(team, "o1", fresh(flow, "o1")) == ["o1", "o2"]
    r = flow.items["o2"].result
    assert r.status == FIX and r.attempts == 2 and "3.91" in r.submission.edits[0].new
    sent = next(c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit")
    assert "3.84" in sent and "3.91" in team.solver.asked[-1]
    assert flow.items["o2"].leans == {"o1": 2} and flow._stale() == []
    with pytest.raises(FlowError, match="다시 승인해"):
        flow.finish(tmp_path / "out", {**versions(flow, "o1"), **old})
    with pytest.raises(FlowError, match="함께 승인하거나"):
        flow.finish(tmp_path / "out", versions(flow, "o2"))
    done = flow.finish(tmp_path / "out", versions(flow))
    accept_all(done.revised, tmp_path / "yes.docx")
    assert "평균 3.91로 높게" in text_of(tmp_path / "yes.docx")


def test_값을_고쳐_넣으면_처음_표에서_다시_시작한다(make):
    flow, team, _ = make(AGAIN)
    flow.recount(team, "o1", fresh(flow, "o1"))
    first = [r.id for r in flow.sheet("o1")]
    flow.recount(team, "o1", fresh(flow, "o1", {"3.84": "3.95"}))
    item = flow.items["o1"]
    assert first == [r.id for r in flow.sheet("o1")] and len(item.answers) == 1
    assert any(e.new == "3.95" for e in item.result.submission.edits)
    with pytest.raises(FlowError, match="값을 고쳐 넣어"):
        flow.say(team, "o1", "returned", "틀렸어요.")


ROUND = "3장의 평균은 소수 첫째 자리까지만 쓰세요."


def rounded(doc):
    b = block(doc, "평균은 3.84")
    return dict(decision="fix", ways=["의견대로 고칩니다."], reason="자릿수를 줄였습니다.", changes=[{"what": "평균", "old": "3.84", "new": "3.8"}], edits=[{"block_id": b.id, "old": "3.84", "new": "3.8", "sources": source(b, "3.84")}])


def test_다른_의견이_고친_값을_옮겼으면_고친_값으로_다시_푼다(make, src, tmp_path):  # noqa: F811
    """따로 풀면 결론에는 3.84, 결과에는 3.8이 남는다."""
    p = Play(read_docx(src))
    flow, team, _ = make(f"{MEAN}\n{ROUND}", **{MEAN: [p.mean("3.84"), p.mean("3.8")], ROUND: [rounded(p.doc)]})
    assert flow.items["o1"].leans == {"o2": 1} and "「3.84」 → 「3.8」" in team.solver.asked[-1]
    with pytest.raises(FlowError, match="함께 승인하거나"):
        flow.finish(tmp_path / "out", versions(flow, "o1"))
    done = flow.finish(tmp_path / "out", versions(flow))
    accept_all(done.revised, tmp_path / "yes.docx")
    assert "3.84" not in text_of(tmp_path / "yes.docx")


def test_대조표의_수정_후는_파일과_같은_글이다(make, src, tmp_path):  # noqa: F811
    """한 문단을 두 의견이 고치면 줄마다 다른 의견의 수정도 들어가 있어야 한다."""
    doc = read_docx(src)
    flow, _, _ = make(f"{COUNT}\n{X}", **{X: [rename(doc, "분석하였다")]})
    table = text_of(flow.finish(tmp_path / "out", versions(flow)).report)
    assert table.count("118명을 분석하여 이용 만족도를 분석하였다") == 2 and "118명을 분석하여 이용 만족도를 살펴보았다" not in table


def test_여러_의견의_같은_할_일은_한_번만_적는다(make, tmp_path):
    same = dict(decision="student", reason="새 자료가 필요합니다.", reanalysis=False, todos=[{"text": "설문 문항을 부록에 넣기"}])
    flow, _, _ = make(f"{COUNT}\n{SCALE}", **{COUNT: [same], SCALE: [same]})
    table = text_of(flow.finish(tmp_path / "out", {}).report)
    assert table.count("설문 문항을 부록에 넣기") == 1 and "(1, 2번) 설문 문항을" in table


# --- 이어하기 ---


def test_저장한_파일로_이어서_한다(make, tmp_path):
    flow, team, _ = make(f"{COUNT}\n{AGAIN}\n{MEAN}", Critic())
    flow.save(tmp_path / "이어하기.doejipi")
    again = Flow.load(tmp_path / "이어하기.doejipi", tmp_path / "새원고.docx", workers=1)
    assert again.doc.name == flow.doc.name and status(again) == status(flow) and versions(again) == versions(flow)
    assert [x.result.submission for x in again.items.values()] == [x.result.submission for x in flow.items.values()]
    assert [(x.before, x.after) for x in again.links] == [(x.before, x.after) for x in flow.links]
    p = Play(again.doc)
    p.plays[MEAN] = [p.mean("3.91")]
    assert again.recount(Team(p, Critic()), "o2", fresh(again, "o2")) == ["o1", "o2", "o3"]
    again.save(tmp_path / "둘째.doejipi")
    third = Flow.load(tmp_path / "둘째.doejipi", tmp_path / "셋째.docx")
    done = third.finish(tmp_path / "out", versions(third, "o2", "o3"))
    accept_all(done.revised, tmp_path / "yes.docx")
    assert "평균 3.91로" in text_of(tmp_path / "yes.docx")


def test_남이_고친_이어하기_파일은_검사를_피하지_못한다(make, tmp_path):
    flow, _, _ = make(COUNT)
    path = tmp_path / "이어하기.doejipi"
    flow.save(path)
    with zipfile.ZipFile(path) as z:
        raw, state = z.read("원고.docx"), json.loads(z.read("상태.json"))

    def write(name, raw, state):
        with zipfile.ZipFile(tmp_path / name, "w") as z:
            z.writestr("원고.docx", raw)
            z.writestr("상태.json", json.dumps(state, ensure_ascii=False))
        return tmp_path / name

    with pytest.raises(FlowError, match="읽지 못했습니다"):
        Flow.load(write("a", raw + b"x", state), tmp_path / "a.docx")
    with pytest.raises(FlowError, match="읽지 못했습니다"):
        Flow.load(write("b", raw, {**state, "version": 99}), tmp_path / "b.docx")
    (tmp_path / "c").write_bytes("zip이 아님".encode())
    with pytest.raises(FlowError, match="읽지 못했습니다"):
        Flow.load(tmp_path / "c", tmp_path / "c.docx")
    state["items"]["o1"]["result"]["submission"]["edits"][0]["new"] = "999"
    bad = Flow.load(write("d", raw, state), tmp_path / "d.docx")
    with pytest.raises(RuntimeError, match="다시 확인하는 단계"):
        bad.finish(tmp_path / "out", versions(bad))


def test_원본은_그대로다(make, src, tmp_path):  # noqa: F811
    before = src.read_bytes()
    flow, _, _ = make(COUNT)
    flow.finish(tmp_path / "out", versions(flow))
    assert src.read_bytes() == before and docx.Document(str(src)).paragraphs


def test_옛_인원으로_맞춘_의견은_새_인원으로_다시_풀어야_내보낸다(make, src, tmp_path):  # noqa: F811
    """1번은 120명을 118명으로 맞췄는데, 2번에서 분석 인원이 113명이 됐다."""
    first = Play(read_docx(src)).plays[COUNT][0]
    right = {**first, "reason": "표에는 113명입니다.", "changes": [{"what": "분석 인원", "old": "120명", "new": "113명", "is_count": True}], "edits": [{**e, "new": "113" if e["old"].isdigit() else "백십삼", "sources": [{**e["sources"][0], "value": "113"}]} for e in first["edits"]]}
    for plays, ok in (([first], False), ([first, right], True)):
        flow, team, _ = make(f"{COUNT}\n{AGAIN}", **{COUNT: plays})
        assert flow.recount(team, "o2", fresh(flow, "o2")) == ["o1", "o2"]
        if ok:
            done = flow.finish(tmp_path / "out", versions(flow))
            accept_all(done.revised, tmp_path / "yes.docx")
            now = text_of(tmp_path / "yes.docx")
            assert "이용자 113명을 분석하여" in now and "이용자 백십삼 명을 분석한" in now and "118" not in now
        else:
            with pytest.raises(FlowError, match="고치기 전의 값"):
                flow.finish(tmp_path / "out", versions(flow))


def test_다른_의견_덕분에_이미_반영됐으면_그_의견과_함께만_승인한다(make, src, tmp_path):  # noqa: F811
    """2번만 빼면 원고에는 고치기 전의 글이 남는다. 그때 1번을 "이미 반영됨"으로 내보내면 거짓이다."""
    p = Play(read_docx(src))
    at = block(p.doc, "불성실 응답 2부를 제외한 118명").id

    def said(text):
        return dict(decision="already", reason="분석 인원이 표와 같습니다.", quotes=[{"block_id": at, "text": text}])

    flow, team, _ = make(f"{COUNT}\n{AGAIN}", **{COUNT: [p.plays[COUNT][0], said("2부를 제외한 118명을 분석하였다"), said("2부를 제외한 113명을 분석하였다")]})
    flow.recount(team, "o2", fresh(flow, "o2"))
    r = flow.items["o1"].result
    assert r.status == "already" and flow.items["o1"].leans == {"o2": flow.items["o2"].version} and flow._stale() == []
    assert "고치기 전의 글" in next(c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit")  # 옛글은 근거가 되지 못한다
    with pytest.raises(FlowError, match="함께 승인하거나"):
        flow.finish(tmp_path / "out", versions(flow, "o1"))
    alone = "".join(cells(flow.finish(tmp_path / "none", {}).report))
    assert "근거로 든 글이 원고에 없습니다" in alone and "이미 반영됨" not in alone
    both = "".join(cells(flow.finish(tmp_path / "both", versions(flow)).report))
    assert "다른 의견에서 고친 뒤의 글입니다" in both and "제외한 118명" in both and "이미 반영됨" in both


def test_다른_의견이_맡은_자리는_가로채지_않는다(make, src):  # noqa: F811
    first = Play(read_docx(src)).plays
    mine = first[COUNT][0]["edits"][0]  # 1번이 맡은 "이용자 120명"
    steal = {**NOTHING_LEFT, "changes": [{"what": "분석 인원", "old": "120명", "new": "113명"}], "edits": [{**mine, "new": "113", "sources": [{**mine["sources"][0], "value": "113"}]}]}
    says = {"kind": "missed", "block_id": mine["block_id"], "quote": "이용자 120명", "why": "초록의 인원이 새 인원과 다릅니다.", "should": ""}
    flow, team, _ = make(f"{COUNT}\n{AGAIN}", Critic(), **{AGAIN: [first[AGAIN][0], steal, NOTHING_LEFT]})
    team.reviewer.turns = [[says], [says]]
    flow.recount(team, "o2", fresh(flow, "o2"))
    r = flow.items["o2"].result
    sent = [c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit"]
    assert "1번 의견이 맡은 자리" in sent[0] and sent[-1] == "통과" and len(sent) == 2  # 검토자의 같은 지적도 받아들이지 않아 다시 풀지 않는다
    assert mine["block_id"] not in {e.block_id for e in r.submission.edits} and r.doubts == []
    assert any("다른 의견이 맡은 자리다" in x and "(1번 의견)" in x for x in team.solver.asked) and any("다른 의견이 맡은 자리다" in x for x in team.reviewer.asked)


def test_설명만_옛값이면_막지_않고_남은_일에_적는다(make, src, tmp_path, monkeypatch):  # noqa: F811
    first = Play(read_docx(src)).plays[COUNT][0]
    right = {**first, "reason": "표에는 113명입니다.", "changes": [{"what": "분석 인원", "old": "120명", "new": "113명", "is_count": True}], "edits": [{**e, "new": "113" if e["old"].isdigit() else "백십삼", "sources": [{**e["sources"][0], "value": "113"}]} for e in first["edits"]]}
    flow, team, _ = make(f"{COUNT}\n{AGAIN}", **{COUNT: [first, right]})
    flow.recount(team, "o2", fresh(flow, "o2"))
    real = F.recheck

    def told(ctx, result):
        got = real(ctx, result)
        got.issues.append(Issue("told_number", "reason에 쓴 118은(는) 다른 의견에서 이미 바뀐 옛값입니다."))
        return got

    monkeypatch.setattr(F, "recheck", told)
    done = flow.finish(tmp_path / "out", versions(flow))
    assert done.edits and "이 의견의 설명에는" in "".join(p.text for p in docx.Document(str(done.report)).element.body.iter() if p.tag.endswith("}t") and p.text)


def test_고른_근거도_이어하기_파일에_남는다(make, tmp_path):
    play = {**Play(make(MEAN)[0].doc).mean("3.84"), "ways": ["평균을 적습니다.", "표 번호를 적습니다."], "basis": {"kind": "feedback", "value": MEAN[:12]}}
    flow, _, _ = make(MEAN, **{MEAN: [play]})
    assert status(flow) == {"o1": "fix"}
    flow.save(tmp_path / "이어하기.doejipi")
    kept = Flow.load(tmp_path / "이어하기.doejipi", tmp_path / "새원고.docx").items["o1"].result.submission
    assert kept.ways == play["ways"] and (kept.basis.kind, kept.basis.value) == ("feedback", MEAN[:12])


def cells(path):
    return [c.text + "\n" for t in docx.Document(str(path)).tables for row in t.rows for c in row.cells]
