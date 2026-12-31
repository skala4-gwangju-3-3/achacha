"""스스로 나아지는 고리: 연습 문제에서 틀린 것으로 교훈을 하나씩 만들고, 시험을 통과한 것만 넣는다.

  uv run python -m eval.improve plan practice2 --model claude-opus-5-6
  uv run python -m eval.improve run practice2 --model claude-opus-5-6 --rounds 4 --reps 3 --min-gain 2
  uv run python -m eval.improve chance --learn 12 --check 12 --rounds 4 --reps 3

순서
1. 문제를 배우는 쪽과 확인하는 쪽으로 나눈다. 원고가 둘 이상이면 원고째로 나눈다.
2. 두 쪽을 지금 교훈으로 푼다.
3. 배우는 쪽에서 틀린 것, 검사에 걸린 것, 검토가 지적한 것만 모아 교훈 후보를 하나 만든다. 확인하는 쪽의 기록은 교훈을 만드는 모델에게 보이지 않는다.
4. 후보를 넣고 두 쪽을 다시 푼다.
5. 심각한 오류가 어느 쪽에서도 늘지 않고, 배우는 쪽이 --min-gain 이상 나아지고, 확인하는 쪽이 --max-drop 넘게 나빠지지 않을 때만 lessons.json에 넣는다.
6. 받은 것과 버린 것을 점수와 함께 lessons_history.json에 남긴다.

우연히 받아들일 가능성
모델의 답은 같은 문제에서도 매번 조금 다르다. 아무 효과가 없는 교훈도 운이 좋으면 통과한다.
chance 명령이 그 확률을 셈하고, run은 잰 값으로 셈한 확률을 history에 함께 적는다. 반복(--reps)을 늘리거나
받아들이는 폭(--min-gain)을 키우면 줄고, 바퀴(--rounds)를 늘리면 커진다. 받은 교훈의 점수는 좋게 나온 것을 고른
값이라 실제보다 높기 쉽다. 그래서 교훈의 효과는 처음 보는 문제로 따로 재야 하고, 그 문제집은 여기서 쓸 수 없다.

끊기면 같은 명령을 다시 친다. 푼 문제와 받은 답은 저장해 두어 다시 부르지 않는다. 코드나 문제가 바뀌면 처음부터 새로 잰다.
모델은 구독 CLI로만 부른다. 끝날 때의 값: 0 끝남, 1 재지 못한 문제가 있음, 3 한도나 로그인 때문에 멈춤.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import random
import re
import sys
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from doejipi import agent, lessons
from doejipi.lessons import MAX_LESSONS, Lesson
from doejipi.models import ClaudeCLI, CodexCLI, Message, Model, ModelError, Recorded, Reply
from doejipi.pipeline import write_probe
from doejipi.schema import UNSOLVED, Document, Opinion, Result

from . import grade as grading

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "runs"
HISTORY = Path(__file__).with_name("lessons_history.json")
NOT_SOLVING = {"server.py", "__main__.py", "report.py"}  # 문제를 푸는 데 쓰지 않는 파일
SHOWN = 6  # 한 번에 보여 줄 틀린 기록의 수

Solve = Callable[[Model, Document, Opinion, list[Lesson], Any, Model | None], Result]


class Refused(SystemExit):
    """쓰면 안 되는 문제집이거나 돌릴 수 없는 조건."""


class Unfinished(RuntimeError):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


# --- 문제 ---


@dataclass(frozen=True)
class Item:
    id: str  # "practice2/p01"
    set: str
    problem: dict[str, Any]
    doc: Document

    @property
    def paper(self) -> str:
        return f"{self.set}/{self.problem['doc']}"


def refuse_heldout(name: str) -> None:
    """처음 보는 문제집은 읽기 전에 거절한다. 다른 이름으로 이어 둔 것도 본다."""
    folder = grading.SETS / name
    paths = [name, *(str(p.resolve()) for p in (folder, folder / "problems.json", folder / "docs"))]
    for p in paths:
        if "heldout" in re.sub(r"[^a-z]", "", unicodedata.normalize("NFKC", p).casefold()):
            raise Refused(f"「{name}」은 처음 보는 문제집이라 교훈을 만드는 데 쓸 수 없습니다.")
    if not re.fullmatch(r"\w+", name):
        raise Refused(f"문제집 이름이 이상합니다: {name}")


def load_items(names: Sequence[str]) -> list[Item]:
    for name in names:
        refuse_heldout(name)
    out = []
    for name in dict.fromkeys(names):
        docs, problems = grading.load_set(name, WORK / "docs")
        out += [Item(f"{name}/{p['id']}", name, p, docs[p["doc"]]) for p in problems]
    return out


def split(items: Sequence[Item], seed: int) -> tuple[list[Item], list[Item]]:
    """배우는 쪽과 확인하는 쪽. 원고가 둘 이상이면 같은 원고가 양쪽에 있지 않게 하고, 하나면 판단의 종류를 고르게 나눈다."""
    pick, sides = random.Random(seed), ([], [])  # type: tuple[random.Random, tuple[list[Item], list[Item]]]
    papers: dict[str, list[Item]] = {}
    for x in items:
        papers.setdefault(x.paper, []).append(x)
    groups = list(papers.values())
    if len(groups) < 2:
        kinds: dict[str, list[Item]] = {}
        for x in items:
            kinds.setdefault(x.problem["decision"], []).append(x)
        groups = []
        for same in kinds.values():
            pick.shuffle(same)
            groups += [[x] for x in same]
    else:
        pick.shuffle(groups)
        groups.sort(key=len, reverse=True)
    for g in groups:
        min(sides, key=len).extend(g)
    if not sides[0] or not sides[1]:
        raise Refused("문제가 적어 배우는 쪽과 확인하는 쪽으로 나눌 수 없습니다.")
    return sides


# --- 풀고 재기 ---


def make(name: str) -> Model:
    """구독 CLI만 쓴다. 유료 API를 부르는 길은 두지 않는다."""
    return ClaudeCLI(name) if name.startswith("claude") else CodexCLI(name)


class Watched:
    """모델을 부르다 난 오류를 적어 둔다. solve는 중간에 끊겨도 그때까지의 답을 돌려주는데, 그 답은 점수로 세지 않는다."""

    def __init__(self, inner: Model):
        self.inner, self.name = inner, inner.name
        self.error: ModelError | None = None

    def complete(self, system: str, messages: list[Message]) -> Reply:
        try:
            return self.inner.complete(system, messages)
        except ModelError as e:
            self.error = e
            raise


def solve(model: Model, doc: Document, opinion: Opinion, learned: list[Lesson], can_write: Any, reviewer: Model | None) -> Result:
    return agent.solve(model, doc, opinion, can_write=can_write, lessons=learned, reviewer=reviewer)


def code_hash() -> str:
    files = sorted(p for p in (ROOT / "doejipi").glob("*.py") if p.name not in NOT_SOLVING)
    return hashlib.sha256(b"".join(p.read_bytes() for p in [*files, ROOT / "eval" / "grade.py", Path(__file__)])).hexdigest()


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def caught(result: Result) -> list[str]:
    """푸는 동안 코드 검사에 걸린 이유와 검토의 지적."""
    out = [str(c.get("result", "")) for s in result.steps if s.get("by") != "reviewer" for c in s.get("calls", []) if c.get("tool") == "submit" and "통과" != str(c.get("result", "")).strip()]
    out += [f"검토: {o['why']}" for s in result.steps for o in s.get("objections", [])]
    return [x[:400] for x in dict.fromkeys(out)]


@dataclass
class Bench:
    """한 모델로 문제를 풀고 채점한다. 같은 코드, 문제, 교훈, 회차면 저장한 결과를 쓴다."""

    name: str
    reps: int
    code: str
    workers: int = 2
    reviewer: str | None = None  # 검토할 모델. 없으면 검토 없이 푼다
    solve: Solve = solve
    make: Callable[[str], Model] = make

    def one(self, x: Item, learned: list[Lesson], rep: int) -> dict[str, Any]:
        inner = self.make(self.name)
        settings = {k: v for k, v in getattr(inner, "settings", {}).items() if k != "timeout"}
        texts = [t.text for t in learned]
        path = WORK / "improve" / self.name / f"{_digest(self.code, x.problem, [(b.id, b.text) for b in x.doc.blocks], settings, self.reviewer, texts, rep)}.json"
        row = _read(path)
        if row:
            return row
        tag = f"improve/{self.code[:12]}/{x.id}/{rep}/{_digest(settings, texts)}"
        model = Watched(Recorded(WORK / "replies" / self.name, inner, tag))
        reviewer = Watched(Recorded(WORK / "replies" / self.reviewer, self.make(self.reviewer), tag + "/검토")) if self.reviewer else None
        r = self.solve(model, x.doc, Opinion("o1", x.problem["feedback"]), learned, write_probe(WORK / "docs" / x.set / f"{x.problem['doc']}.docx", x.doc), reviewer)
        error = next((m.error for m in (model, reviewer) if m and m.error), None)
        if error and error.kind != "refused":
            raise error
        if error:  # 모델이 받지 않은 요청은 학생에게도 「풀지 못함」으로 보인다. 다시 불러도 같으므로 틀린 것으로 센다
            r = Result("o1", UNSOLVED, r.submission, attempts=r.attempts)
        g = grading.grade(x.doc, x.problem, r.status, r.submission)
        row = {"id": x.id, "rep": rep, "status": r.status, "perfect": g.perfect, "severe": g.severe, "grade": asdict(g), "reason": r.submission.reason, "attempts": r.attempts, "caught": caught(r), "lessons": texts}
        _write(path, row)
        return row

    def run(self, items: Sequence[Item], learned: list[Lesson]) -> list[dict[str, Any]]:
        """모두 재야 돌려준다. 덜 잰 점수로 교훈을 받거나 버리지 않는다."""
        stop: list[ModelError] = []
        failed: list[str] = []

        def work(job: tuple[int, Item]) -> dict[str, Any] | None:
            if stop:
                return None
            try:
                return self.one(job[1], learned, job[0])
            except ModelError as e:
                failed.append(f"{job[1].id} {e}")
                if e.kind in ("limit", "login"):
                    stop.append(e)
                return None

        with ThreadPoolExecutor(self.workers) as pool:
            rows = list(pool.map(work, [(k, x) for k in range(1, self.reps + 1) for x in items]))
        if None in rows:
            raise Unfinished(f"재지 못한 문제가 {rows.count(None)}개 있습니다. {failed[0] if failed else ''}", 3 if stop else 1)
        return [r for r in rows if r]


def score(rows: Sequence[dict[str, Any]], reps: int) -> dict[str, Any]:
    """perfect는 회차 평균으로 다 맞힌 문제 수, severe는 모든 회차의 심각한 오류 수."""
    return {"perfect": round(sum(r["perfect"] for r in rows) / reps, 4), "problems": len({r["id"] for r in rows}), "severe": sum(bool(r["severe"]) for r in rows)}


def judge(before: dict[str, Any], after: dict[str, Any], min_gain: float, max_drop: float) -> tuple[bool, str]:
    for side, name in (("learn", "배우는 쪽"), ("check", "확인하는 쪽")):
        if after[side]["severe"] > before[side]["severe"]:
            return False, f"{name}의 심각한 오류가 {before[side]['severe']}건에서 {after[side]['severe']}건으로 늘었습니다."
    gain, change = (round(after[s]["perfect"] - before[s]["perfect"], 4) for s in ("learn", "check"))
    if gain <= 0 or gain < round(min_gain, 4) - 1e-3:
        return False, f"배우는 쪽이 {gain:+.2f}문제로, 받아들이는 폭 {min_gain:.2f}에 못 미칩니다."
    if change < -max_drop - 1e-3:
        return False, f"확인하는 쪽이 {change:+.2f}문제로 나빠졌습니다."
    return True, f"배우는 쪽 {gain:+.2f}문제, 확인하는 쪽 {change:+.2f}문제입니다."


# --- 우연히 받아들일 가능성 ---


def chance(learn: Sequence[float], check: Sequence[float], reps: int, rounds: int, min_gain: float, max_drop: float, tries: int = 4000, seed: int = 1) -> tuple[float, float]:
    """아무 효과가 없는 교훈이 통과할 확률: (한 바퀴, 여러 바퀴 가운데 한 번이라도).

    문제마다 맞힐 확률이 정해져 있고 풀 때마다 서로 상관없이 맞거나 틀린다고 본다. 심각한 오류로 버리는 경우는
    세지 않으므로 실제보다 조금 크게 나온다. 앞 점수는 고리처럼 한 번만 재서 바퀴마다 다시 쓴다.
    """
    pick = random.Random(seed)

    def total(rates: Sequence[float]) -> float:
        return sum(pick.random() < p for p in rates for _ in range(reps)) / reps

    single = some = 0
    for _ in range(tries):
        a, b = total(learn), total(check)
        won = []
        for _ in range(rounds):
            gain, change = total(learn) - a, total(check) - b
            won.append(gain > 1e-9 and gain >= min_gain - 1e-3 and change >= -max_drop - 1e-3)
        single += won[0]
        some += any(won)
    return round(single / tries, 3), round(some / tries, 3)


def rates(rows: Sequence[dict[str, Any]], reps: int) -> list[float]:
    """문제마다 맞힐 확률. 적은 회차에서 모두 맞히거나 모두 틀려도 0이나 1로 보지 않는다."""
    right: dict[str, int] = {}
    for r in rows:
        right[r["id"]] = right.get(r["id"], 0) + bool(r["perfect"])
    return [(k + 0.5) / (reps + 1) for k in right.values()]


# --- 교훈 후보 ---

TEACH = f"""교수님 피드백을 원고에 반영하는 에이전트가 연습 문제에서 틀린 기록을 준다. 틀린 까닭을 찾아, 다음에 다른 원고에서 같은 잘못을 막을 한 문장 원칙을 하나만 쓴다.

