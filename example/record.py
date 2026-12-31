"""예시 원고를 실제 모델로 끝까지 풀고 답을 저장한다. 「예시로 먼저 보기」는 이 답을 다시 보여 준다.

  uv run python -m example.record --model codex:gpt-6.1-terra

지시문이나 검사가 바뀌면 다시 돌린다. 이미 저장된 답은 다시 부르지 않고, 달라진 대화만 부른다.
"""

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from doejipi import lessons as L
from doejipi.docx_read import read_docx
from doejipi.flow import Flow, Team
from doejipi.models import Budget, Message, Recorded, Reply
from doejipi.server import connect

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "캡스톤_보고서.docx"
ANSWER = "4.0점으로 하세요."  # 메모 의견에 교수님이 준 답
# 4학년 5명을 빼고 다시 계산했다고 치고 넣는 값. 여기 없는 값은 「그대로」로 둔다
AGAIN = {"118": "113", "22": "17", "14.2": "14.3", "4.1": "4.2", "9.6": "9.5", "3.5": "3.4", "4.21": "4.23", "0.66": "0.65", "3.72": "3.70", "0.81": "0.82", "4.05": "4.07", "0.74": "0.73", "11.48": "11.21"}


class Kept(Recorded):
    """쓴 답을 적어 두었다가, 끝나면 쓰지 않는 답을 지운다."""

    used: set[Path] = set()

    def complete(self, system: str, messages: list[Message]) -> Reply:
        self.used.add(self._path(system, messages))
        return super().complete(system, messages)


def values(flow: Flow, opinion: str) -> dict[str, str | None]:
    """값 표에 넣을 값. 3.5는 표준편차일 때만 바꾸고, 만족 기준 3.5점은 두 번째 의견의 일이 아니다."""
    rows = [r for r in flow.sheet(opinion) if r.parts is None]
    return {r.id: None if r.old == "3.5" and "표준편차" not in r.label else AGAIN.get(r.old) for r in rows}


def play(model: Recorded, reviewer: Recorded, lessons: list[L.Lesson], memo_first: bool) -> tuple[Flow, dict[str, Any]]:
    flow, team = Flow(SOURCE, read_docx(SOURCE)), Team(model, reviewer, lessons)
    flow.run(team, (HERE / "피드백.txt").read_text("utf-8"))
    memo = next(i for i, x in flow.items.items() if x.opinion.block_id)
    counted = next(i for i, x in flow.items.items() if x.result.submission.reanalysis)
    script: dict[str, Any] = {}

    def answer() -> None:
        script[memo] = {"by": "professor", "text": ANSWER}
        flow.say(team, memo, **script[memo])

    def recount() -> None:
        script[counted] = {"values": values(flow, counted)}
        flow.recount(team, counted, script[counted]["values"])

    for step in (answer, recount) if memo_first else (recount, answer):
        step()
    return flow, script


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", required=True)
    p.add_argument("--reviewer")
    p.add_argument("--folder", type=Path, default=HERE / "replies")
    a = p.parse_args()
    model, reviewer = (Kept(a.folder, connect(m, Budget(0))) for m in (a.model, a.reviewer or a.model))
    lessons = L.usable(L.load())
    scripts = []
    for memo_first in (True, False):
        began = time.monotonic()
        flow, script = play(model, reviewer, lessons, memo_first)
        scripts.append(script)
        print(f"{'답 먼저' if memo_first else '값 먼저'} {time.monotonic() - began:.0f}초", {i: (x.result.status, len(x.result.submission.edits), len(x.result.doubts)) for i, x in flow.items.items()}, flush=True)
    if scripts[0] != {k: scripts[1][k] for k in scripts[0]}:
        raise SystemExit("답을 넣는 순서에 따라 값 표가 다릅니다. 화면의 예시는 한 가지 값만 받습니다.")
    for f in a.folder.glob("*.json"):
        if f not in Kept.used:
            f.unlink()
    (a.folder / "setup.json").write_text(json.dumps({"model": model.name, "reviewer": reviewer.name, "lessons": [asdict(x) for x in lessons]}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    (HERE / "script.json").write_text(json.dumps(scripts[0], ensure_ascii=False, indent=1) + "\n", "utf-8")
    print("저장한 답", len(Kept.used), "개")


if __name__ == "__main__":
    main()
