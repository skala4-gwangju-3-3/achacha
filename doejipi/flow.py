"""원고 하나의 전체 흐름. 화면, 명령줄, 시험이 같은 것을 쓴다.

접수 → 의견마다 해결·검사·검토 → 잇기 → 사람(승인, 돌려보내기, 답, 다시 계산한 값) → 마무리
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
import zlib
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .agent import bare, joined, solve
from .docx_read import MAX_UNZIPPED, read_docx
from .lessons import Lesson
from .limits import MAX_OPINIONS
from .links import Link, kept_on, links, order, rests_on
from .models import Model, ModelError
from .pipeline import (
    Event,
    FinalizeError,
    Outcome,
    collect_opinions,
    finalize,
    plain,
    write_probe,
)
from .recount import Row, elsewhere, fill, restore_fill, rows
from .review import Objection
from .scope import OUTSIDE_RETURN, screen_return
from .schema import (
    ALREADY,
    ASK,
    FIX,
    PROFESSOR,
    RETURNED,
    SPOT_KEEP,
    STUDENT,
    UNSOLVED,
    WRITER,
    Answer,
    Change,
    Document,
    Edit,
    Issue,
    Opinion,
    Quote,
    Result,
    Source,
    SpotAnswer,
    Submission,
    Todo,
)
from .tools import Tools
from .verify import Bundle, Calculation, Context, bundles, check, combine, recheck

RECEIVED, SOLVING, REVIEWING, SETTLED, CLOSED = "received", "solving", "reviewing", "settled", "closed"
MOVES = {
    RECEIVED: {SOLVING},
    SOLVING: {REVIEWING, SETTLED},
    REVIEWING: {SOLVING, SETTLED},
    SETTLED: {SOLVING, CLOSED},
    CLOSED: {SOLVING, SETTLED},  # 파일을 만든 뒤에도 답을 받거나 마음을 바꿀 수 있다
}
ROUNDS = 2  # 바뀐 값을 따라 다시 푸는 횟수. 끝없이 돌지 않게 한다
FILE_VERSION = 1


class FlowError(RuntimeError):
    """지금 할 수 없는 일을 시켰을 때. 문장은 화면에 그대로 보인다."""


class NoOpinions(FlowError):
    title = "고칠 의견을 찾지 못했습니다"

    def __init__(self, message: str = ""):
        super().__init__(message or "붙여 넣은 글에서 원고를 고쳐 달라는 말을 찾지 못했습니다. 피드백을 다시 확인해 주세요.")


@dataclass
class Team:
    """한 번의 실행에 쓰는 모델과 배운 것."""

    solver: Model
    reviewer: Model | None = None
    lessons: Sequence[Lesson] = ()


@dataclass
class Item:
    """의견 하나가 지금 어디까지 왔는가."""

    opinion: Opinion
    state: str = RECEIVED
    result: Result | None = None
    answers: list[Answer] = field(default_factory=list)
    version: int = 0  # 풀 때마다 오른다. 옛 수정안을 보고 한 승인을 가려낸다
    paused: Submission | None = None  # 다시 계산한 값을 받기 전의 답. 값을 고쳐 넣을 때 다시 쓴다
    before: Submission | None = None  # 다시 풀기 전의 답
    leans: dict[str, int] = field(default_factory=dict)  # 이 답이 새 값을 가져다 쓴 다른 의견과 그때의 판. 함께 승인해야 한다


class Flow:
    def __init__(self, src: Path, doc: Document, on: Event = lambda _: None, workers: int = 3):
        self.src, self.doc, self.on, self.workers = src, doc, on, workers
        self.opinions: list[Opinion] = []
        self.items: dict[str, Item] = {}
        self.links: list[Link] = []

    @property
    def results(self) -> list[Result]:
        return [i.result for i in self.items.values() if i.result]

    # --- 처음부터 끝까지 ---

    def run(self, team: Team, feedback: str) -> None:
        self.opinions = collect_opinions(team.solver, self.doc, feedback, self.on)
        requests = [o for o in self.opinions if o.is_request]
        if len(requests) > MAX_OPINIONS:
            raise FlowError(f"고쳐 달라는 의견이 {len(requests)}개입니다. 한 번에 {MAX_OPINIONS}개까지 풀 수 있습니다. 피드백을 나눠서 올려 주세요.")
        self.items = {o.id: Item(o) for o in requests}
        self.on({"type": "opinions", "opinions": self.opinions})
        if not self.items:
            raise NoOpinions(next((o.ignored_reason for o in self.opinions if o.ignored_reason), ""))
        self._solve(team, [[i] for i in self.items])
        self._settle(team)

    def _move(self, item: Item, state: str) -> None:
        if state == item.state:
            return
        if state not in MOVES[item.state]:
            raise FlowError(f"{item.opinion.id}: {item.state}에서 {state}(으)로 갈 수 없습니다.")
        item.state = state
        self.on({"type": "state", "opinion": item.opinion.id, "state": state})

    def _unit(self, opinion_id: str) -> list[str]:
        """이 의견과 하나로 합쳐 푼 의견들."""
        r = self.items[opinion_id].result
        mates = {opinion_id, *(r.tied if r else [])}
        return [i for i in self.items if i in mates]

    def _joined(self, ids: list[str]) -> tuple[Opinion, list[Opinion]]:
        """(풀 의견, 함께 보여 줄 다른 말)"""
        mine = [self.items[i].opinion for i in ids]
        groups = {o.group for o in mine if o.group}
        return joined(mine), [o for o in self.opinions if o.id not in ids and o.group not in groups and not o.ignored_reason]

    def _earlier(self, ids: list[str]) -> list[str]:
        """이 단위보다 원문에서 먼저 나오는 같은 항목의 조각."""
        seen, out = {}, []
        for i, item in self.items.items():
            if group := item.opinion.group:
                if i in ids:
                    out.extend(seen.get(group, []))
                else:
                    seen.setdefault(group, []).append(i)
        return list(dict.fromkeys(out))

    def _fixes(self, but: list[str]) -> dict[str, list[Edit]]:
        """다른 의견이 고치는 자리."""
        return {i: x.result.submission.edits for i, x in self.items.items() if i not in but and x.result and x.result.status == FIX}

    def _under(self, ids: list[str]) -> dict[str, list[Edit]]:
        """이 답이 근거로 쓴 값을 고친 의견과 그 수정."""
        mine = [x for i in ids if (x := self.items[i]).result]
        held = {j for x in mine if x.result.status == ALREADY for j in x.leans}  # type: ignore[union-attr]  # 다른 의견이 고친 글을 보고 "이미 반영됨"이라고 했다
        return {j: edits for j, edits in self._fixes(ids).items() if j in held or any(rests_on(self.doc, x.result, edits) for x in mine)}  # type: ignore[arg-type]

    def _solve(self, team: Team, units: list[list[str]], clash: dict[str, str] | None = None, *, refresh: bool = False, returning: bool = False, return_cut: bool = False) -> None:
        """다른 항목끼리는 동시에 풀고, 같은 항목의 조각만 앞에서부터 푼다."""
        probe = write_probe(self.src, self.doc)
        earlier = {ids[0]: self._earlier(ids) for ids in units}
        under = {ids[0]: {j: (self.items[j].version, edits) for j, edits in self._under(ids).items()} for ids in units}

        def work(ids: list[str]) -> None:
            items = [self.items[i] for i in ids]
            olds = [x.result for x in items]
            answers = list(dict.fromkeys(a for x in items for a in x.answers))
            moved, why = dict(under[ids[0]]), (clash or {}).get(ids[0], "")
            for j in earlier[ids[0]]:
                moved.pop(j, None)
                old = self.items[j]
                if old.result and old.result.status == FIX:
                    moved[j] = old.version, old.result.submission.edits
            edits_by = {j: edits for j, (_, edits) in moved.items()}
            # 서로 다른 수정안을 겹쳐 가상의 원고를 만들지 않는다. 충돌은 잇기에서 따로 푼다.
            conflicts = {j for b in bundles(edits_by) if b.conflict for j in b.opinion_ids}
            edits_by = {j: edits for j, edits in edits_by.items() if j not in conflicts}
            for x in items:
                x.answers = answers
                self._move(x, SOLVING)

            step = self._stepper(ids)
            opinion, others = self._joined(ids)
            before = olds[0].submission if olds[0] and olds[0].status != UNSOLVED and not why else None
            for x in items:
                x.before = before
            try:
                r = solve(team.solver, self.doc, opinion, others, step, probe, reviewer=team.reviewer, lessons=team.lessons, answers=answers, before=before, moved=combine(edits_by, self.doc), clash=why, returning=returning)
            except Exception as e:  # noqa: BLE001 의견 하나의 오류가 다른 의견까지 멈추지 않게 한다
                known = isinstance(e, ModelError)
                if not known:
                    print(f"{opinion.id}를 풀다가 멈췄습니다: {type(e).__name__}: {e}")
                left = Submission(STUDENT, f"{'모델을 부르지 못해' if known else '처리하다가 오류가 나서'} 이 의견은 풀지 못했습니다.", todos=[Todo(f"직접 확인하기: {opinion.text}")])
                r = Result(opinion.id, left, UNSOLVED, [Issue("model", str(e) if known else "잠시 뒤에 「다시 풀기」를 눌러 주세요.")])
            if return_cut and not any(p.code == "return_outside" for p in r.issues):
                r = replace(r, issues=[Issue("return_outside", OUTSIDE_RETURN), *r.issues])
            changed_inputs = [e for j, (v, edits) in moved.items() if items[0].leans.get(j) != v for e in edits]
            unsafe_old = refresh and any(o and (o.status == ALREADY or kept_on(o, changed_inputs)) for o in olds)
            if r.status == UNSOLVED and not unsafe_old and all(o and o.status != UNSOLVED for o in olds):  # 근거가 무너진 already는 되살리지 않는다
                for x, old in zip(items, olds, strict=True):
                    assert old is not None
                    self._put(x, replace(old, issues=[Issue("kept", "다시 풀지 못해 앞의 답을 그대로 두었습니다."), *r.issues], steps=[*old.steps, *r.steps]))
                return
            leans = {j: moved[j][0] for j, edits in edits_by.items() if rests_on(self.doc, r, edits)}
            for x in items:
                x.leans = leans
            self._share(ids, r)

        lanes: list[tuple[set[str], list[list[str]]]] = []
        for ids in units:
            groups = {self.items[i].opinion.group for i in ids} - {""}
            lane = [ids]
            for g, members in lanes[:]:
                if g & groups:
                    lanes.remove((g, members))
                    groups |= g
                    lane.extend(members)
            lanes.append((groups, lane))
        rank = {i: n for n, i in enumerate(self.items)}

        def in_order(lane: tuple[set[str], list[list[str]]]) -> None:
            for ids in sorted(lane[1], key=lambda ids: min(rank[i] for i in ids)):
                work(ids)

        with ThreadPoolExecutor(self.workers) as pool:
            list(pool.map(in_order, lanes))

    def _stepper(self, ids: list[str]) -> Callable[[dict[str, Any]], None]:
        def step(s: dict[str, Any]) -> None:
            for i in ids:
                if "phase" in s:
                    self._move(self.items[i], s["phase"])
                else:
                    self.on({"type": "step", "opinion": i, "step": s})

        return step

    def _share(self, ids: list[str], r: Result) -> None:
        """합쳐 푼 답을 의견마다 나누어 준다."""
        for i in ids:
            self._put(self.items[i], replace(r, opinion_id=i, tied=[j for j in ids if j != i]))

    def _put(self, item: Item, r: Result) -> None:
        item.result, item.version = r, item.version + 1
        self._move(item, SETTLED)
        self.on({"type": "result", "opinion": item.opinion.id, "result": r, "version": item.version})

    # --- 잇기 ---

    def _settle(self, team: Team) -> None:
        """따로 푼 답을 맞춘다. 부딪친 의견은 합쳐서, 근거로 쓴 값이 바뀐 의견은 새 값으로 한 번 더 푼다."""
        clash = self._clashes()
        if clash:
            self._solve(team, [ids for ids, _ in clash], {ids[0]: why for ids, why in clash})
        refreshed: set[str] = set()
        for _ in range(ROUNDS):
            stale = [u for u in self._stale() if refreshed.isdisjoint(u)]
            if not stale:
                break
            refreshed.update(i for u in stale for i in u if (r := self.items[i].result) and (r.status == ALREADY or any(s.answer == SPOT_KEEP for s in r.submission.spots)))
            self._solve(team, stale, refresh=True)
        self._ask_left()
        for u in self._stale():
            for i in u:
                item = self.items[i]
                if (r := item.result) and r.status == ALREADY:
                    msg = "다른 의견에서 근거가 바뀌어 이미 반영됐는지 확인하지 못했습니다."
                    item.leans = {}
                    self._put(item, replace(r, status=UNSOLVED, submission=Submission(STUDENT, msg, todos=[Todo(f"직접 확인하기: {item.opinion.text}")]), issues=[Issue("already_stale", msg)]))
        self.links = links(self.doc, self.results)
        self.on({"type": "settled", "results": self.results, "links": self.links, "order": order(list(self.items), self.links)})

    def _bundles(self) -> list[Bundle]:
        return bundles(self._fixes([]), self.doc, {i: x.opinion.text for i, x in self.items.items()})

    def _clashes(self) -> list[tuple[list[str], str]]:
        """같은 자리를 다르게 고치거나, 풀어 보니 서로 어긋난다고 한 의견의 묶음과 모델에게 줄 설명."""
        sets = [set(b.opinion_ids) for b in self._bundles() if b.conflict]
        sets += [{i, *(j for j in x.result.submission.clashes if j in self.items)} for i, x in self.items.items() if x.result and x.result.status == ASK]
        merged: list[set[str]] = []
        for s in sets:
            s = {j for i in s for j in self._unit(i) if not self.items[j].paused}  # 다시 계산한 값은 학생이 정한 것이라 다시 풀지 않는다
            for m in [m for m in merged if m & s]:
                merged.remove(m)
                s |= m
            merged.append(s)
        out = []
        for s in merged:
            ids = [i for i in self.items if i in s]
            if len(ids) > 1 and ids != self._unit(ids[0]):
                out.append((ids, _clash_note([(self.items[i].opinion, self.items[i].result) for i in ids])))
        return out

    def _stale(self) -> list[list[str]]:
        """근거로 쓴 값을 다른 의견이 그 뒤에 고친 의견."""
        units = [u for i in self.items if (u := self._unit(i))[0] == i and not self.items[i].paused]
        return [u for u in units if {j: self.items[j].version for j in self._under(u)} != self.items[u[0]].leans]

    def _ask_left(self) -> None:
        """합쳐 풀어도 남은 충돌은 코드가 여쭤보기로 넘긴다."""
        for b in self._bundles():
            ids = [i for i in b.opinion_ids if not self.items[i].paused]
            if not b.conflict or not ids:
                continue
            said = " ".join(f"「{self.items[i].opinion.text}」" for i in b.opinion_ids)
            sub = Submission(ASK, f"{', '.join(map(_no, b.opinion_ids))} 의견이 같은 자리를 서로 다르게 고치게 됩니다.", question=f"주신 의견 {said}를 함께 반영하려니 서로 어긋납니다. {b.conflict} 어느 쪽으로 고치면 될까요?")
            for i in ids:
                old = self.items[i].result
                assert old is not None
                self._put(self.items[i], replace(old, submission=sub, status=ASK, issues=[Issue("conflict", b.conflict)], doubts=[], tied=[j for j in ids if j != i]))

    # --- 사람의 차례 ---

    def ready(self, opinion_id: str) -> tuple[Item, Result]:
        item = self.items.get(opinion_id)
        if item is None:
            raise FlowError("없는 의견입니다.")
        if item.state not in (SETTLED, CLOSED) or item.result is None:
            raise FlowError("아직 풀고 있는 의견입니다. 끝난 뒤에 다시 해 주세요.")
        return item, item.result

    def say(self, team: Team, opinion_id: str, by: str, text: str) -> list[str]:
        """교수님의 답이나 돌려보낸 이유를 받아 다시 푼다. 다시 푼 의견의 번호를 돌려준다."""
        item, result = self.ready(opinion_id)
        if by not in (PROFESSOR, WRITER, RETURNED):
            raise FlowError("누구의 답인지 알 수 없습니다.")
        if not text.strip():
            raise FlowError("내용을 적어 주세요.")
        if item.paused:
            raise FlowError("다시 계산한 값으로 고친 의견입니다. 값을 고쳐 넣어 주세요.")
        reason, cut = screen_return(text.strip()) if by == RETURNED else (text.strip(), False)
        answer, seen = Answer(by, reason, opinion_id), self._versions()
        unit = self._unit(opinion_id)
        if cut and not reason:
            # 수정안은 바꾸지 않되, 동의하지 않은 학생 대신 승인하지 않는다. 옛 승인은 버전으로 푼다.
            for i in unit:
                x, old = self.ready(i)
                msg = f"{OUTSIDE_RETURN} 수정안은 그대로 두었습니다. 원하지 않으면 「반영하지 않기」를 선택해 주세요."
                self._put(x, replace(old, issues=[Issue("return_outside", msg), *(p for p in old.issues if p.code != "return_outside")]))
                for following in self.items.values():  # 값은 그대로라 의존하는 다른 의견을 다시 부르지 않는다
                    if following.leans.get(i) == seen[i]:
                        following.leans[i] = x.version
            return self._changed(seen)
        for i in unit:  # 합쳐 푼 의견은 답 하나로 함께 푼다
            self.items[i].answers = [*self.items[i].answers, answer]
        self._solve(team, [unit], returning=by == RETURNED, return_cut=cut)
        self._settle(team)
        return self._changed(seen)

    def _versions(self) -> dict[str, int]:
        return {i: x.version for i, x in self.items.items()}

    def _changed(self, seen: dict[str, int]) -> list[str]:
        return [i for i, x in self.items.items() if x.version != seen[i]]

    def retry(self, team: Team, opinion_id: str) -> list[str]:
        """풀지 못한 의견을 처음부터 다시 푼다. 다시 푼 의견의 번호를 돌려준다."""
        _, result = self.ready(opinion_id)
        if result.status != UNSOLVED:
            raise FlowError("풀지 못한 의견만 다시 풀 수 있습니다.")
        seen = self._versions()
        self._solve(team, [self._unit(opinion_id)])
        self._settle(team)
        return self._changed(seen)

    def sheet(self, opinion_id: str) -> list[Row]:
        """분석을 다시 한 뒤 채울 값의 표."""
        item, result = self.ready(opinion_id)
        sub = item.paused or result.submission
        if not sub.reanalysis:
            raise FlowError("다시 계산한 값을 넣는 의견이 아닙니다.")
        ids = self._unit(opinion_id)
        given = {spot: new for i, x in self.items.items() if i not in ids for a in x.answers if a.about == i for spot, new in a.values}
        return [replace(r, given=given.get(r.id, "")) for r in rows(self.doc, sub)]

    def fill(self, opinion_id: str, values: dict[str, str | None]) -> tuple[Submission, Result]:
        """채운 값을 코드로 확인한다. 모델을 부르지 않는다. 받을 수 없으면 RecountError나 FlowError."""
        self.sheet(opinion_id)
        item, result = self.ready(opinion_id)
        paused = item.paused or result.submission
        ids = self._unit(opinion_id)
        opinion, others = self._joined(ids)
        kept = [a for a in item.answers if not a.values]
        sub, answer, calcs = fill(self.doc, opinion, paused, values, f"a{len(kept) + 1}")
        ctx = Context(self.doc, opinion, calcs, can_write=write_probe(self.src, self.doc), heard="\n".join(o.text for o in others), answers=[*kept, answer])
        checked = check(ctx, sub, check_derived=False, check_read=False)  # 값 채우기는 모델이 원고를 읽는 단계가 아니다
        if checked.issues:  # 합계가 맞지 않는 값처럼 학생이 고쳐야 하는 것
            raise FlowError("\n".join(plain(self.doc, i.message) for i in checked.issues))
        done = replace(checked.submission, todos=[*checked.submission.todos, *(Todo(n) for n in checked.notes)])
        ctx.recounted = tuple(done.edits)
        return paused, Result(opinion_id, done, FIX, context=ctx)

    def recount(self, team: Team, opinion_id: str, values: dict[str, str | None]) -> list[str]:
        """다시 계산한 값은 코드가 넣고, 그 값에 맞춰 고칠 글만 에이전트가 마무리한다. 모델은 넣은 값을 바꿀 수 없다."""
        paused, base = self.fill(opinion_id, values)
        ids, seen = self._unit(opinion_id), self._versions()
        for i in ids:
            self.items[i].answers, self.items[i].paused, self.items[i].leans = base.context.answers, paused, {}
        r = self._finish_words(team, ids, base)
        fixes = [e for i, x in self.items.items() if i not in ids and x.result and x.result.status == FIX for e in x.result.submission.edits]
        told = elsewhere(self.doc, base.submission, [*r.submission.edits, *fixes])
        self._share(ids, replace(r, submission=replace(r.submission, todos=[*r.submission.todos, *told])))
        self._settle(team)
        return self._changed(seen)

    def _finish_words(self, team: Team, ids: list[str], base: Result) -> Result:
        opinion, others = self._joined(ids)
        step = self._stepper(ids)
        for i in ids:
            self._move(self.items[i], SOLVING)
        try:
            r = solve(team.solver, self.doc, opinion, others, step, base.context.can_write, reviewer=team.reviewer, lessons=team.lessons, answers=base.context.answers, before=self.items[ids[0]].paused, base=base, held=[(bare(j), e) for j, edits in self._fixes(ids).items() for e in edits])
        except Exception as e:  # noqa: BLE001 글을 마무리하지 못해도 학생이 넣은 값은 잃지 않는다
            if not isinstance(e, ModelError):
                print(f"{opinion.id}를 마무리하다가 멈췄습니다: {type(e).__name__}: {e}")
            r = None
        if r is not None and r.status == FIX:
            return r
        left = Todo("새 값과 맞지 않게 된 글이 있는지 확인하기. 값은 모두 넣었지만 글은 마무리하지 못했습니다.", auto=True)
        done = replace(base.submission, todos=[left, *base.submission.todos])
        return replace(base, submission=done, reviewed=False, steps=r.steps if r is not None else [])

    # --- 마무리 ---

    def finish(self, out: Path, approved: dict[str, int]) -> Outcome:
        """승인한 것만 파일로 만든다. approved는 의견 번호와, 승인할 때 본 수정안의 판 번호다."""
        for i, version in approved.items():
            item, result = self.ready(i)
            if result.status not in (FIX, ALREADY):
                raise FlowError(f"{_no(i)} 의견에는 승인할 수정안이 없습니다.")
            if version != item.version:
                raise FlowError(f"{_no(i)} 의견은 승인한 뒤에 다시 풀었습니다. 바뀐 수정안을 확인하고 다시 승인해 주세요.")
        for i in approved:
            alone = [j for j in self.items[i].leans if j not in approved]
            if alone:
                raise FlowError(f"{_no(i)} 의견은 {_no(alone[0])} 의견에서 고친 값으로 풀었습니다. {_no(alone[0])} 의견과 함께 승인하거나, {_no(i)} 의견의 승인을 풀어 함께 빼 주세요.")
        stale: list[str] = []
        for i in approved:
            r = self.items[i].result
            assert r is not None
            under = {j: edits for j, edits in self._under(self._unit(i)).items() if j in approved}
            try:
                moved = combine(under, self.doc)
            except ValueError as e:
                raise FlowError(f"함께 승인한 수정이 서로 어긋납니다. {e}") from None
            wrong = {x.code for x in recheck(replace(r.context, moved=moved), r).issues} if r.context and (moved or r.status == ALREADY) else set()
            if wrong - {"told_number"}:
                raise FlowError(f"{_no(i)} 의견은 다른 의견이 고치기 전의 값을 근거로 씁니다. 돌려보내서 새 값으로 다시 풀어 주세요.")
            if wrong:  # 원고에 들어가는 글은 맞고 설명만 옛값이다. 막지 않고 알린다
                stale.append(f"({_no(i)}) 이 의견의 설명에는 다른 의견이 바꾸기 전의 값이 적혀 있습니다. 수정대조표를 내기 전에 고쳐 적어 주세요.")
        for i in self.items:
            self.ready(i)
        waiting = [f"({_no(x.after)}) {x.why}" for x in self.links if x.after in approved]
        done = finalize(self.src, out, self.doc, self.opinions, self.results, set(approved), more=[*waiting, *stale])
        for item in self.items.values():
            self._move(item, CLOSED)
        return done

    # --- 이어하기 파일 ---

    def save(self, path: Path, *, spent: float = 0.0, cost: float = 0.0) -> None:
        """며칠 뒤 교수님의 답이나 새 값을 받아 이어서 할 수 있게 원고와 진행 상태를 한 파일에 담는다."""
        for i in self.items:
            self.ready(i)
        raw = self.src.read_bytes()
        state = {
            "version": FILE_VERSION,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "name": self.doc.name,
            "spent": spent,
            "cost": cost,
            "opinions": [asdict(o) for o in self.opinions],
            "items": {i: {"state": x.state, "version": x.version, "leans": x.leans, "answers": [asdict(a) for a in x.answers], "paused": x.paused and x.paused.to_dict(), "result": x.result and _pack(x.result)} for i, x in self.items.items()},
        }
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("원고.docx", raw)
            z.writestr("상태.json", json.dumps(state, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path, src: Path, on: Event = lambda _: None, workers: int = 3) -> Flow:
        """저장한 것을 연다. 파일은 누가 고쳤을 수 있으므로 승인한 수정은 마무리에서 처음부터 다시 검사한다."""
        try:
            with zipfile.ZipFile(path) as z:
                entries = z.infolist()
                if sum(i.file_size for i in entries) > MAX_UNZIPPED or any(i.flag_bits & 1 for i in entries):
                    raise ValueError
                raw, state = z.read("원고.docx"), json.loads(z.read("상태.json"))
            _state_text(state)
            if state["version"] != FILE_VERSION or hashlib.sha256(raw).hexdigest() != state["sha256"]:
                raise ValueError
            src.write_bytes(raw)
            flow = cls(src, read_docx(src), on, workers)
            flow.doc.name = str(state["name"])
            spent, cost = state.get("spent", 0.0), state.get("cost", 0.0)
            if any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in (spent, cost)) or cost < spent:
                raise ValueError
            flow.saved_spent, flow.saved_cost = float(spent), float(cost)
            flow.opinions = [Opinion(**{**o, "spans": [tuple(s) for s in o["spans"]]}) for o in state["opinions"]]
            by_id = {o.id: o for o in flow.opinions}
            if len(by_id) != len(flow.opinions) or any(ref is not None and flow.doc.get(ref) is None for o in flow.opinions for ref in (o.block_id, o.until)):
                raise ValueError
            for i, x in state["items"].items():
                if type(x["version"]) is not int or x["version"] < 1 or not isinstance(x["leans"], dict) or any(
                    not isinstance(j, str) or j not in state["items"] or j == i or type(version) is not int or version < 1
                    for j, version in x["leans"].items()
                ):
                    raise ValueError
                together = [by_id[j] for j in state["items"] if j == i or j in x["result"]["tied"]]
                answers = [_answer(a) for a in x["answers"]]
                for a in answers:
                    for spot in [*(s for s, _ in a.values), *a.kept]:
                        block, start, end = re.fullmatch(r"(.+):([0-9]{1,10})-([0-9]{1,10})", spot).groups()
                        b = flow.doc.get(block)
                        if b is None or not 0 <= int(start) <= int(end) <= len(b.text):
                            raise ValueError
                paused = _saved_submission(flow.doc, x["paused"]) if x["paused"] is not None else None
                result = replace(_unpack(flow, joined(together), x["result"], paused, answers), opinion_id=i)
                if any(issue.code == "saved_calculation" for issue in result.issues):
                    paused = None
                flow.items[i] = Item(by_id[i], x["state"], result, answers, x["version"], paused, leans=x["leans"])
            if set(flow.items) != {o.id for o in flow.opinions if o.is_request} or any(x.state not in (SETTLED, CLOSED) for x in flow.items.values()):
                raise ValueError
            flow.links = links(flow.doc, flow.results)
            return flow
        except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError, RecursionError, NotImplementedError, zlib.error, zipfile.BadZipFile) as e:
            raise FlowError("이어하기 파일을 읽지 못했습니다. 아차차에서 저장한 파일인지 확인해 주세요.") from e


def _no(opinion_id: str) -> str:
    return bare(opinion_id) + "번"


def _clash_note(solved: list[tuple[Opinion, Result | None]]) -> str:
    """합쳐 푸는 까닭과 앞에서 따로 낸 답."""
    lines = []
    for o, r in solved:
        assert r is not None
        s = r.submission
        did = " / ".join(f"[{e.block_id}] 「{e.old}」 → 「{e.new}」" for e in s.edits) or s.question or s.reason
        lines.append(f"- {_no(o.id)} 「{o.text}」: {s.decision}. {did}")
    return (
        "위 의견에는 교수님의 말이 여럿 들어 있다. 따로 풀었더니 서로 어긋나서 하나로 합쳐 푼다. 앞에서 따로 낸 답:\n" + "\n".join(lines) + "\n"
        "- 모두 만족하는 답이 있으면 그 답을 낸다. 같은 자리는 마지막에 남을 글 하나로 한 번만 고치고, 따로 낸 답에 있던 맞는 수정은 빠뜨리지 않는다.\n"
        "- 하나를 따르면 다른 하나를 어기게 될 때만 ask로 하고, 무엇과 무엇 가운데 고르면 되는지 질문 하나로 쓴다."
    )


def _pack(r: Result) -> dict[str, Any]:
    c = r.context
    ctx = c and {
        "calcs": {k: {**asdict(v), "result": str(v.result)} for k, v in c.calcs.items()},
        "read": sorted(c.read),
        "searched": sorted(c.searched),
        "heard": c.heard,
        "answers": [asdict(a) for a in c.answers],
        "moved": [asdict(e) for e in c.moved],
    }
    return {
        "submission": r.submission.to_dict(),
        "status": r.status,
        "issues": [asdict(i) for i in r.issues],
        "attempts": r.attempts,
        "steps": r.steps,
        "reviewed": r.reviewed,
        "doubts": [asdict(o) for o in r.doubts],
        "tied": r.tied,
        "context": ctx,
    }


def _state_text(state: Any, depth: int = 0) -> None:
    if depth > 64:
        raise ValueError
    if isinstance(state, str) and re.search(r"[\ud800-\udfff]", state):
        raise ValueError
    if isinstance(state, dict):
        for key, value in state.items():
            _state_text(key, depth + 1)
            _state_text(value, depth + 1)
    elif isinstance(state, list):
        for value in state:
            _state_text(value, depth + 1)


def _saved_submission(doc: Document, data: dict[str, Any]) -> Submission:
    s = _submission(data)
    for e in s.edits:
        b = doc.get(e.block_id)
        if b is None or not 0 <= e.start <= e.end <= len(b.text):
            raise ValueError
    return s


def _unpack(flow: Flow, opinion: Opinion, d: dict[str, Any], paused: Submission | None = None, answers: Sequence[Answer] = ()) -> Result:
    c, ctx = d["context"], None
    wrong_calc = False
    if d["status"] != UNSOLVED and not isinstance(c, dict):
        raise ValueError
    if c:
        ctx = Context(flow.doc, opinion, {}, set(c["read"]), c["heard"], write_probe(flow.src, flow.doc), [_answer(a) for a in c["answers"]], [_edit(e) for e in c["moved"]], searched=set(c.get("searched", [])))
        tools = Tools(ctx)
        restored = {}
        if paused is not None and ctx.answers == list(answers) and answers:
            try:
                generated, restored = restore_fill(flow.doc, opinion, paused, answers[-1], f"a{len(answers)}")
                ctx.recounted = tuple(combine({"재계산": generated.edits}, flow.doc))
            except ValueError:
                wrong_calc = True
        # 저장된 번호 순서대로 도구를 다시 실행한다. 앞선 계산을 쓰면 재검사한 값만 보인다.
        for key, saved in c["calcs"].items():
            inputs = [Source(**s) for s in saved["inputs"]]
            if key in restored:
                found = restored[key]
                if found.inputs == inputs:
                    ctx.calcs[key] = found
            elif key.startswith("count") and all(s.kind == "block" for s in inputs):
                tools.run("count", {"of": "원고의 자리", "ids": [s.ref for s in inputs]})
            elif key.startswith("calc"):
                tools.run("calc", {"expression": saved["expression"], "inputs": [asdict(s) for s in inputs]})
            found = ctx.calcs.get(key)
            try:
                matches = found is not None and found.expression == saved["expression"] and found.result == Decimal(saved["result"])
            except (InvalidOperation, TypeError):
                matches = False
            if not matches:
                wrong_calc = True
                break
        wrong_calc |= not restored.keys() <= ctx.calcs.keys()
    issues, doubts = [Issue(**i) for i in d["issues"]], [Objection(**o) for o in d["doubts"]]
    steps = d["steps"]
    if not isinstance(steps, list) or (not steps and d["status"] != UNSOLVED):
        raise ValueError
    for step in steps:
        if not isinstance(step["note"], str) or not isinstance(step["calls"], list) or not isinstance(step["turn"], int) or not all(isinstance(step[k], (int, float)) for k in ("seconds", "cost")):
            raise ValueError
        for call in step["calls"]:
            if not isinstance(call["tool"], str) or not isinstance(call["args"], dict) or not isinstance(call["result"], str):
                raise ValueError
    if wrong_calc:
        message = "저장된 계산이 원고와 맞지 않습니다. 이 의견을 다시 풀어 주세요."
        return Result(opinion.id, Submission(UNSOLVED, message), UNSOLVED, [Issue("saved_calculation", message)], context=replace(ctx, calcs={}), tied=d["tied"])
    return Result(opinion.id, _saved_submission(flow.doc, d["submission"]), d["status"], issues, None, d["attempts"], steps, ctx, d["reviewed"], None, doubts, d["tied"])


def _answer(d: dict[str, Any]) -> Answer:
    return Answer(d["by"], d["text"], d["about"], tuple((s, new) for s, new in d["values"]), tuple(d["kept"]))


def _edit(d: dict[str, Any]) -> Edit:
    return Edit(**{**d, "sources": [Source(**s) for s in d["sources"]]})


def _submission(d: dict[str, Any]) -> Submission:
    lists = {"changes": Change, "spots": SpotAnswer, "quotes": Quote, "todos": Todo}
    return Submission(**{**d, "basis": Source(**d["basis"]) if d.get("basis") else None, "edits": [_edit(e) for e in d["edits"]], **{k: [make(**x) for x in d[k]] for k, make in lists.items()}})


__all__ = ["Flow", "FlowError", "FinalizeError", "Item", "Team"]