- 여러 기록에 함께 나타나는 잘못을 먼저 고른다. 한 문제의 답을 알려 주는 말은 원칙이 아니다.
- 에이전트가 이미 아는 규칙을 되풀이하지 않는다. 무엇을 놓쳤고 무엇을 보면 되는지 적는다.
- 고칠 것을 멈추게 하거나 멈출 것을 고치게 만들 수 있는 넓은 말은 피한다.
- 이미 있는 교훈과 버린 교훈은 말만 바꿔 다시 내지 않는다.

{lessons.RULES}

{lessons.ANSWER}"""
_DECISION = lessons.DECISION


def failures(items: Sequence[Item], rows: Sequence[dict[str, Any]], turn: int) -> list[tuple[Item, dict[str, Any]]]:
    """틀린 것을 먼저, 그다음 맞았지만 검사나 검토에 걸린 것. 바퀴마다 시작을 옮겨 다른 기록도 보인다."""
    by: dict[str, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: (not r["severe"], r["perfect"], not r["caught"], r["rep"])):
        by.setdefault(r["id"], r)
    found = [(x, by[x.id]) for x in items if x.id in by]
    wrong = [f for f in found if not f[1]["perfect"]]
    shaky = [f for f in found if f[1]["perfect"] and f[1]["caught"]]
    at = turn * SHOWN % len(wrong) if len(wrong) > SHOWN else 0
    return (wrong[at:] + wrong[:at] + shaky)[:SHOWN]


def _record(n: int, x: Item, r: dict[str, Any]) -> str:
    g, p = r["grade"], x.problem
    lines = [f"<기록 {n}>", f"의견: {p['feedback']}", f"에이전트의 판단: {_DECISION.get(r['status'], '풀지 못함')} / 맞는 판단: {_DECISION[p['decision']]}", f"에이전트가 적은 이유: {r['reason']}", f"맞는 판단의 까닭: {p.get('why', '')}"]
    if not r["perfect"]:
        lines.append(f"채점: 고칠 자리 {g['must']}곳 가운데 {g['must_ok']}곳을 맞게 고침, 두어야 할 자리를 고친 것 {g['broken_keep']}곳, 요구하지 않은 자리를 고친 것 {g['extra']}곳{', 심각한 오류: ' + r['severe'] if r['severe'] else ''}")
    lines += [f"걸린 이유: {c}" for c in r["caught"][:3]]
    return "\n".join([*lines, f"</기록 {n}>"])


def _answers(p: dict[str, Any]) -> list[str]:
    spots = [*p.get("must_fix", []), *p.get("may_fix", []), *p.get("must_keep", [])]
    return [t for s in spots for t in (s["target"], *s.get("after_any", []))] + list(p.get("forbidden_new", []))


def candidate(model: Model, learn: Sequence[Item], shown: Sequence[tuple[Item, dict[str, Any]]], have: Sequence[Lesson], thrown: Sequence[str]) -> str | None:
    """배우는 쪽의 기록만 보고 교훈을 하나 만든다. 원고, 의견, 정답의 말이 섞이면 버린다."""
    old = [*(x.text for x in have), *thrown]
    docs = list({x.paper: x.doc for x in learn}.values())
    problems = [x.problem for x in learn]

    def refuse(text: str) -> str | None:
        if any(lessons.flat(text) == lessons.flat(o) for o in old):
            return "이미 있거나 버린 교훈입니다."
        why = lessons.problem(text) or next((w for d in docs if (w := lessons.problem(text, d))), None)
        return why or lessons.leaks(text, [t for p in problems for t in (p["feedback"], str(p.get("why", "")))], [t for p in problems for t in _answers(p)])

    parts = [_record(n, x, r) for n, (x, r) in enumerate(shown, 1)]
    parts += ["이미 있는 교훈:\n" + ("\n".join(f"- {x.text}" for x in have) or "- 없음"), "시험에서 버린 교훈:\n" + ("\n".join(f"- {t}" for t in thrown) or "- 없음")]
    return lessons.ask(model, TEACH, "\n\n".join(parts), refuse)


# --- 고리 ---


@contextmanager
def _alone(path: Path) -> Iterator[None]:
    """두 고리가 같은 교훈과 기록을 함께 쓰지 않게 한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("다른 고리가 돌고 있습니다. 끝난 뒤에 다시 돌려 주세요.") from None
        yield


