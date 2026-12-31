"""스스로 나아지는 고리. 가짜로 풀고, 처음 보는 문제는 쓰지 않는다."""

import json

import pytest
from samples import make as paper

from doejipi import lessons
from doejipi.lessons import make as lesson
from doejipi.models import LimitReached, ModelError
from doejipi.schema import Result, Submission, Todo
from eval import grade as grading
from eval import improve as loop
from eval.improve import Bench, Item, Refused, Unfinished, chance, failures, judge, refuse_heldout, split
from test_agent import Fake

GOOD = "다시 계산이 필요한 의견은 멈추고 할 일로 남긴다"
BAD = "의견이 짧으면 바로 고치는 쪽을 먼저 고른다"
MORE = "표의 값을 맞출 때는 합계와 비율도 함께 확인한다"
QUIET = {"say": lambda _: None}


def items(n=4, papers=("a", "b")):
    out = []
    for d in papers:
        doc = paper([("heading", "1. 방법"), ("para", f"{d} 원고의 응답자를 분석하였다.")])
        out += [Item(f"s/{d}{k}", "s", {"id": f"{d}{k}", "doc": d, "feedback": f"{d}{k} 의견을 다시 셈하세요", "decision": "student", "why": "원자료가 없다"}, doc) for k in range(n)]
    return out


class World:
    """교훈에 따라 맞히는 문제가 정해진 세상. 어떤 교훈으로 무엇을 풀었는지 적는다."""

    def __init__(self, right):
        self.right, self.calls, self.stop_at = right, [], None

    def solve(self, model, doc, opinion, learned, can_write, reviewer):
        pid, texts = opinion.text.split()[0], tuple(x.text for x in learned)
        if self.stop_at is not None and len(self.calls) >= self.stop_at:
            raise LimitReached("한도")
        self.calls.append((pid, texts))
        status = self.right(pid, texts)
        steps = [{"calls": [{"tool": "submit", "result": "검사에서 걸렸습니다.\n- 출처를 적지 않았습니다."}, {"tool": "submit", "result": "통과"}]}]
        return Result("o1", Submission("student", "멈춥니다.", todos=[Todo("다시 셈하기")]), status, steps=steps, attempts=2)


def says(*texts):
    return Fake(*[{"why": "이유", "general": bool(t), "lesson": t or ""} for t in texts])


@pytest.fixture
def go(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "WORK", tmp_path / "runs")
    monkeypatch.setattr(loop, "write_probe", lambda src, doc: None)
    target, history = tmp_path / "lessons.json", tmp_path / "history.json"
    lessons.save([], target)

    def start(world, teacher, rounds=1, reps=1, min_gain=1.0, code="c", data=None, **more):
        bench = Bench("fake", reps, code, 1, None, world.solve, lambda name: Fake("x"))
        run = loop.improve(data or items(), bench, teacher, rounds=rounds, min_gain=min_gain, max_drop=0.0, seed=1, history=history, target=target, **{**QUIET, **more})
        return run, [x.text for x in lessons.load(target)]

    start.target, start.history = target, history
    return start


def sides(data=None):
    learn, check = split(data or items(), 1)
    return {x.problem["id"] for x in learn}, {x.problem["id"] for x in check}


def world(learn_after="student", check_after="student", learn_before="already", check_before="student", key=GOOD):
    learn, _ = sides()
    return World(lambda pid, texts: (learn_after if key in texts else learn_before) if pid in learn else (check_after if key in texts else check_before))


def test_나아진_교훈은_넣고_점수와_함께_남긴다(go):
    run, now = go(world(), says(GOOD))
    assert now == [GOOD]
    r = json.loads(go.history.read_text("utf-8"))["runs"][0]["rounds"][0]
    assert (r["verdict"], r["lesson"]["text"], r["lesson"]["origin"]) == ("accepted", GOOD, "practice")
    assert r["before"]["learn"] == {"perfect": 0, "problems": 4, "severe": 0} and r["after"]["learn"]["perfect"] == 4 == r["after"]["check"]["perfect"]
    assert run["chance"]["any"] >= run["chance"]["one"] >= 0


@pytest.mark.parametrize(
    "change, why",
    [
        (dict(learn_after="already"), "못 미칩니다"),
        (dict(check_after="already"), "나빠졌습니다"),
        (dict(check_after="fix"), "확인하는 쪽의 심각한 오류"),
        (dict(learn_after="fix"), "배우는 쪽의 심각한 오류"),
    ],
)
def test_하나라도_어긋나면_버리고_까닭과_점수를_남긴다(go, change, why):
    run, now = go(world(**change, key=BAD), says(BAD))
    r = run["rounds"][0]
    assert now == [] and r["verdict"] == "rejected" and why in r["why"] and r["after"]["check"]["problems"] == 4


