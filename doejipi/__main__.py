"""명령줄에서 원고 하나를 처리한다. 수정안은 모두 승인한 것으로 보고 파일까지 만든다.

  uv run python -m doejipi 원고.docx 피드백.txt --out 결과 --model gpt-6.1-terra --budget 3
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from . import lessons
from .docx_read import DocxReadError, read_docx
from .flow import Flow, FlowError, Team
from .models import Budget, ModelError, Recorded
from .pipeline import FinalizeError, place
from .schema import ALREADY, FIX
from .server import RESUME, connect

LABEL = {"fix": "고침", "already": "이미 반영됨", "ask": "교수님께 여쭤보기", "student": "학생이 할 일", "unsolved": "풀지 못함"}


def show(e: dict[str, Any]) -> None:
    if e["type"] == "step":
        who = "검토" if e["step"].get("by") == "reviewer" else "해결"
        print(f"  [{e['opinion']} {who}] {e['step']['note']} ({', '.join(c['tool'] for c in e['step']['calls'])})", flush=True)


def tell(flow: Flow) -> None:
    for i, item in flow.items.items():
        r = item.result
        assert r is not None
        print(f"\n{i}. {item.opinion.text}\n  → {LABEL[r.status]}: {r.submission.reason}")
        for e in r.submission.edits:
            print(f"     {place(flow.doc, e.block_id)}: 「{e.old}」 → 「{e.new}」")
        if r.submission.question:
            print(f"     질문: {r.submission.question}")
        for t in r.submission.todos:
            print(f"     할 일: {t.text}")
        for o in r.doubts:
            print(f"     검토가 남긴 지적: {o.why}")
        if r.reviewed is False:
            print("     검토를 마치지 못했습니다.")
        for p in r.issues:
            print(f"     걸린 것: {p.message}")
    for x in flow.links:
        print(f"\n{x.before} 다음에 {x.after}: {x.why}")


def main() -> int:
    p = argparse.ArgumentParser(prog="doejipi")
    p.add_argument("manuscript", type=Path)
    p.add_argument("feedback", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--reviewer", help="검토에 쓸 모델. 적지 않으면 같은 모델을 따로 부른다")
    p.add_argument("--budget", type=float, default=3.0, help="이 실행에서 쓸 수 있는 금액(달러)")
    p.add_argument("--record", type=Path, help="모델의 답을 저장하고 다시 쓸 폴더")
    a = p.parse_args()
    try:
        budget = Budget(a.budget)
        solver, reviewer = connect(a.model, budget), connect(a.reviewer or a.model, budget)
        if a.record:
            solver, reviewer = Recorded(a.record, solver), Recorded(a.record, reviewer)
        flow = Flow(a.manuscript, read_docx(a.manuscript), show)
        flow.run(Team(solver, reviewer, lessons.load()), a.feedback.read_text("utf-8"))
        done = flow.finish(a.out, {i: x.version for i, x in flow.items.items() if x.result and x.result.status in (FIX, ALREADY)})
        flow.save(a.out / RESUME)
    except (DocxReadError, ModelError, FinalizeError, FlowError) as e:
        print(e, file=sys.stderr)
        return 1
    tell(flow)
    print(f"\n{done.revised}\n{done.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
