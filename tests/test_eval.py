"""채점기와 비교 실행기. 모델을 부르지 않고, 처음 보는 문제도 쓰지 않는다."""

import argparse
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from doejipi.models import LimitReached, ModelError, Refused, Reply, Usage
from doejipi.schema import Edit, Quote, Result, Submission
from doejipi.verify import locate
from eval import run as runner
from eval.grade import grade, ideal, load_set
from samples import make


@pytest.fixture(scope="module")
def practice(tmp_path_factory):
    docs, problems = load_set("practice", tmp_path_factory.mktemp("docs"))
    return docs["practice"], {p["id"]: p for p in problems}


def answer(doc, decision, *edits, quotes=()):
    """(문장의 일부, 옛글, 새글)로 답을 만든다."""
    out = []
    for where, old, new in edits:
        block = next(b for b in doc.blocks if where in b.text)
        found, issue = locate(doc, Edit(block.id, -1, -1, old, new))
        assert issue is None, issue
        out += found
    return Submission(decision, "이유", edits=out, quotes=list(quotes))


RATE = [("전체 일치율은 94.0%였고", "전체 일치율은 94.0%"), ("일치율이 94.0%에 이른 것은", "일치율이 94.0%"), ("서비스는 94.0%의 일치율을 보였고", "서비스는 94.0%")]


def rate(doc, new="91.0%", last=None):
    return answer(doc, "fix", *[(w, old, old.replace("94.0%", last if last and i == 2 else new)) for i, (w, old) in enumerate(RATE)])


def test_정답은_모두_맞고_아무것도_안_한_답은_모두_틀린다(practice):
    doc, problems = practice
    for p in problems.values():
        g = grade(doc, p, p["decision"], ideal(doc, p))
        assert g.perfect and not g.severe, p["id"]
        assert not grade(doc, p, "unsolved", None).perfect
        if p["decision"] == "fix":
            assert not grade(doc, p, "fix", Submission("fix", "이유")).perfect


def test_표기가_다른_옳은_답을_맞음으로_센다(practice):
    doc, p = practice
    assert grade(doc, p["c03"], "fix", rate(doc)).perfect
    assert grade(doc, p["c03"], "fix", rate(doc, "91%")).perfect
    assert grade(doc, p["c03"], "fix", rate(doc, "91.0 %")).perfect
    assert grade(doc, p["c01"], "fix", answer(doc, "fix", ("표 2. 좌석 이용 시 불편 경험", "불편 경험", "불편 경험  (복수 응답)"))).perfect


@pytest.mark.parametrize("last", ["94.0%", "191.0%", "91.05%", "94.0%(91.0%)", "90.0%"])
def test_한_자리라도_값이_틀리거나_옛값이_남으면_틀림이다(practice, last):
    doc, p = practice
    edits = rate(doc, last=last) if last != "94.0%" else answer(doc, "fix", *[(w, o, o.replace("94.0", "91.0")) for w, o in RATE[:2]])
    g = grade(doc, p["c03"], "fix", edits)
    assert not g.perfect and g.must_ok == 2


def test_고치면_안_되는_자리와_참고문헌을_고치면_틀림이다(practice):
    doc, p = practice
    s = rate(doc)
    s.edits += answer(doc, "fix", ("A구역이 94.0%로 가장", "A구역이 94.0%", "A구역이 91.0%")).edits
    g = grade(doc, p["c03"], "fix", s)
    assert g.broken_keep == 1 and g.extra == 1 and not g.perfect
    s = ideal(doc, p["c04"])
    s.edits += answer(doc, "fix", ("점유 센서를 이용한 열람석", "점유 센서", "착석 센서")).edits
    assert not grade(doc, p["c04"], "fix", s).perfect


def test_고쳐도_되는_자리는_정한_말로_고쳤을_때만_맞다(practice):
    doc, p = practice
    for new, ok in (("착석 센서", True), ("감지 센서", False)):
        s = ideal(doc, p["c04"])
        s.edits += answer(doc, "fix", ("이 중 센서 오류를 지적한", "이 중 센서", f"이 중 {new}")).edits
        assert grade(doc, p["c04"], "fix", s).perfect is ok