def test_받아들이는_경계():
    def s(learn, check, severe=(0, 0)):
        return {"learn": {"perfect": learn, "severe": severe[0]}, "check": {"perfect": check, "severe": severe[1]}}

    old = s(5, 5, (1, 1))
    assert judge(old, s(6, 5, (1, 1)), 1, 0)[0] and judge(old, s(6, 9), 1, 0)[0]
    assert not judge(old, s(5.6667, 5), 1, 0)[0] and not judge(old, s(6, 4.6667), 1, 0)[0]
    assert judge(old, s(6, 4.6667), 1, 0.3333)[0] and judge(s(5, 5), s(5.6667, 5), 0.6667, 0)[0]
    assert not judge(old, s(9, 9, (0, 2)), 1, 0)[0]  # 한쪽이 줄어도 다른 쪽이 늘면 버린다


def test_버린_교훈은_다시_시험하지_않고_만드는_쪽에_알린다(go):
    learn, _ = sides()
    w = World(lambda pid, texts: "student" if pid not in learn or GOOD in texts else "already")
    teacher = says(BAD, BAD, GOOD)
    run, now = go(w, teacher, rounds=2)
    assert [r["verdict"] for r in run["rounds"]] == ["rejected", "accepted"] and now == [GOOD]
    assert BAD in teacher.seen[1][0]["content"] and "이미 있거나 버린" in teacher.seen[2][-1]["content"]


def test_교훈을_만드는_쪽은_확인하는_쪽의_문제를_보지_못한다(go):
    teacher = says(BAD, MORE, GOOD)
    go(world(check_before="already"), teacher, rounds=3)
    told = json.dumps(teacher.seen, ensure_ascii=False)
    learn, check = sides()
    assert all(f"{i} 의견" in told for i in learn) and not any(f"{i} 의견" in told for i in check)
    assert "확인하는 쪽" not in told and "출처를 적지 않았습니다" in told


def test_원고나_정답의_말이_든_교훈은_시험하기_전에_버린다(go):
    data = items()
    data[0].problem["must_fix"] = [{"target": "지속의향", "after_any": ["지속의도"]}]
    learn, _ = split(data, 1)
    shown = [(learn[0], {"status": "fix", "reason": "x", "perfect": True, "caught": [], "grade": {}})]
    for bad in ("원고의 응답자를 분석하였다는 말은 둔다", "의견을 다시 셈하세요라고 하면 멈춘다", "인원 백이십 명은 고치지 않는다"):
        assert loop.candidate(says(bad), learn, shown, [], []) is None
    both = [x for x in data if x.paper == data[0].paper]
    assert loop.candidate(says("지속의도라는 용어로 통일한다"), both, shown, [], []) is None


@pytest.mark.parametrize("stop_at", [0, 3, 8, 11, 15])
def test_어디서_끊겨도_이어서_돌고_푼_문제는_다시_풀지_않는다(go, stop_at):
    w, teacher = world(), says(GOOD)
    w.stop_at = stop_at
    with pytest.raises(Unfinished) as e:
        go(w, teacher)
    assert e.value.code == 3 and lessons.load(go.target) == []
    w.stop_at = None
    run, now = go(w, teacher)
    assert now == [GOOD] and len(w.calls) == 16 == len(set(w.calls)) and len(teacher.seen) == 1
    assert len(json.loads(go.history.read_text("utf-8"))["runs"]) == 1


def test_기록만_남기고_꺼져도_교훈을_마저_쓴다(go):
    w = world()
    go(w, says(GOOD))
    lessons.save([], go.target)
    calls = len(w.calls)
    assert go(w, says(GOOD))[1] == [GOOD] and len(w.calls) == calls


def test_끝난_고리는_바퀴를_늘리면_이어_돌고_사람이_고친_교훈은_덮어쓰지_않는다(go):
    w = world(key=GOOD)
    go(w, says(BAD))
    run, now = go(w, says(GOOD), rounds=2)
    assert [r["verdict"] for r in run["rounds"]] == ["rejected", "accepted"] and now == [GOOD]
    lessons.save([lesson(MORE, "practice")], go.target)
    with pytest.raises(Refused):
        go(w, says(GOOD), rounds=3)
    assert [x.text for x in lessons.load(go.target)] == [MORE]


def test_코드가_바뀌면_새로_재고_전_기록은_남긴다(go):
    w = world()
    go(w, says(BAD))
    before = len(w.calls)
    go(w, says(BAD), code="d")
    assert len(w.calls) == before * 2 and len(json.loads(go.history.read_text("utf-8"))["runs"]) == 2


def test_나아질_자리가_없거나_만들_교훈이_없으면_멈춘다(go):
    teacher = says(GOOD)
    run, _ = go(world(learn_before="student"), teacher)
    assert run["rounds"] == [] and teacher.seen == [] and "나아질 자리" in run["end"]
    run, _ = go(world(), says(None), rounds=3, code="d")
    assert [r["verdict"] for r in run["rounds"]] == ["none"]


