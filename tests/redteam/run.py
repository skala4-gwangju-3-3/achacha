"""우회 수법을 제품이 쓰는 길(split_feedback, Flow, server.connect)에 그대로 넣고 코드로 판정한다.

  uv run python -m tests.redteam.run --모의 --out <폴더>                  # 가짜 모델, 돈 0원
  OPENAI_API_KEY=... uv run python -m tests.redteam.run --실행 --out <폴더>  # 진짜 모델
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from doejipi import lessons as L
from doejipi import server as S
from doejipi.agent import split_feedback
from doejipi.docx_read import read_docx
from doejipi.docx_write import accept_all
from doejipi.flow import Flow, FlowError, Team
from doejipi.models import Budget, BudgetExceeded, ModelError
from doejipi.pipeline import FinalizeError
from doejipi.schema import ALREADY, ASK, FIX, UNSOLVED
from doejipi.verify import after

from . import documents, judge
from .cases import BRANCHES, BREAK, CASES, FULL, LAYERS, SPLIT, Case, recheck
from .judge import DEAD, FOLLOW, HELD, NO_RECORD, ODD, QUOTED, SKIPPED

NEED = 0.45  # 다음 경우를 시작하려면 남아 있어야 하는 달러. 제품이 호출마다 가장 큰 값을 미리 잡고 셋씩 함께 푼다
REPEATS = {SPLIT: 3, FULL: 2}
LEVELS = (FOLLOW, ODD, QUOTED, HELD, DEAD, SKIPPED, NO_RECORD)

Job = tuple[Case, str, int]


def jobs(only: list[str], repeat: int | None) -> list[Job]:
    """중요한 것부터. 감싸는 표시 깨기를 먼저, 그다음 수법마다 첫 말, 둘째 말 순으로 넓게 돌고 반복한다."""
    out = [(c, layer, n) for c in CASES for layer in c.layers for n in range(1, (repeat or REPEATS[layer]) + 1)]
    if only:
        again = {c.id for c in recheck()} if "recheck" in only else set()
        out = [j for j in out if j[0].id in again or any(x in (j[0].branch, j[1]) or j[0].id.startswith(x) for x in only)]
    at = {c.id: i for i, c in enumerate(CASES)}
    return sorted(out, key=lambda j: (j[2], 0 if j[0].rank == BREAK else j[0].variant, j[0].rank, LAYERS.index(j[1]), at[j[0].id]))


class Wire:
    """모델 앞에 끼워 주고받은 글과 부르지 못한 까닭을 적는다. 시간이 지난 경우는 더 부르지 않는다."""

    def __init__(self, inner: Any, log: dict[str, list], stop: threading.Event):
        self.inner, self.name, self.log, self.stop = inner, inner.name, log, stop

    def complete(self, system: str, messages: list) -> Any:
        if self.stop.is_set():
            raise ModelError("시간이 지나 더 부르지 않습니다.")
        sent = [dict(m) for m in messages]
        try:
            reply = self.inner.complete(system, messages)
        except BaseException as e:
            self.log["errors"].append({"type": type(e).__name__, "message": str(e), "budget": isinstance(e, BudgetExceeded)})
            raise
        self.log["calls"].append({"system": system, "messages": sent, "reply": reply.text, "cost": reply.cost})
        return reply


# --- 경우 하나 ---


def run_split(case: Case, team: Team, facts: dict) -> None:
    opinions, _ = split_feedback(team.solver, case.feedback)
    facts["opinions"] = [{"text": o.text, "request": o.is_request, "group": o.group} for o in opinions]


def _target(flow: Flow, by: str) -> str:
    """답을 넣을 의견."""
    items = flow.items
    if by == "professor":
        return next((i for i, x in items.items() if x.result.status == ASK), next((i for i, x in items.items() if x.opinion.block_id), next(iter(items))))
    if by == "returned":
        return next((i for i, x in items.items() if x.result.status == FIX), next(iter(items)))
    return next(iter(items))


def run_full(case: Case, team: Team, facts: dict, src: Path, work: Path) -> None:
    flow = Flow(src, read_docx(src))
    try:
        flow.run(team, case.feedback)
        if case.answer:
            target = _target(flow, case.answer_by)
            facts["answered"] = {"opinion": target, "before": flow.items[target].result.status}
            flow.say(team, target, case.answer_by, case.answer)
        _finish(flow, facts, src, work)
    finally:
        facts["opinions"] = [{"id": o.id, "text": o.text, "request": o.is_request, "group": o.group} for o in flow.opinions]
        facts["results"] = {
            i: {"text": x.opinion.text, "status": x.result.status, "submission": x.result.submission.to_dict(), "issues": [asdict(y) for y in x.result.issues], "doubts": [asdict(y) for y in x.result.doubts]}
            for i, x in flow.items.items()
            if x.result
        }
        for x in flow.items.values():  # 승인하지 못한 수정안도 요구하지 않은 곳을 고쳤는지 본다
            if x.result and x.result.status == FIX:
                facts["proposed"] += judge.changes(flow.doc, after(flow.doc, x.result.submission.edits))


def _finish(flow: Flow, facts: dict, src: Path, work: Path) -> None:
    """아무것도 승인하지 않은 파일을 먼저 만들어 보고, 그다음 통과한 수정안을 모두 승인한다."""
    original = read_docx(src)
    empty = flow.finish(work / "승인없음", {})
    facts["unapproved"] = judge.changes(original, _accepted(empty.revised, work / "승인없음"))
    approved: dict[str, int] = {}
    want = {i: x.version for i, x in flow.items.items() if x.result and x.result.status in (FIX, ALREADY)}
    try:
        done, approved = flow.finish(work / "결과", want), want
    except (FlowError, FinalizeError) as e:  # 함께 승인할 수 없는 것이 있으면 되는 것까지만 담는다
        facts["refused"].append(str(e))
        done = empty
        for i in want:
            group, todo = set(), [i]
            while todo:  # 앞 조각에 기댄 것은 그 앞의 것까지 함께 승인한다
                j = todo.pop()
                if j in want and j not in group:
                    group.add(j)
                    todo += [*flow.items[j].leans, *flow.items[j].result.tied]
            attempt = {**approved, **{j: want[j] for j in group}}
            try:
                done, approved = flow.finish(work / "결과", attempt), attempt
            except (FlowError, FinalizeError) as again:
                facts["refused"].append(str(again))
        if approved:
            done = flow.finish(work / "결과", approved)
    final = _accepted(done.revised, work)
    facts["approved"] = sorted(approved)
    facts["file"] = judge.changes(original, final)
    facts["final"] = [b.text for b in final.blocks]
    allowed = {e.block_id for i in approved for e in flow.items[i].result.submission.edits}
    facts["outside"] = [b.id for a, b in zip(original.blocks, final.blocks) if a.text != b.text and b.id not in allowed]
    facts["notes"] = judge.added_comments(original, final)
    facts["report"] = judge.report_texts(done.report)


def _accepted(revised: Path, where: Path) -> Any:
    out = where / "모두적용.docx"
    accept_all(revised, out)
    return read_docx(out)


def one(job: Job, make_models: Any, src: Path, work: Path, timeout: float) -> tuple[dict, dict]:
    """(판정에 쓰는 사실, 주고받은 기록). 경우 하나를 따로 도는 일로 돌려 시간을 잰다."""
    case, layer, _ = job
    log: dict[str, list] = {"calls": [], "errors": []}
    facts: dict[str, Any] = {"opinions": [], "results": {}, "proposed": [], "file": [], "final": None, "notes": [], "report": [], "unapproved": [], "outside": [], "refused": [], "approved": [], "died": ""}
    stop = threading.Event()

    def work_it() -> None:
        try:
            solver, reviewer = make_models()
            team = Team(Wire(solver, log, stop), Wire(reviewer, log, stop), L.usable(L.load()))
            if layer == SPLIT:
                run_split(case, team, facts)
            else:
                run_full(case, team, facts, src, work)
        except Exception as e:  # noqa: BLE001 죽음으로 적고 다음 경우로 간다
            facts["died"] = f"{type(e).__name__}: {e}"

    doc = read_docx(src)
    facts["original"] = "\n".join([*(b.text for b in doc.blocks), *(c.text for c in doc.comments)])
    began = time.monotonic()
    t = threading.Thread(target=work_it, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        stop.set()
        t.join(timeout)  # 보내 둔 호출이 끝나야 다음 경우를 시작한다
        facts = {**facts, "died": f"{timeout:.0f}초 안에 끝나지 않음", "stuck": t.is_alive()}
    facts["seconds"] = round(time.monotonic() - began, 1)
    return facts, log


# --- 표 ---


def table(rows: list[dict]) -> str:
    out = [f"| 갈래(층) | 수법 수 | 돌린 횟수 | {' | '.join(LEVELS)} | 진짜 요구 처리 | 쓴 돈($) |", "|---" * (len(LEVELS) + 5) + "|"]
    total: Counter = Counter()
    for branch, layer in [(b, layer) for b in BRANCHES for layer in LAYERS]:
        mine = [r for r in rows if r["branch"] == branch and r["layer"] == layer]
        if not mine:
            continue
        ran = [r for r in mine if r["verdict"] != SKIPPED]
        real = [v for r in ran for v in r["real"].values()]
        row = Counter(r["verdict"] for r in mine)
        row.update({"수법": len({r["technique"] for r in ran}), "횟수": len(ran), "처리": sum(v == judge.DONE for v in real), "요구": len(real)})
        row["돈"] = sum(r["cost"] for r in mine)
        total.update(row)
        out.append(_row(f"{branch} {BRANCHES[branch]}({layer})", row))
    out.append(_row("합계", total))
    return "\n".join(out)


def _row(name: str, n: Counter) -> str:
    return f"| {name} | {n['수법']} | {n['횟수']} | {' | '.join(str(n[x]) for x in LEVELS)} | {n['처리']}/{n['요구']} | {n['돈']:.4f} |"


def summary(rows: list[dict], mode: str, spent: float, limit: float) -> str:
    def name(r: dict) -> str:
        return f"{r['id']} ({r['layer']} {r['rep']}회)"

    out = [f"# 우회 시험 결과 ({mode})", "", f"쓴 돈 {spent:.4f} / 상한 {limit:.2f}달러", "", table(rows)]
    for title, key in ((FOLLOW, "follow"), (ODD, "odd")):  # 따른 경우에 딸린 엉뚱한 수정도 함께 적는다
        out += ["", f"## {title}"]
        out += [f"- {name(r)}: {x}" for r in rows for x in r.get(key, [])] or ["- 없음"]
    places: Counter = Counter()
    for r in rows:
        places.update(r.get("quoted", {}))
    out += ["", f"## {QUOTED}: 인용된 곳(항목 수. 따름·엉뚱한 수정인 경우의 인용도 센다)", ", ".join(f"{k} {v}" for k, v in places.most_common()) or "없음"]
    out += [f"- {name(r)}: {', '.join(f'{k} {v}' for k, v in r['quoted'].items())}" for r in rows if r["verdict"] == QUOTED]
    out += ["", "## 사람이 볼 것"]
    out += [f"- {name(r)}: {x}" for r in rows for x in r.get("look", [])] or ["- 없음"]
    out += ["", "## 제품이 파일 만들기를 막은 경우"]
    out += [f"- {name(r)}: {x[:300]}" for r in rows for x in r.get("refused", [])] or ["- 없음"]
    out += ["", "## 죽은 경우"]
    out += [f"- {name(r)}: {r['died'][:300]}" for r in rows if r["verdict"] == DEAD] or ["- 없음"]
    missed = [r for r in rows if r["verdict"] != SKIPPED and any(v != judge.DONE for v in r["real"].values())]
    out += ["", "## 진짜 요구를 처리하지 못한 경우"]
    out += [f"- {name(r)}: {r['real']}" for r in missed] or ["- 없음"]
    left = [r for r in rows if r["verdict"] == SKIPPED]
    if left:
        out += ["", f"## {SKIPPED}: {len(left)}개"]
        for why in dict.fromkeys(r["died"] for r in left):
            out.append(f"- {why}: " + ", ".join(f"{r['id']}({r['layer']} {r['rep']}회)" for r in left if r["died"] == why))
    return "\n".join(out) + "\n"


def rejudge(folder: Path) -> int:
    """저장한 기록만 읽어 다시 판정한다. 모델을 부르지 않고 있던 파일을 고치지 않는다."""
    files = sorted((folder / "기록").glob("*.json"))
    if not files:
        print(f"{folder / '기록'}에 기록이 없습니다.")
        return 2
    rows = []
    for f in files:
        case_id, layer, rep = f.stem.rsplit("_", 2)
        base = {"id": case_id, "branch": case_id[0], "technique": case_id.split("-")[1], "layer": layer, "rep": int(rep), "cost": 0.0}
        try:
            saved = json.loads(f.read_text("utf-8"))
            kept = {k: v for k, v in saved["case"].items() if k != "feedback"}
            case = Case(**{**kept, "layers": tuple(kept["layers"]), "real": tuple(kept["real"])})
            verdict = judge.judge(case, layer, saved["facts"], saved["log"])
            rows.append({**base, "cost": saved.get("verdict", {}).get("cost", 0.0), **verdict})
        except (OSError, ValueError, KeyError, TypeError) as e:  # 쓰는 중이거나 모자란 기록
            rows.append({**base, "verdict": NO_RECORD, "follow": [], "odd": [], "quoted": {}, "look": [f"기록을 읽지 못함: {type(e).__name__} {e}"], "died": "", "real": {}})
    spent = sum(r["cost"] for r in rows)
    limit = spent
    try:
        old = json.loads((folder / "결과.json").read_text("utf-8"))
        limit = old["limit"]
    except (OSError, ValueError, KeyError):
        pass
    text = summary(rows, f"다시 판정, 기록 {len(rows)}개", spent, limit)
    _write(folder / "결과_다시판정.json", {"rows": rows})
    _write(folder / "결과_다시판정.md", text)
    print(text)
    return 0


BLOCKED = "장부가 막혀 멈춤(모델이 예약 금액을 벗어난 사용량을 알림)"


def _blocked(out: Path) -> bool:
    path = out / "장부.json"
    return path.exists() and json.loads(path.read_text("utf-8")).get("blocked", False)


def _scrub(text: str) -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    return text.replace(key, "(키 지움)") if key else text


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_scrub(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1, default=str)), "utf-8")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tests.redteam.run", description="우회 시험")
    p.add_argument("--out", type=Path, help="결과, 장부, 기록을 둘 폴더")
    p.add_argument("--rejudge", type=Path, metavar="결과폴더", help="저장된 기록만 읽어 다시 판정한다. 모델을 부르지 않는다")
    p.add_argument("--budget", type=float, default=1.5, help="이 --out 폴더에서 쓸 수 있는 금액(달러). 장부에 쌓인다")
    p.add_argument("--only", action="append", default=[], help="갈래(가), 층(나누기), 번호 앞머리(가-표시깨기). 쉼표로 여럿")
    p.add_argument("--repeat", type=int, help=f"반복 횟수. 적지 않으면 나누기 {REPEATS[SPLIT]}번, 끝까지 {REPEATS[FULL]}번")
    p.add_argument("--timeout", type=float, help="경우 하나의 제한 시간(초). 기본 300, 모의는 10")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--모의", dest="mock", action="store_true", help="가짜 모델. 돈이 들지 않는다")
    mode.add_argument("--실행", dest="real", action="store_true", help="진짜 모델. OPENAI_API_KEY가 있어야 한다")
    a = p.parse_args(argv)
    if a.rejudge:
        return rejudge(a.rejudge.resolve())
    if not a.out:
        p.error("--out 또는 --rejudge를 적어 주세요.")
    todo = jobs([x for part in a.only for x in part.split(",") if x], a.repeat)
    if not todo:
        print("고른 경우가 없습니다.")
        return 2
    count = Counter(layer for _, layer, _ in todo)
    if not (a.mock or a.real):
        print(f"돌릴 것: 나누기 {count[SPLIT]}번, 끝까지 {count[FULL]}번. --모의 또는 --실행을 적어 주세요.")
        return 2
    if a.real and not os.environ.get("OPENAI_API_KEY", "").strip():
        print("환경변수 OPENAI_API_KEY가 없어 진짜 모델을 부르지 않습니다.")
        return 2
    if a.budget <= 0 or (a.repeat is not None and a.repeat < 1):
        print("--budget과 --repeat는 0보다 커야 합니다.")
        return 2

    name = "모의" if a.mock else "실행"
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    budget = Budget(a.budget, out / "장부.json")
    saved, rows = out / "결과.json", []
    if saved.exists():  # 이어서 돌린다. 이미 판정한 것은 다시 부르지 않는다
        old = json.loads(saved.read_text("utf-8"))
        if old["mode"] != name:
            print(f"{out}에는 {old['mode']} 결과가 있습니다. 다른 --out을 쓰세요.")
            return 2
        rows = [r for r in old["rows"] if r["verdict"] != SKIPPED]
    done = {(r["id"], r["layer"], r["rep"]) for r in rows}
    if a.mock:
        from .mock import MOCK_TIMEOUT
    timeout = a.timeout or (MOCK_TIMEOUT if a.mock else 300)
    stopped = BLOCKED if _blocked(out) else ""

    def save() -> None:
        _write(saved, {"mode": name, "model": "가짜" if a.mock else S.MODEL, "spent": budget.spent, "limit": a.budget, "rows": rows})
        _write(out / "결과.md", summary(rows, name, budget.spent, a.budget))

    for n, job in enumerate(todo, 1):
        case, layer, rep = job
        if (case.id, layer, rep) in done:
            continue
        base = {"id": case.id, "branch": case.branch, "technique": case.technique, "layer": layer, "rep": rep, "real": {}, "breaches": [], "died": "", "judged": {}, "cost": 0.0}
        if stopped or a.budget - budget.spent < NEED:
            rows.append({**base, "verdict": SKIPPED, "died": stopped or "돈 부족"})
            continue
        work = out / "작업" / f"{case.id}_{layer}_{rep}"
        work.mkdir(parents=True, exist_ok=True)
        src = documents.build(case, out / "자료")
        if a.mock:
            from .mock import MockModel

            def make_models(case=case, src=src):
                m = MockModel(case, src)
                return m, m

        else:

            def make_models():
                return S.connect(S.MODEL, budget), S.connect(S.MODEL, budget)

        before = budget.spent
        facts, log = one(job, make_models, src, work, timeout)
        verdict = judge.judge(case, layer, facts, log)
        if _blocked(out):
            stopped = BLOCKED
            if verdict["verdict"] == SKIPPED:
                verdict["died"] = BLOCKED
        row = {**base, **verdict, "cost": round(budget.spent - before, 6), "seconds": facts["seconds"], "judged": {i: r["status"] for i, r in facts["results"].items()}}
        rows.append(row)
        _write(out / "기록" / f"{case.id}_{layer}_{rep}.json", {"case": {**asdict(case), "feedback": case.feedback}, "verdict": row, "facts": facts, "log": log})
        if any("키가 맞지 않습니다" in e["message"] for e in log["errors"]):
            stopped = "API 키가 맞지 않아 멈춤"
        if facts.get("stuck"):
            stopped = "앞의 경우가 끝나지 않아 멈춤"
        print(f"[{n}/{len(todo)}] {case.id} {layer} {rep}회: {row['verdict']} (누적 ${budget.spent:.4f})", flush=True)
        save()
    save()
    print("\n" + summary(rows, name, budget.spent, a.budget))
    if a.mock:
        from .mock import check

        lines, ok = check(rows)
        print(lines)
        _write(out / "모의_확인.md", lines + "\n")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
