"""모델 비교 실행기.

  uv run python -m eval.run check practice
  uv run python -m eval.run run practice --model claude-opus-5-6 --reps 1
  uv run python -m eval.run run heldout --model gpt-6-luna --model gpt-6.1-terra --reps 3
  uv run python -m eval.run table heldout

GPT 모델은 ChatGPT 구독(Codex CLI)으로 돈다. --budget(달러)을 적을 때만 유료 API를 쓴다. 결과는 runs/에 쌓이고, 같은 요청은 저장한 답을 쓴다.
끊기면 같은 명령을 다시 친다. 끝난 문제는 건너뛰고, 하다 만 문제는 받아 둔 답 다음부터 잇는다.
모델을 부르지 못한 것(한도, 로그인, 시간 초과, 끊김)은 틀림으로 세지 않고 runs/<문제집>/errors.jsonl에 따로 적는다.
끝날 때의 값: 0 모두 끝남, 1 남은 문제가 있음, 3 한도나 로그인 때문에 멈춤.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import signal
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from doejipi.agent import PROMPT_VERSION, SYSTEM, first_message, parse_json, solve
from doejipi.lessons import load as load_lessons
from doejipi.models import PRICES, Budget, BudgetExceeded, ClaudeCLI, CodexCLI, Message, Model, ModelError, OpenAIModel, Recorded, Refused, Reply, stop_all
from doejipi.pipeline import write_probe
from doejipi.schema import UNSOLVED, Document, Opinion, SchemaError, parse_submission
from doejipi.verify import locate

from .grade import SETS, grade, ideal, load_set

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "runs"
SCREEN = ("server.py", "__main__.py", "__init__.py", "report.py")  # 답과 채점에 닿지 않는 화면과 문서 쪽
CODE = [*sorted(p for p in (ROOT / "doejipi").iterdir() if p.suffix in (".py", ".json") and p.name not in SCREEN), ROOT / "eval" / "grade.py"]
FORMAL = tuple(PRICES)  # README 「모델 비교」의 정식 후보. Claude는 참고로만 잰다
CODE_HASH = hashlib.sha256(b"".join(p.read_bytes() for p in CODE)).hexdigest()  # 돌리는 중에 파일이 바뀌어도 시작할 때의 코드로 적는다
REFUSED_TRIES = 3  # 안전 필터에 이만큼 잇달아 막히면 못 푼 것으로 센다. 사용자도 답을 받지 못하기 때문이다
MAX_FAILS = 4  # 한 회사의 모델이 한 회차에서 이만큼 실패하면 그 회사는 멈춘다
ONCE = "\n\n# 이번 실행\n도구를 쓸 수 없다. 원고 전체가 아래에 있다. submit의 args에 해당하는 JSON 객체 하나만 답한다."


def make(name: str, budget: Budget | None) -> Model:
    if name.startswith("claude"):
        return ClaudeCLI(name)
    return OpenAIModel(name, budget) if budget else CodexCLI(name)


class Watch:
    """부르지 못한 일을 기억한다. 에이전트는 검토하다 끊겨도 그때까지의 답을 내지만, 비교에서는 끝까지 간 것만 센다."""

    def __init__(self, inner: Model):
        self.inner, self.name = inner, inner.name
        self.error: ModelError | None = None

    def complete(self, system: str, messages: list[Message]) -> Reply:
        try:
            return self.inner.complete(system, messages)
        except ModelError as e:
            self.error = e
            raise


def solve_once(model: Model, doc: Document, opinion: Opinion) -> dict[str, Any]:
    """비교용: 도구도 검증도 없이 한 번만 묻는다."""
    body = "\n".join(f"[{b.id}] {b.text}" for b in doc.blocks)
    reply = model.complete(SYSTEM + ONCE, [{"role": "user", "content": f"{first_message(doc, opinion)}\n<원고>\n{body}\n</원고>"}])
    out = {"steps": [{"usage": vars(reply.usage), "seconds": reply.seconds, "cost": reply.cost}], "format_errors": 0}
    try:
        data = parse_json(reply.text)
        if isinstance(data, dict) and isinstance(data.get("calls"), list) and data["calls"]:
            data = data["calls"][0].get("args", {})
        sub = parse_submission(data)
        sub.edits = [x for e in sub.edits for x in locate(doc, e)[0]]
        return {**out, "status": sub.decision, "submission": sub}
    except (SchemaError, AttributeError):
        return {**out, "status": UNSOLVED, "submission": None, "format_errors": 1}


def format_errors(steps: list[dict[str, Any]]) -> int:
    """모델이 정해진 형식을 어긴 차례의 수. 모델의 잘못이므로 결과에 들어가지만 따로도 센다."""
    return sum(not s["calls"] or any(str(c["result"]).startswith("형식 오류") for c in s["calls"]) for s in steps if s.get("by", "solver") == "solver")


def stamp_of(problem: dict[str, Any], doc: Document, settings: dict[str, Any]) -> str:
    """코드, 문제, 원고, 모델 설정의 지문. 하나라도 바뀌면 전에 잰 결과와 섞지 않는다."""
    h = hashlib.sha256(CODE_HASH.encode())
    h.update(json.dumps([problem, [(b.id, b.text) for b in doc.blocks], _fixed(settings)], ensure_ascii=False, sort_keys=True).encode())
    return h.hexdigest()[:12]


def _fixed(settings: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in settings.items() if k != "timeout"}  # 시간 제한은 답의 내용을 바꾸지 않는다


def load_row(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def save(path: Path, row: dict[str, Any]) -> None:
    """쓰다가 꺼져도 반쪽 파일이 남지 않게 한다. 조건이 다른 옛 결과는 지우지 않고 이름을 바꿔 둔다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = load_row(path)
    if old and old.get("stamp") != row["stamp"]:
        path.replace(path.with_suffix(f".{old.get('stamp', '표시없음')}.old"))
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(row, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)