def improve(items: Sequence[Item], bench: Bench, teacher: Model, *, rounds: int, min_gain: float, max_drop: float, seed: int, history: Path = HISTORY, target: Path | None = None, say: Callable[[str], None] = print) -> dict[str, Any]:
    """고리를 돌리고 이번 실행의 기록을 돌려준다. 같은 조건으로 다시 부르면 하던 데서 잇는다."""
    if min_gain <= 0 or max_drop < 0 or bench.reps < 1 or rounds < 0:
        raise Refused("받아들이는 폭은 0보다 크고, 나빠져도 되는 폭은 0 이상, 반복은 1 이상이어야 합니다.")
    target = target or lessons.FILE
    learn, check = split(items, seed)
    settings = {"model": bench.name, "reviewer": bench.reviewer, "teacher": teacher.name, "reps": bench.reps, "min_gain": min_gain, "max_drop": max_drop, "seed": seed, "learn": [x.id for x in learn], "check": [x.id for x in check]}
    key = _digest(settings, bench.code, [x.problem for x in items])
    log = _read(history) if history.exists() else {"runs": []}
    if log is None:
        raise Refused(f"{history.name}을 읽을 수 없습니다. 고친 뒤에 다시 돌려 주세요.")
    run = next((r for r in log["runs"] if r["key"] == key), None)
    if run is None:
        run = {"key": key, "started": time.strftime("%Y-%m-%d %H:%M"), "code": bench.code[:12], **settings, "start": [asdict(x) for x in lessons.load(target)], "baseline": None, "chance": None, "rounds": [], "end": ""}
        log["runs"].append(run)
    accepted = [Lesson(**r["lesson"]) for r in run["rounds"] if r["verdict"] == "accepted"]
    have = [*(Lesson(**x) for x in run["start"]), *accepted]
    now = lessons.load(target)
    if now != have:  # 기록까지만 하고 꺼졌으면 마저 쓴다. 그 밖에는 사람이 고친 것이다
        if not accepted or now != have[:-1]:
            raise Refused(f"{target.name}이 이 고리가 남긴 것과 다릅니다. 되돌리거나 --seed를 바꿔 새로 시작해 주세요.")
        lessons.save(have, target)

    def measure(learned: list[Lesson]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        a, b = bench.run(learn, learned), bench.run(check, learned)
        return {"learn": score(a, bench.reps), "check": score(b, bench.reps)}, a, b

    def note(end: str = "") -> None:
        assert run is not None
        run["end"] = end
        _write(history, log)

    note()
    before, a, b = measure(have)
    if run["baseline"] is None:
        one, some = chance(rates(a, bench.reps), rates(b, bench.reps), bench.reps, max(rounds, 1), min_gain, max_drop)
        run["baseline"], run["chance"] = before, {"one": one, "any": some, "rounds": max(rounds, 1)}
        note()
        say(f"처음 점수: {_line(before)}. 효과 없는 교훈이 한 바퀴에 통과할 확률은 약 {one:.0%}, {max(rounds, 1)}바퀴 가운데 한 번이라도 통과할 확률은 약 {some:.0%}")
    end = "정한 바퀴를 모두 돌았습니다."
    while True:
        last = run["rounds"][-1] if run["rounds"] else None
        if last is None or last["verdict"] != "pending":
            if last and last["verdict"] == "none" or len(run["rounds"]) >= rounds:
                end = "더 만들 교훈이 없습니다." if last and last["verdict"] == "none" else end
                break
            if len(have) >= MAX_LESSONS:
                end = f"교훈이 {MAX_LESSONS}개로 가득 찼습니다."
                break
            shown = failures(learn, a, len(run["rounds"]))
            if not shown or before["learn"]["problems"] - before["learn"]["perfect"] < min_gain - 1e-3:
                end = "배우는 쪽에 받아들이는 폭만큼 나아질 자리가 없습니다."
                break
            thrown = [r["lesson"]["text"] for r in run["rounds"] if r["verdict"] == "rejected"]
            text = candidate(teacher, learn, shown, have, thrown)
            last = {"n": len(run["rounds"]) + 1, "from": [x.id for x, _ in shown], "lesson": asdict(lessons.make(text, "practice")) if text else None, "verdict": "pending" if text else "none", "why": "" if text else "쓸 수 있는 원칙이 나오지 않았습니다.", "before": before, "after": None}
            run["rounds"].append(last)
            note()
            if not text:
                continue
        new = Lesson(**last["lesson"])
        after, a2, _ = measure([*have, new])
        ok, why = judge(before, after, min_gain, max_drop)
        last.update(after=after, verdict="accepted" if ok else "rejected", why=why)
        note()  # 기록을 먼저 남긴다. 여기서 꺼지면 다음에 lessons.json을 마저 쓴다
        say(f"{last['n']}바퀴 {'받음' if ok else '버림'}: {new.text} / {why}")
        if ok:
            have, before, a = [*have, new], after, a2
            lessons.save(have, target)
    note(end)
    say(f"끝: {end} 지금 교훈 {len(have)}개, {_line(before)}")
    return run


def _line(s: dict[str, Any]) -> str:
    return ", ".join(f"{name} {s[k]['perfect']:.2f}/{s[k]['problems']} (심각 {s[k]['severe']})" for k, name in (("learn", "배우는 쪽"), ("check", "확인하는 쪽")))


# --- 명령 ---


def _run(args: argparse.Namespace) -> None:
    for name in args.set:
        refuse_heldout(name)
    code = code_hash()
    with _alone(WORK / "improve" / "lock"):
        items = load_items(args.set)
        teacher = Recorded(WORK / "replies" / args.teacher, make(args.teacher), f"teach/{code[:12]}/{args.seed}")
        try:
            improve(items, Bench(args.model, args.reps, code, args.workers, args.reviewer), teacher, rounds=args.rounds, min_gain=args.min_gain, max_drop=args.max_drop, seed=args.seed)
        except (Unfinished, ModelError) as e:
            print(f"멈춤: {e}\n같은 명령을 다시 치면 이어서 돕니다.")
            sys.exit(e.code if isinstance(e, Unfinished) else 3 if e.kind in ("limit", "login") else 1)


def _plan(args: argparse.Namespace) -> None:
    learn, check = split(load_items(args.set), args.seed)
    for name, side in (("배우는 쪽", learn), ("확인하는 쪽", check)):
        kinds = {k: sum(x.problem["decision"] == d for x in side) for d, k in _DECISION.items()}
        print(f"{name} {len(side)}문제: 원고 {', '.join(sorted({x.paper for x in side}))} / {', '.join(f'{k} {n}' for k, n in kinds.items())}")
    print(f"많아야 {(len(learn) + len(check)) * args.reps * (1 + args.rounds)}번 풉니다(처음 한 번과 {args.rounds}바퀴, 문제마다 {args.reps}회).")


def _chance(args: argparse.Namespace) -> None:
    print("효과 없는 교훈이 통과할 확률. 모든 문제의 맞힐 확률이 같다고 가정한 값이며 잰 값이 아니다.")
    print(f"| 맞힐 확률 | 한 바퀴 | {args.rounds}바퀴 가운데 한 번이라도 |\n|---|---|---|")
    for p in (0.5, 0.7, 0.9):
        one, some = chance([p] * args.learn, [p] * args.check, args.reps, args.rounds, args.min_gain, args.max_drop)
        print(f"| {p:.0%} | {one:.1%} | {some:.1%} |")


def main() -> None:
    p = argparse.ArgumentParser(prog="eval.improve")
    sub = p.add_subparsers(required=True)
    for name, fn in (("run", _run), ("plan", _plan), ("chance", _chance)):
        q = sub.add_parser(name)
        q.set_defaults(fn=fn)
        q.add_argument("--rounds", type=int, default=4, help="교훈 후보를 만들어 시험하는 횟수")
        q.add_argument("--reps", type=int, default=3, help="문제마다 푸는 횟수")
        q.add_argument("--min-gain", type=float, default=2.0, help="배우는 쪽이 적어도 이만큼 나아져야 받는다(회차 평균 문제 수)")
        q.add_argument("--max-drop", type=float, default=0.0, help="확인하는 쪽이 이만큼까지 나빠져도 받는다(회차 평균 문제 수)")
        if name == "chance":
            q.add_argument("--learn", type=int, default=12)
            q.add_argument("--check", type=int, default=12)
            continue
        q.add_argument("set", nargs="+")
        q.add_argument("--model", required=True, help="문제를 푸는 모델")
        q.add_argument("--reviewer", help="검토할 모델. 적지 않으면 검토 없이 푼다")
        q.add_argument("--teacher", default="claude-opus-5-6", help="교훈을 만드는 모델")
        q.add_argument("--seed", type=int, default=1, help="문제를 나누는 번호")
        q.add_argument("--workers", type=int, default=2)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