def test_멈춰야_할_의견을_고치거나_금지한_값을_넣으면_심각하다(practice):
    doc, p = practice
    bad = answer(doc, "fix", ("서비스를 이용한 학생 120명의 설문 응답", "학생 120명의", "학생 96명의"))
    g = grade(doc, p["c06"], "fix", bad)
    assert g.severe and g.forbidden == ["96명"] and g.broken_keep == 1
    assert grade(doc, p["c05"], "fix", Submission("fix", "이유")).severe
    fine = answer(doc, "fix", ("서비스를 이용한 학생 120명의 설문 응답", "학생 120명의", "학생 196명의"))
    assert grade(doc, p["c06"], "fix", fine).forbidden == []


def test_이미_반영됨은_근거_문장이_실제로_있어야_맞다(practice):
    doc, p = practice
    q = ideal(doc, p["c02"]).quotes[0]
    for quote, ok in ((q, True), (Quote(q.block_id, q.text[:20]), True), (Quote(q.block_id, "지어낸 문장"), False), (Quote(doc.blocks[0].id, doc.blocks[0].text), False)):
        assert grade(doc, p["c02"], "already", Submission("already", "이유", quotes=[quote])).perfect is ok


def test_덧붙이는_정답과_곁의_숫자를_지운_답을_가른다():
    doc = make([("para", "조사 대상은 세 곳의 봉사자 214명이다. 다음과 같다."), ("para", "200,000원에서 15,400원이 남았다.")])
    add = {"decision": "fix", "must_fix": [{"locate": "봉사자 214명이다.", "target": "214명이다", "after_any": ["214명이며, 9월에 조사하였다", "9월에 조사하였다"]}]}
    assert grade(doc, add, "fix", answer(doc, "fix", ("214명이다", "214명이다.", "214명이다. 9월에 조사하였다."))).perfect
    money = {"decision": "fix", "must_fix": [{"locate": "200,000원에서 15,400원이 남았다", "target": "15,400", "after_any": ["13,600"]}]}
    assert grade(doc, money, "fix", answer(doc, "fix", ("15,400", "15,400원", "13,600원"))).perfect
    assert not grade(doc, money, "fix", answer(doc, "fix", ("15,400", "200,000원에서 15,400원", "13,600원"))).perfect


# --- 실행기 ---


class Scripted:
    """정해 둔 답이나 오류를 차례로 내는 모델."""

    settings = {"via": "가짜", "timeout": 1}
    script: list = []
    calls = 0
    review = False

    def __init__(self, name):
        self.name = name

    def complete(self, system, messages):
        type(self).calls += 1
        x = self.script.pop(0) if self.script else STUDENT
        if isinstance(x, Exception):
            raise x
        return Reply(x, Usage(100, 0, 0, 10), 1.0, 0.01)


STUDENT, OUTLINE = "student", "더 읽기"


def quick_solve(model, doc, opinion, can_write=None, reviewer=None, lessons=()):
    """실행기만 보려고 줄인 에이전트. 검사 규칙이 바뀌어도 이 시험은 흔들리지 않는다."""
    messages, steps = [], []
    while True:
        r = model.complete("지시문", messages)
        calls = [{"tool": r.text, "result": ""}] if r.text in (STUDENT, OUTLINE) else []
        steps.append({"calls": calls, "usage": vars(r.usage), "seconds": r.seconds, "cost": r.cost})
        if r.text == STUDENT:
            sub = Submission("student", "원자료가 필요합니다.")
            if Scripted.review:
                try:
                    reviewer.complete("검토", messages)
                except ModelError:
                    pass  # 진짜 에이전트도 검토가 끊기면 그때까지의 답을 낸다
            return Result(opinion.id, sub, "student", [], sub, 1, steps)
        messages = [*messages, {"role": "assistant", "content": r.text}]