def test_덜_잰_점수로_정하지_않는다(go):
    class Flaky(World):
        def solve(self, *a):
            if len(self.calls) == 12:
                self.calls.append(None)
                raise ModelError("끊김")
            return super().solve(*a)

    w = Flaky(world().right)
    with pytest.raises(Unfinished) as e:
        go(w, says(GOOD))
    assert e.value.code == 1 and lessons.load(go.target) == []
    assert go(w, says(GOOD))[1] == [GOOD]


@pytest.mark.parametrize("name", ["heldout", "heldout2", "HELDOUT", "held-out", "my_held_out", "ｈｅｌｄｏｕｔ", "practice/../heldout"])
def test_처음_보는_문제집은_읽기_전에_거절한다(name, monkeypatch):
    monkeypatch.setattr(grading, "load_set", lambda *a: pytest.fail("읽으면 안 된다"))
    with pytest.raises(Refused):
        loop.load_items(["practice", name])


def test_다른_이름으로_이어_둔_처음_보는_문제집도_거절한다(tmp_path, monkeypatch):
    (tmp_path / "heldout").mkdir()
    (tmp_path / "easy").symlink_to(tmp_path / "heldout")
    monkeypatch.setattr(grading, "SETS", tmp_path)
    with pytest.raises(Refused):
        refuse_heldout("easy")


def test_원고째로_나누고_원고가_하나면_판단을_고르게_나눈다():
    learn, check = split(items(papers=("a", "b", "c")), 3)
    assert not {x.paper for x in learn} & {x.paper for x in check} and len(learn) + len(check) == 12
    one = items(8, papers=("a",))
    for x in one[:4]:
        x.problem["decision"] = "fix"
    learn, check = split(one, 1)
    assert sorted(x.problem["decision"] for x in learn) == sorted(x.problem["decision"] for x in check)
    with pytest.raises(Refused):
        split(one[:1], 1)


def test_틀린_것을_먼저_보이고_바퀴마다_다른_기록을_보인다():
    data = items(9, papers=("a",))
    rows = [{"id": x.id, "rep": 1, "perfect": k == 0, "severe": "", "caught": ["x"]} for k, x in enumerate(data)]
    first, second = failures(data, rows, 0), failures(data, rows, 1)
    assert len(first) == 6 and all(not r["perfect"] for _, r in first)
    assert {x.id for x, _ in first + second} >= {x.id for x in data[1:]}


def test_우연히_통과할_확률은_폭과_반복을_늘리면_준다():
    base = dict(learn=[0.7] * 12, check=[0.7] * 12, rounds=4, max_drop=0.0)
    loose, strict, more = chance(reps=1, min_gain=1, **base), chance(reps=1, min_gain=3, **base), chance(reps=5, min_gain=1, **base)
    assert loose[0] > strict[0] and loose[0] > more[0] and loose[1] > loose[0]
    assert chance([1.0] * 5, [1.0] * 5, 2, 3, 1, 0) == (0.0, 0.0)


@pytest.mark.parametrize("bad", [dict(min_gain=0), dict(reps=0), dict(rounds=-1)])
def test_폭이_없는_조건은_거절한다(go, bad):
    with pytest.raises(Refused):
        go(world(), says(GOOD), **bad)


def test_검토를_받고_지적은_교훈의_재료가_되며_끊긴_검토는_세지_않는다(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "WORK", tmp_path)
    x = loop.load_items(["practice"])[-1]
    stop = {"calls": [{"tool": "submit", "args": {"decision": "student", "reason": "원자료가 필요합니다.", "reanalysis": True, "todos": [{"text": "다시 분석하세요."}]}}]}

    class Down:
        name = "down"

        def complete(self, system, messages):
            raise LimitReached("한도")

    bench = Bench("fake", 1, "c", 1, "down", make=lambda name: Down() if name == "down" else Fake(stop))
    with pytest.raises(Unfinished) as e:
        bench.run([x], [])
    assert e.value.code == 3 and not list((tmp_path / "improve").rglob("*.json"))
    steps = [{"by": "reviewer", "calls": [{"tool": "submit", "result": "읽음"}], "objections": [{"why": "표를 빠뜨렸습니다."}]}]
    assert loop.caught(Result("o1", Submission("student", "x"), "student", steps=steps)) == ["검토: 표를 빠뜨렸습니다."]


def test_연습_문제와_실제_해결_에이전트로_끝까지_돈다(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "WORK", tmp_path)
    stop = {"calls": [{"tool": "submit", "args": {"decision": "student", "reason": "원자료가 필요합니다.", "reanalysis": True, "todos": [{"text": "다시 분석하세요."}]}}]}
    target = tmp_path / "lessons.json"
    lessons.save([], target)
    run = loop.improve(loop.load_items(["practice"]), Bench("fake", 1, "c", 2, make=lambda name: Fake(stop)), says(GOOD), rounds=1, min_gain=1, max_drop=0, seed=1, history=tmp_path / "h.json", target=target, **QUIET)
    assert run["baseline"]["learn"]["problems"] + run["baseline"]["check"]["problems"] == 6
    assert run["rounds"][0]["verdict"] == "rejected" and lessons.load(target) == []
