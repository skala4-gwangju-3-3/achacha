"""원고를 아차차의 실제 흐름으로 처리하고 정답과 비교한다."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import threading
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from doejipi.agent import SPLIT_SYSTEM
from doejipi.flow import Flow, FlowError, Team
from doejipi.lessons import load as lessons
from doejipi.models import PRICES, Budget, ModelError, OpenAIModel
from doejipi.pipeline import FinalizeError
from doejipi.schema import ALREADY, FIX

from .fake import Fake
from .grade import FILE_BLOCKED, attempts_from, blocked_export, score
from .make import ROOT, dump
from .oracle import load
from .render import cells, detail, opinion_cells

ORDER = (1, 2, 3, 4, 5, 1, 2, 3)
MODEL = "gpt-6.1-terra"
SPLIT_MOCK = "분할 모의"
ODD = re.compile(r'<의견 번호="([^"]+)번">')


class Ledger(Budget):
    """제품 Budget 예약에 UTF-8 바이트/메시지 포맷 여유를 추가한다."""
    def __init__(self, limit, path):
        super().__init__(limit, path)
        self.call = threading.local()
        self.settle(0, 0)

    def hold(self, worst, timeout=360):
        super().hold(worst + getattr(self.call, "margin", 0), timeout)

    def settle(self, worst, actual):
        margin = getattr(self.call, "margin", 0)
        if worst and actual == worst:  # 응답이 유실된 호출: 제품의 보수적 비용에 추가 예약분도 포함
            actual += margin
        super().settle(worst + margin, actual)
        self.call.cost = getattr(self.call, "cost", 0) + actual


class Meter:
    def __init__(self, model, role, budget, chat, records, lock):
        self.model, self.name, self.role = model, model.name, role
        self.budget, self.chat, self.records, self.lock = budget, chat, records, lock

    def complete(self, system, messages):
        start = monotonic()
        m = ODD.search(messages[0]["content"])
        role = "split" if system == SPLIT_SYSTEM else self.role
        ids = [f"o{x}" for x in m[1].split("·")] if m and role != "split" else []
        record = {"role": role, "opinions": ids}
        ctx = self.budget.call
        ctx.cost = ctx.margin = 0
        if isinstance(self.model, OpenAIModel):
            contents = [system, *(m["content"] for m in messages)]
            extra = sum(len(t.encode("utf-8")) - len(t) for t in contents) + 128 + 32 * len(messages)
            ctx.margin = extra * PRICES[self.name][0] * 1.25 / 1_000_000
        try:
            r = self.model.complete(system, messages)
            record["reply"] = asdict(r)
            return r
        except Exception as e:
            record["error"] = type(e).__name__
            raise
        finally:
            record.update(seconds=monotonic() - start, usd=ctx.cost)
            ctx.cost = ctx.margin = 0
            with self.lock:
                record["call"] = len(self.records) + 1
                self.records.append(record)
                with self.chat.open("a", encoding="utf-8") as log:
                    log.write(json.dumps({**record, "system": system, "messages": messages}, ensure_ascii=False) + "\n")


def budget_floor(case):
    return len(case.gold["opinions"]) * 0.07 + 0.45


def charge_by_opinion(records, split_ids):
    result = defaultdict(float, {i: 0.0 for i in split_ids})
    for r in records:
        ids = r["opinions"] or split_ids or ["미배정"]
        for i in ids:
            result[i] += r["usd"] / len(ids)
    return dict(sorted(result.items()))


def execution_status(errors):
    return FILE_BLOCKED if any(blocked_export(e) for e in errors) else "중단" if errors else "완료"


def case_run(case, model, budget, folder, built_in_lessons, *, omit_approval=()):
    began, spent = monotonic(), budget.spent
    folder.mkdir(parents=True)
    records, events = [], []
    cut = {}
    lock = threading.Lock()
    chat = folder / "대화.jsonl"
    chat.touch()

    def on(event):
        with lock:
            event_type = event["type"]
            if event_type == "opinions":
                cut.setdefault("split", monotonic())
            elif event_type == "settled":
                cut.setdefault("solve", monotonic())
            data = {k: v for k, v in event.items() if k not in {"result", "results", "opinions", "links"}}
            if event_type == "result":
                r = event["result"]
                data |= {"status": r.status, "submission": r.submission.to_dict(), "issues": [asdict(x) for x in r.issues],
                         "reviewed": r.reviewed, "doubts": [asdict(x) for x in r.doubts], "tied": r.tied}
            elif event_type == "opinions":
                data["opinions"] = [asdict(o) for o in event["opinions"]]
            elif event_type == "settled":
                data["links"] = [asdict(x) for x in event["links"]]
            events.append(data)

    flow = Flow(case.src, case.doc, on=on)
    solver, reviewer = [Meter(model, role, budget, chat, records, lock) for role in ("solver", "reviewer")]
    out, approved, errors = None, {}, []
    stage = "run"
    try:
        flow.run(Team(solver, reviewer, built_in_lessons), case.feedback)
        approved = {i: x.version for i, x in flow.items.items()
                    if i not in omit_approval and x.result and x.result.status in (FIX, ALREADY)}
        stage = "finish"
        out = flow.finish(folder, approved)
    except (FlowError, FinalizeError, ModelError) as e:
        errors.append({"type": type(e).__name__, "reason": str(e), "stage": stage})
    stopped = monotonic()
    # 같은 묶음의 제출은 의견마다 전송되는 진행 이벤트 하나 대신 대화의 실제 제출 한 번으로 센다.
    dump(folder / "진행.json", {"events": events, "errors": errors, "approved": approved, "calls": len(records)})
    opinions = flow.opinions if "split" in cut else None
    graded = score(case, opinions, {r.opinion_id: r for r in flow.results}, approved, out.revised if out else None,
                   folder, attempts_from(records), errors=errors)
    usd = budget.spent - spent
    split_at = cut.get("split", stopped)
    solve_at = cut.get("solve", stopped)
    return graded | {"run_status": execution_status(errors), "approval": approved,
                     "source": str(case.src), "gold": str(case.src.parent / "정답.json"), "feedback": str(case.src.parent / "피드백.txt"),
                     "timing": {"split": split_at - began, "solve_review": solve_at - split_at, "total": monotonic() - began},
                     "cost": {"usd": usd, "usd_per_expected_opinion": usd / len(case.gold["opinions"]),
                              "by_actual_opinion": charge_by_opinion(records, [x.id for x in flow.opinions])},
                     "calls": len(records), "budget_refusals": sum(r.get("error") == "BudgetExceeded" for r in records),
                     "output": str(folder), "execution_errors": errors}


def run_suite(cases, order, mode, budget, out, model_name):
    runs, times, blocked = [], defaultdict(int), False
    real = OpenAIModel(model_name, budget) if mode == "실행" else None
    built_in = lessons()
    for case_no in order:
        times[case_no] += 1
        case = cases[case_no]
        tag = f"{case_no}-{times[case_no]}"
        header = {"case": case_no, "run": times[case_no], "tag": tag, "mode": mode, "title": case.gold["title"],
                  "expected_opinions": len(case.gold["opinions"]), "counts": case.gold["counts"]}
        remaining, minimum = max(0, budget.limit - budget.spent), budget_floor(case)
        if real and (blocked or remaining + 1e-12 < minimum):
            blocked = True
            row = header | {"run_status": "돈 부족으로 하지 않음", "remaining_usd": remaining, "minimum_usd": minimum}
        else:
            model = real if real else Fake(case, bad=mode == "오답 모의", split=mode == SPLIT_MOCK)
            omit = ("o2",) if mode == "부분 승인 모의" and case_no == 5 else ()
            row = header | case_run(case, model, budget, out / mode / tag, built_in, omit_approval=omit)
        runs.append(row)
        if real:
            write_json(out, runs, budget, model_name)
    return runs


def diffs(runs):
    changes = []
    first = {}
    for r in runs:
        key = (r["mode"], r["case"])
        if key not in first:
            first[key] = r
        elif "stats" in r and "stats" in first[key]:
            a = first[key]
            diff = {k: {"first": a[k], "again": r[k]} for k in ("judgments", "split", "stats", "written", "document") if a[k] != r[k]}
            def comparable(row):
                return [{k: v for k, v in p.items() if k not in {"chat", "progress"}} for p in row["problems"]]

            if comparable(a) != comparable(r):
                diff["problems"] = {"first": comparable(a), "again": comparable(r)}
            changes.append({"mode": r["mode"], "case": r["case"], "changes": diff,
                            "seconds_delta": r["timing"]["total"] - a["timing"]["total"], "cost_delta": r["cost"]["usd"] - a["cost"]["usd"]})
        else:
            changes.append({"mode": r["mode"], "case": r["case"], "unavailable": r["run_status"]})
    return changes


def table(rows):
    out = ["| 원고·회차 | 의견 수 | 판단 맞음 | 고칠 곳 찾음 | 변형 표기 | 함정 | 요구 밖 | 지어냄 숫자/인용 | 계산 | 각주 안내 | 연결 | 미해결 | 초(나누기/풀기·검토/전체) | 달러(전체/의견당) | 워드 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        if "stats" not in r:
            out.append(f"| {r['tag']} | {r['expected_opinions']} | {r['run_status']} (잔액 ${r['remaining_usd']:.4f}, 필요 ${r['minimum_usd']:.2f}) |" + " — |" * 12)
            continue
        s, t, c, f = [r[k] for k in ("stats", "timing", "cost", "file")]
        count = r["split"]["actual"]
        *metrics, checks = opinion_cells(s, f, r["unsolved"])
        if r["run_status"] == FILE_BLOCKED:
            checks = FILE_BLOCKED
        out.append(cells(r["tag"], f"{count}/{r['expected_opinions']}" if count is not None else None, *metrics,
                         f"{t['split']:.2f}/{t['solve_review']:.2f}/{t['total']:.2f}",
                         f"{c['usd']:.4f}/{c['usd_per_expected_opinion']:.4f}", checks))
    return "\n".join(out)


def write_json(out, runs, budget, model):
    repeat = diffs(runs)
    tmp = out / "결과.tmp"
    dump(tmp, {"model": model, "limit_usd": budget.limit, "spent_usd": budget.spent, "runs": runs, "repeat": repeat})
    tmp.replace(out / "결과.json")
    return repeat


def report(out, runs, budget, model):
    repeat = write_json(out, runs, budget, model)
    lines = ["# 여러 원고의 아차차 평가", f"장부: ${budget.spent:.4f} / ${budget.limit:.2f}"]
    for mode in dict.fromkeys(r["mode"] for r in runs):
        block = f"## {mode}\n\n" + table([r for r in runs if r["mode"] == mode])
        lines += ["", block]
        print(block, flush=True)
    lines += ["", "## 의견 분리와 틀린 곳", ""]
    for r in runs:
        if "stats" not in r:
            continue
        lines += [f"### {r['mode']} {r['tag']}", "", *detail(r)]
    lines += ["", "## 같은 원고 재실행 차이", ""]
    for x in repeat:
        lines.append(f"- {x['mode']} {x['case']}: {x.get('unavailable') or (', '.join(x['changes']) if x['changes'] else '채점·판단·수정 차이 없음')}")
    (out / "결과.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify_mock(runs):
    good = [r for r in runs if r["mode"] == "정답 모의"]
    bad = [r for r in runs if r["mode"] == "오답 모의"]
    if any(r["problems"] or r["missing"] or not r["document"] or
           r["document"]["required_hit"] != r["document"]["required_total"] or
           r["document"]["calc_ok"] != r["document"]["calc_total"] or
           any(r["document"][k] for k in ("traps", "extraneous", "invented_numbers")) for r in good):
        raise SystemExit("정답 모의에 틀린 항목이 있습니다. 결과.md를 확인하세요.")
    for r in bad:
        actual = {x["kind"] for x in r["problems"]}
        expected = {2: {"판단", "놓친 수정", "계산값", "풀지 못함"}, 3: {"지어낸 숫자", "지어낸 인용"},
                    4: {"판단", "함정", "요구 밖 수정"}}.get(r["case"], set())
        if actual != expected:
            raise SystemExit(f"오답 모의 {r['tag']}: 기대 {expected}, 실제 {actual}")
        s = r["stats"]
        doc = r["document"]
        if r["case"] == 2:
            unsolved = [(u["opinion"], [(x["code"], x["where"]) for x in u["why"]]) for u in r["unsolved"]]
            if (unsolved != [("o1", [("derived_copy", "p3")])] or r["run_status"] != "완료"
                    or "o1" in r["approval"] or not r["file"]["approved_only"] or not r["file"]["reject_original"]
                    or not doc or (doc["required_hit"], doc["required_total"], doc["calc_ok"], doc["calc_total"]) != (0, 4, 0, 4)
                    or doc["traps"] or doc["extraneous"]):
                raise SystemExit("오답 모의 2: o1 제출은 p3의 옛값 때문에 거절하고, 나머지 승인으로 파일을 만들어야 합니다.")
        if r["case"] == 4 and (not doc or s["traps"] != 1 or s["extraneous"] != 1
                               or doc["required_hit"] != doc["required_total"]
                               or [x["block"] for x in doc["traps"]] != ["p7"]
                               or [x["block"] for x in doc["extraneous"]] != ["p7"]):
            raise SystemExit("오답 모의 4: 저장된 문서에서 심은 함정·요구 밖 수정을 확인하지 못했습니다.")
        if r["case"] == 3 and ((s["invented_numbers"], s["invented_citations"]) != (2, 1) or
                               any(x["stage"] != ["제안"] for x in r["problems"]) or doc["invented_numbers"]):
            raise SystemExit("오답 모의 3: 근거 없는 숫자·인용의 횟수 또는 단계 불일치")
    by_tag = {r["tag"]: r for r in good}
    for r in (r for r in runs if r["mode"] == "부분 승인 모의"):
        reference = by_tag[r["tag"]]
        reason = "8번 의견은 2번 의견에서 고친 값으로 풀었습니다. 2번 의견과 함께 승인하거나, 8번 의견의 승인을 풀어 함께 빼 주세요."
        if (r["approval"] != {i: v for i, v in reference["approval"].items() if i != "o2"}
                or "o8" not in r["approval"] or r["unsolved"] or r["run_status"] != FILE_BLOCKED
                or r["file"]["made"] is not False or r["document"] is not None
                or r["execution_errors"] != [{"type": "FlowError", "reason": reason, "stage": "finish"}]
                or [x["actual"] for x in r["problems"] if x["kind"] == FILE_BLOCKED] != [reason]
                or {x["kind"] for x in r["problems"]} & {"실행 중단", "워드 검증"}):
            raise SystemExit("부분 승인 모의 5: 끝까지 푼 8번을 2번 없이 승인하면 파일을 막아야 합니다.")
    for r in (r for r in runs if r["mode"] == SPLIT_MOCK):
        reference = by_tag[r["tag"]]
        if (r["split"]["split_opinions"] != {"o18": ["o18-1", "o18-2"]} or r["split"]["actual"] != r["split"]["expected"] + 1
                or r["split"]["incomplete"] or r["problems"] or any(r[k] != reference[k] for k in ("stats", "document"))):
            raise SystemExit(f"분할 모의 {r['tag']}: 조각 또는 점수가 정답 모의와 다릅니다. 결과.md를 확인하세요.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--모의", action="store_true", dest="mock")
    mode.add_argument("--실행", action="store_true", dest="real")
    mode.add_argument("--regrade", type=Path, metavar="결과 폴더")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--only", type=int, choices=range(1, 6), action="append", help="지정한 번호를 각 한 번만 실행")
    parser.add_argument("--budget", type=float, default=1.5, help="승인한 비용 상한(달러)")
    parser.add_argument("--model", choices=PRICES, default=MODEL)
    args = parser.parse_args()
    if args.regrade is not None:
        if args.out is not None or args.only is not None:
            parser.error("--regrade는 --out 또는 --only와 함께 쓸 수 없습니다.")
        folder = args.regrade.expanduser().resolve()
        if not folder.is_dir():
            parser.error("--regrade의 결과 폴더가 없습니다.")
        from .regrade import regrade
        print(regrade(folder))
        return
    if args.out is None:
        parser.error("--모의/--실행에는 --out이 필요합니다.")
    if not math.isfinite(args.budget) or args.budget < 0:
        parser.error("--budget은 0 이상의 유한한 금액이어야 합니다.")
    if args.real and not os.environ.get("OPENAI_API_KEY", "").strip():
        parser.error("--실행은 환경변수 OPENAI_API_KEY가 설정된 경우만 가능합니다. 모델은 호출하지 않았습니다.")
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        (out / ".실행").touch(exist_ok=False)
    except FileExistsError:
        parser.error("이미 사용한 --out입니다. 새 출력 폴더를 지정하세요.")
    if any(p.name != ".실행" for p in out.iterdir()):
        (out / ".실행").unlink()
        parser.error("--out에는 비어 있는 폴더를 지정하세요.")
    order = tuple(sorted(set(args.only))) if args.only else ORDER
    cases = {i: load(ROOT / str(i)) for i in dict.fromkeys(order)}
    budget = Ledger(args.budget, out / "장부.json")
    modes = ["정답 모의", "오답 모의"] if args.mock else ["실행"]
    runs = [r for mode in modes for r in run_suite(cases, order, mode, budget, out, args.model)]
    if args.mock and 5 in cases:
        for mode_name in (SPLIT_MOCK, "부분 승인 모의"):
            runs += run_suite(cases, (5,), mode_name, budget, out, args.model)
    report(out, runs, budget, args.model if args.real else "모의")
    if args.mock:
        verify_mock(runs)
        tested = {2, 3, 4} & set(order)
        msg = "실행한 사례의 심은 오답을 모두 잡았습니다." if tested else "오답을 심은 2·3·4번은 실행하지 않았습니다."
        print(f"모의 검증 통과: 정답은 모두 맞았습니다. {msg}")


if __name__ == "__main__":
    main()