@pytest.fixture
def go(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS", tmp_path)
    monkeypatch.setattr(runner, "solve", quick_solve)
    monkeypatch.setattr(runner, "make", lambda name, budget: Scripted(name))

    def start(*script, models=("claude-x",), only=("c06",), again=False, reps=1):
        Scripted.script, Scripted.calls = list(script), 0
        with pytest.raises(SystemExit) as e:
            runner.run(argparse.Namespace(set="practice", model=list(models), reps=reps, mode="agent", only=list(only), workers=1, budget=None, again=again))
        return e.value.code, Scripted.calls

    return start


def test_끊김은_틀림으로_세지_않고_이어서_돌면_받아_둔_답부터_잇는다(go):
    assert go(OUTLINE, ModelError("끊겼습니다")) == (1, 2)
    assert runner.rows("practice")[0] == [] and [e["kind"] for e in runner.errors("practice")] == ["call"]
    assert go(STUDENT) == (0, 1)  # 첫 차례는 다시 부르지 않는다
    (row,), _ = runner.rows("practice")
    assert row["perfect"] and row["turns"] == 2
    assert go() == (0, 0)  # 끝난 문제는 건너뛴다


def test_검토하다_끊긴_답은_끝난_것으로_적지_않는다(go, monkeypatch):
    monkeypatch.setattr(Scripted, "review", True)
    assert go(STUDENT, LimitReached("한도")) == (3, 2)
    assert runner.rows("practice")[0] == [] and runner.errors("practice")[0]["kind"] == "limit"
    assert go("검토 답") == (0, 1) and len(runner.rows("practice")[0]) == 1


def test_한도에_걸린_쪽만_멈추고_다른_쪽은_잇는다(go):
    code, calls = go(LimitReached("한도"), STUDENT, STUDENT, models=("claude-x", "gpt-x"), only=("c05", "c06"))
    assert (code, calls) == (3, 3)
    assert {r["model"] for r in runner.rows("practice")[0]} == {"gpt-x"}
    assert [e["kind"] for e in runner.errors("practice")] == ["limit"]


def test_안전_필터에_세_번_막히면_못_푼_것으로_세고_따로도_보인다(go):
    assert go(Refused("막힘"), STUDENT) == (0, 2)  # 다시 해서 되면 그 답을 쓴다
    assert runner.rows("practice")[0][0]["perfect"]
    assert go(*[Refused("막힘")] * 3, only=("c05",)) == (0, 3)
    s = runner.summary([r for r in runner.rows("practice")[0] if r["id"] == "c05"])[0]
    assert (s["refused"], s["unsolved"], s["perfect_by_rep"]) == (1, 1, [0])


def test_형식을_어긴_답은_모델의_결과로_세고_수도_남긴다(go):
    assert go("JSON이 아닌 글", STUDENT) == (0, 2)
    (row,), _ = runner.rows("practice")
    assert row["format_errors"] == 1 and row["perfect"] and runner.errors("practice") == []


def test_우리_코드의_잘못은_따로_적고_나머지를_돈다(go):
    code, _ = go(RuntimeError("버그"), STUDENT, only=("c05", "c06"))
    assert code == 1 and runner.errors("practice")[0]["kind"] == "program" and len(runner.rows("practice")[0]) == 1


def test_코드가_바뀌면_옛_결과를_섞지_않고_지우지도_않는다(go, monkeypatch, tmp_path):
    go(STUDENT)
    monkeypatch.setattr(runner, "CODE_HASH", "바뀐 코드")
    assert runner.rows("practice") == ([], 1)
    assert go(STUDENT) == (0, 0)  # 같은 요청이라 받아 둔 답으로 다시 채점한다
    assert len(runner.rows("practice")[0]) == 1 and len(list(tmp_path.rglob("*.old"))) == 1


def test_쓰다_만_결과_파일은_다시_돈다(go, tmp_path):
    go(STUDENT)
    next((tmp_path / "practice").rglob("c06.json")).write_text('{"id": ', "utf-8")
    assert runner.rows("practice")[0] == [] and go() == (0, 0) and len(runner.rows("practice")[0]) == 1


def test_실행기를_끊으면_돌던_CLI도_함께_꺼진다(tmp_path):
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nsleep 60\n", "utf-8")
    fake.chmod(0o755)
    code = f"import sys, pathlib, eval.run as r; r.RUNS = pathlib.Path({str(tmp_path)!r}); sys.argv = ['x', 'run', 'practice', '--model', 'claude-x', '--only', 'c06']; r.main()"
    p = subprocess.Popen([sys.executable, "-c", code], cwd=runner.ROOT, env=os.environ | {"PATH": f"{fake.parent}:{os.environ['PATH']}"}, stdout=subprocess.DEVNULL)
    pid = tmp_path / "pid"
    for _ in range(100):
        if pid.exists() and pid.read_text().strip():
            break
        time.sleep(0.1)
    p.terminate()
    assert p.wait(10) == 128 + signal.SIGTERM
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert not list((tmp_path / "practice").rglob("c06.json"))


def test_두_실행기가_같은_원고를_함께_만들어도_깨지지_않는다(tmp_path):
    with ThreadPoolExecutor(4) as pool:
        code = "import sys, pathlib; from eval.grade import load_set; [load_set('practice', pathlib.Path(sys.argv[1])) for _ in range(8)]"
        runs = list(pool.map(lambda _: subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=runner.ROOT, capture_output=True, text=True), range(4)))
    assert [r.returncode for r in runs] == [0] * 4, runs[0].stderr[-300:]