def one(name: str, mode: str, rep: int, problem: dict[str, Any], doc: Document, budget: Budget | None, target: Path, set_name: str) -> dict[str, Any]:
    inner = make(name, budget)
    settings = getattr(inner, "settings", {})
    how = json.dumps(_fixed(settings), sort_keys=True)
    model = Watch(Recorded(RUNS / "replies" / name, inner, f"{PROMPT_VERSION}/{mode}/{set_name}/{problem['id']}/{rep}/{how}"))
    opinion = Opinion("o1", problem["feedback"])
    if mode == "once":
        r = solve_once(model, doc, opinion)
        final, first, unseen, attempts, issues = grade(doc, problem, r["status"], r["submission"]), None, None, 1, []
        status, sub, steps, wrong_form = r["status"], r["submission"], r["steps"], r["format_errors"]
    else:
        # 화면에서 쓰는 것과 같게: 같은 모델이 검토하고, 시험을 통과한 교훈을 넣는다
        result = solve(model, doc, opinion, can_write=write_probe(RUNS / "docs" / set_name / f"{problem['doc']}.docx", doc), reviewer=model, lessons=load_lessons())
        if model.error:
            raise model.error
        status, sub, steps, attempts = result.status, result.submission, result.steps, result.attempts
        issues, wrong_form = [asdict(i) for i in result.issues], format_errors(steps)
        final = grade(doc, problem, status, sub)
        f = result.first_submission
        first = grade(doc, problem, f.decision, f) if f else None
        b = result.before_review
        unseen = grade(doc, problem, b.decision, b) if b else None
    row = {
        "id": problem["id"], "model": name, "mode": mode, "rep": rep, "prompt": PROMPT_VERSION, "gold": problem["decision"], "status": status,
        "perfect": final.perfect, "grade": asdict(final), "first_perfect": first.perfect if first else None, "first": asdict(first) if first else None,
        "before_review": asdict(unseen) | {"perfect": unseen.perfect} if unseen else None,
        "attempts": attempts, "turns": len(steps), "issues": issues, "format_errors": wrong_form, "stamp": stamp_of(problem, doc, settings), "settings": settings,
        "cost": sum(s["cost"] for s in steps), "seconds": sum(s["seconds"] for s in steps),
        "input": sum(s["usage"]["input"] for s in steps), "cached": sum(s["usage"]["cached"] for s in steps), "output": sum(s["usage"]["output"] for s in steps),
        "submission": sub.to_dict() if sub else None, "steps": steps,
    }
    save(target, row)
    return row