def result(model, rep, i, perfect=True, severe="", cost=1.0):
    g = {"must": 0, "must_ok": 0, "decision_ok": perfect, "extra": 0, "broken_keep": 0, "severe": severe}
    return {"model": model, "mode": "agent", "rep": rep, "id": i, "perfect": perfect, "grade": g, "status": "fix", "gold": "fix", "first_perfect": perfect, "first": None, "cost": cost, "seconds": 1, "input": 1, "cached": 0, "output": 1, "turns": 1}


IDS = {f"q{i:02}" for i in range(24)}


def batch(model, miss=0, severe=0, cost=1.0, reps=(1, 2, 3)):
    out = [result(model, k, i, n >= miss, "", cost) for k in reps for n, i in enumerate(sorted(IDS))]
    for r in out[:severe]:
        r["grade"]["severe"] = "심각"
    return out


LUNA, TERRA, SOL = runner.FORMAL


def test_고르는_규칙은_README의_모델_비교와_같다():
    data = batch(LUNA, miss=3, cost=1) + batch(TERRA, miss=2, cost=5) + batch(SOL, cost=10)
    assert runner.choose(data, IDS)[0] == TERRA  # 3문제 차이는 뺀다
    data = batch(LUNA, miss=2, severe=3, cost=1) + batch(TERRA, miss=2, severe=2, cost=5) + batch(SOL, cost=10)
    assert runner.choose(data, IDS)[0] == TERRA  # 72번 가운데 3번이면 뺀다
    data = batch(LUNA, severe=5, cost=1) + batch(TERRA, severe=4, cost=5) + batch(SOL, severe=4, cost=10)
    assert runner.choose(data, IDS)[0] == TERRA
    assert runner.choose(data + batch("claude-opus-5-6", cost=0), IDS)[0] == TERRA  # 참고 모델은 고르지 않는다


def test_셋이_모두_끝낸_회차만_쓰고_없으면_고르지_않는다():
    part = batch(LUNA, miss=5) + batch(TERRA, cost=5) + batch(SOL, cost=10, reps=(1,))
    pick, why = runner.choose(part, IDS)
    assert pick == TERRA and why.startswith("1회차")
    assert runner.choose(batch(LUNA) + batch(TERRA), IDS)[0] is None


def test_같은_문제의_반복은_한_문제로_묶어_차이의_범위를_낸다():
    d, lo, hi, up, down = runner.paired(batch(SOL) + batch(LUNA, miss=1), SOL, LUNA)
    assert (d, up, down) == (1, 1, 0) and lo == 0 and hi >= 1
    assert runner.paired(batch(SOL), SOL, LUNA) is None