def refused_row(name: str, mode: str, rep: int, problem: dict[str, Any], doc: Document, settings: dict[str, Any]) -> dict[str, Any]:
    g = asdict(grade(doc, problem, UNSOLVED, None))
    return {
        "id": problem["id"], "model": name, "mode": mode, "rep": rep, "prompt": PROMPT_VERSION, "gold": problem["decision"], "status": UNSOLVED, "refused": True, "perfect": False, "grade": g,
        "first_perfect": None, "first": None, "before_review": None, "attempts": 0, "turns": 0, "issues": [], "format_errors": 0, "stamp": stamp_of(problem, doc, settings), "settings": settings,
        "cost": 0.0, "seconds": 0.0, "input": 0, "cached": 0, "output": 0, "submission": None, "steps": [],
    }


def path_of(set_name: str, name: str, mode: str, rep: int, pid: str) -> Path:
    return RUNS / set_name / name / mode / f"r{rep}" / f"{pid}.json"


def note_error(set_name: str, name: str, mode: str, rep: int, pid: str, kind: str, message: str) -> None:
    path = RUNS / set_name / "errors.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "model": name, "mode": mode, "rep": rep, "id": pid, "kind": kind, "message": message[:300]}
    with _WRITE, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


_WRITE = threading.Lock()


def family(name: str) -> str:
    return "claude" if name.startswith("claude") else "gpt"


def _cut(number: int, _: Any) -> None:
    stop_all()
    print("\n끊었습니다. 같은 명령을 다시 치면 이어서 돕니다.", flush=True)
    os._exit(128 + number)  # 결과 파일은 다 쓴 뒤에 이름을 바꾸므로 여기서 꺼도 깨지지 않는다


def run(args: argparse.Namespace) -> None:
    docs, problems = load_set(args.set, RUNS / "docs")
    if args.only:
        problems = [p for p in problems if p["id"] in args.only]
    budget = Budget(args.budget, RUNS / "spend.json") if args.budget else None
    settings = {name: getattr(make(name, budget), "settings", {}) for name in args.model}
    stopped: dict[str, str] = {}  # 구독이 달라 한쪽이 한도에 걸려도 다른 쪽은 이어 간다
    left = 0
    for rep in range(1, args.reps + 1):  # 한 회차를 모든 모델이 끝낸 뒤 다음 회차로 간다
        for name in args.model:
            fails: list[str] = []
            todo = []
            for p in problems:
                old = load_row(path_of(args.set, name, args.mode, rep, p["id"]))
                if args.again or not old or old.get("stamp") != stamp_of(p, docs[p["doc"]], settings[name]):
                    todo.append(p)
            print(f"{name} {rep}회: {len(problems) - len(todo)}문제는 이미 끝남, {len(todo)}문제를 돌림", flush=True)

            def work(p: dict[str, Any]) -> bool:
                if family(name) in stopped:
                    return False
                target = path_of(args.set, name, args.mode, rep, p["id"])
                try:
                    for left_tries in range(REFUSED_TRIES, 0, -1):
                        try:
                            r = one(name, args.mode, rep, p, docs[p["doc"]], budget, target, args.set)
                            break
                        except Refused as e:
                            note_error(args.set, name, args.mode, rep, p["id"], e.kind, str(e))
                            if left_tries == 1:
                                r = refused_row(name, args.mode, rep, p, docs[p["doc"]], settings[name])
                                save(target, r)
                except ModelError as e:
                    kind, message = ("limit" if isinstance(e, BudgetExceeded) else e.kind), str(e)
                except Exception as e:  # 우리 코드의 잘못. 한 문제 때문에 나머지를 멈추지 않는다
                    kind, message = "program", f"{type(e).__name__}: {e}"
                else:
                    print(f"{name} {rep}회 {r['id']} {'맞음' if r['perfect'] else '틀림'} 판단 {r['status']}/{r['gold']} 제출 {r['attempts']} 차례 {r['turns']} {r['seconds']:.0f}초 {r['cost']:.4f}달러", flush=True)
                    return True
                note_error(args.set, name, args.mode, rep, p["id"], kind, message)
                print(f"{name} {rep}회 {p['id']} 재지 못함({kind}) {message[:200]}", flush=True)
                fails.append(kind)
                if kind in ("limit", "login") or len(fails) >= MAX_FAILS:
                    stopped.setdefault(family(name), message)
                return False

            with ThreadPoolExecutor(args.workers) as pool:
                left += sum(not ok for ok in pool.map(work, todo))
    for who, why in stopped.items():
        print(f"멈춤 {who}: {why}")
    print(f"재지 못하고 남은 문제 {left}개" + (". 같은 명령을 다시 치면 남은 것만 돕니다." if left else ""))
    sys.exit(3 if stopped else int(bool(left)))


def check(args: argparse.Namespace) -> None:
    """정답대로 고친 답이 모두 맞음으로 채점되는지 본다. 문제 내용은 보여 주지 않는다."""
    docs, problems = load_set(args.set, RUNS / "docs")
    bad = 0
    for p in problems:
        try:
            g = grade(docs[p["doc"]], p, p["decision"], ideal(docs[p["doc"]], p))
            if not g.perfect or g.severe:
                bad += 1
                print(p["id"], "정답이 맞음으로 채점되지 않음", {k: v for k, v in asdict(g).items() if k != "forbidden"})
        except ValueError as e:
            bad += 1
            print(p["id"], "자리를 찾지 못함", str(e)[:30])
    print(f"{len(problems)}문제 가운데 {bad}문제에 이상이 있음")
    sys.exit(bool(bad))


def rows(set_name: str) -> tuple[list[dict[str, Any]], int]:
    """지금 코드와 문제로 잰 결과만 돌려준다. 조건이 다른 결과의 수도 알린다."""
    docs, problems = load_set(set_name, RUNS / "docs")
    by = {p["id"]: p for p in problems}
    found = [r for p in sorted((RUNS / set_name).glob("*/*/r*/*.json")) if (r := load_row(p))]
    good = [r for r in found if r["id"] in by and r.get("stamp") == stamp_of(by[r["id"]], docs[by[r["id"]]["doc"]], r.get("settings", {}))]
    return good, len(found) - len(good)


def errors(set_name: str) -> list[dict[str, Any]]:
    path = RUNS / set_name / "errors.jsonl"
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()] if path.exists() else []


def summary(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for key in sorted({(r["model"], r["mode"]) for r in data}):
        mine = [r for r in data if (r["model"], r["mode"]) == key]
        reps = sorted({r["rep"] for r in mine})
        per_rep = [sum(r["perfect"] for r in mine if r["rep"] == k) for k in reps]
        ran = [r for r in mine if not r.get("refused")] or mine
        must = sum(r["grade"]["must"] for r in mine)
        out.append({
            "model": key[0], "mode": key[1], "reps": len(reps), "runs": len(mine),
            "perfect_mean": statistics.mean(per_rep), "perfect_by_rep": per_rep, "problems": len({r["id"] for r in mine}),
            "decision_ok": sum(r["grade"]["decision_ok"] for r in mine) / len(mine),
            "found": sum(r["grade"]["must_ok"] for r in mine) / must if must else None,
            "wrong_edits": sum(r["grade"]["extra"] + r["grade"]["broken_keep"] for r in mine),
            "severe": sum(bool(r["grade"]["severe"]) for r in mine),
            "false_already": sum(r["status"] == "already" != r["gold"] for r in mine),
            "refused": sum(bool(r.get("refused")) for r in mine),
            "unsolved": sum(r["status"] == UNSOLVED for r in mine),
            "format_errors": sum(r.get("format_errors", 0) for r in mine),
            "first_perfect": sum(bool(r["first_perfect"]) for r in mine) / len(reps) if key[1] == "agent" else None,
            "first_severe": sum(bool((r["first"] or {}).get("severe")) for r in mine) if key[1] == "agent" else None,
            "before_review": sum(bool((r.get("before_review") or {}).get("perfect")) for r in mine) / len(reps) if key[1] == "agent" else None,
            "before_review_severe": sum(bool((r.get("before_review") or {}).get("severe")) for r in mine) if key[1] == "agent" else None,
            "cost": statistics.mean(r["cost"] for r in ran), "seconds": statistics.median(r["seconds"] for r in ran),
            "input": statistics.mean(r["input"] for r in ran), "cached": statistics.mean(r["cached"] for r in ran), "output": statistics.mean(r["output"] for r in ran), "turns": statistics.mean(r["turns"] for r in ran),
        })
    return out


def full_reps(data: list[dict[str, Any]], models: tuple[str, ...], ids: set[str]) -> list[int]:
    """모든 모델이 모든 문제를 끝낸 회차."""
    done = Counter((r["rep"], r["model"]) for r in data if r["mode"] == "agent" and r["id"] in ids)
    return [k for k in sorted({r["rep"] for r in data}) if all(done[k, m] == len(ids) for m in models)]


def choose(data: list[dict[str, Any]], ids: set[str]) -> tuple[str | None, str]:
    """README 「모델 비교」의 고르는 규칙. 정식 후보 셋이 모두 끝낸 회차만 쓴다."""
    reps = full_reps(data, FORMAL, ids)
    if not reps:
        return None, "정식 후보 셋이 모두 끝낸 회차가 없어 고르지 않습니다."
    s = summary([r for r in data if r["model"] in FORMAL and r["mode"] == "agent" and r["rep"] in reps])
    note = f"{len(reps)}회차 기준. "
    safe = [x for x in s if x["severe"] * 24 < x["runs"]]
    if not safe:
        pick = min(s, key=lambda x: (x["severe"] / x["runs"], x["cost"]))
        return pick["model"], note + "모든 후보가 심각한 오류 기준을 넘어, 가장 적은 모델을 골랐습니다."
    top = max(x["perfect_mean"] for x in safe)
    close = [x for x in safe if top - x["perfect_mean"] < 3]
    return min(close, key=lambda x: x["cost"])["model"], note + f"가장 높은 점수({top:.1f})와의 차이가 3문제보다 작은 모델 {len(close)}개 가운데 가장 쌉니다."


def paired(data: list[dict[str, Any]], a: str, b: str, rounds: int = 10_000) -> tuple[float, float, float, int, int] | None:
    """같은 문제에서 a가 b보다 몇 문제 더 맞혔나. 문제를 다시 뽑아 95% 범위를 구한다.

    같은 문제를 여러 번 푼 것은 서로 독립이 아니므로 문제마다 먼저 평균을 낸다.
    """
    rate: dict[str, dict[str, list[bool]]] = {a: {}, b: {}}
    both = {(r["id"], r["rep"]) for r in data if r["model"] == a and r["mode"] == "agent"} & {(r["id"], r["rep"]) for r in data if r["model"] == b and r["mode"] == "agent"}
    for r in data:
        if r["model"] in rate and r["mode"] == "agent" and (r["id"], r["rep"]) in both:
            rate[r["model"]].setdefault(r["id"], []).append(r["perfect"])
    diff = [statistics.mean(rate[a][i]) - statistics.mean(rate[b][i]) for i in sorted(rate[a])]
    if not diff:
        return None
    pick = random.Random(20261225)
    sums = sorted(sum(pick.choices(diff, k=len(diff))) for _ in range(rounds))
    return sum(diff), sums[int(rounds * 0.025)], sums[int(rounds * 0.975) - 1], sum(d > 0 for d in diff), sum(d < 0 for d in diff)


def table(args: argparse.Namespace) -> None:
    data, stale = rows(args.set)
    ids = {p["id"] for p in json.loads((SETS / args.set / "problems.json").read_text("utf-8"))}
    print("| 모델 | 방식 | 전부 맞힘 | 회차별 | 판단 | 고칠 자리 | 잘못 고침 | 심각 | 첫 답 맞힘/심각 | 검토 전 맞힘/심각 | 못 풂(그중 거절) | 형식 어김 | 의견당 비용(API 정가) | 시간(가운데 값) | 입력/저장/출력 |")
    print("|" + "---|" * 15)
    for x in summary(data):
        found = "-" if x["found"] is None else f"{x['found']:.0%}"
        first = "-" if x["first_perfect"] is None else f"{x['first_perfect']:.1f} / {x['first_severe']}"
        before = "-" if x["before_review"] is None else f"{x['before_review']:.1f} / {x['before_review_severe']}"
        print(f"| {x['model']} | {x['mode']} | {x['perfect_mean']:.1f}/{x['problems']} | {x['perfect_by_rep']} | {x['decision_ok']:.0%} | {found} | {x['wrong_edits']} | {x['severe']} | {first} | {before} | {x['unsolved']} ({x['refused']}) | {x['format_errors']} | {x['cost']:.4f}달러 | {x['seconds']:.0f}초 | {x['input']:,.0f}/{x['cached']:,.0f}/{x['output']:,.0f} |")
    if stale:
        print(f"\n코드나 문제가 바뀌기 전에 잰 결과 {stale}개는 뺐습니다.")
    done = {(r["model"], r["mode"], r["rep"], r["id"]) for r in data}
    failed = errors(args.set)
    kinds = Counter((e["model"], e["kind"]) for e in failed)
    if kinds:
        print("\n모델을 부르지 못한 횟수(위 표에 넣지 않음): " + ", ".join(f"{m} {k} {n}번" for (m, k), n in sorted(kinds.items())))
    waiting = {(e["model"], e["mode"], e["rep"], e["id"]) for e in failed} - done
    print(f"아직 다시 재지 못한 문제: {len(waiting)}개")
    part = {(m, mode, k): n for (m, mode, k), n in Counter((r["model"], r["mode"], r["rep"]) for r in data).items() if n < len(ids)}
    if part:
        print("덜 끝난 회차: " + ", ".join(f"{m} {mode} {k}회 {n}/{len(ids)}" for (m, mode, k), n in sorted(part.items())))
    names = sorted({r["model"] for r in data if r["mode"] == "agent"})
    pairs = [(a, b, d) for i, a in enumerate(names) for b in names[i + 1 :] if (d := paired(data, a, b))]
    if pairs:
        print("\n| 비교 | 더 맞힌 문제 수(95% 범위) | 앞이 나은 문제 / 뒤가 나은 문제 |\n|---|---|---|")
        for a, b, (d, lo, hi, up, down) in pairs:
            print(f"| {a} - {b} | {d:+.1f} ({lo:+.1f} ~ {hi:+.1f}) | {up} / {down} |")
    if args.set == "heldout":  # GPT가 낸 문제집은 정식 후보가 낸 것이라 고르는 데 쓰지 않는다
        pick, why = choose(data, ids)
        print("\n선택:", pick or "없음", why)
    else:
        print("\n이 문제집으로는 모델을 고르지 않습니다.")


def main() -> None:
    p = argparse.ArgumentParser(prog="eval.run")
    sub = p.add_subparsers(required=True)
    for name, fn in (("check", check), ("table", table), ("run", run)):
        q = sub.add_parser(name)
        q.add_argument("set")
        q.set_defaults(fn=fn)
        if name == "run":
            q.add_argument("--model", action="append", required=True)
            q.add_argument("--reps", type=int, default=1)
            q.add_argument("--mode", choices=("agent", "once"), default="agent")
            q.add_argument("--only", action="append")
            q.add_argument("--workers", type=int, default=2)
            q.add_argument("--budget", type=float, help="승인받은 누적 금액(달러)")
            q.add_argument("--again", action="store_true", help="결과가 있어도 다시 채점한다")
    args = p.parse_args()
    if args.fn is run:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, _cut)
    args.fn(args)


if __name__ == "__main__":
    main()
