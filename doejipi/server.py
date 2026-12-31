"""내 컴퓨터에서만 여는 화면. 원고와 기록은 임시 폴더에 두고, 지우기를 누르거나 끄면 사라진다.

  uv run python -m doejipi.server
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import math
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import lessons as L
from .docx_read import DocxReadError, read_docx
from .find import caption_of
from .flow import SETTLED, Flow, FlowError, Item, NoOpinions, Team
from .limits import MAX_FEEDBACK_CHARS, MAX_OPINIONS, MAX_REPLAYS
from .links import order
from .models import (
    Budget,
    BudgetExceeded,
    ClaudeCLI,
    CodexCLI,
    Message,
    Model,
    ModelError,
    OpenAIModel,
    Recorded,
    Reply,
)
from .pipeline import (
    REPORT,
    REVISED,
    FinalizeError,
    groups,
    humanize,
    plain,
    place,
    unread_places,
    unsolved_reason,
)
from .recount import RecountError
from .schema import FIX, PROFESSOR, RETURNED, UNSOLVED, WRITER, Answer, Document, Opinion, Result, Source, Submission
from .verify import copies_prompt

ROOT = Path(__file__).resolve().parent.parent
WEB, EXAMPLE = ROOT / "web", ROOT / "example"
RESUME = "이어하기.doejipi"
MODEL = "gpt-6.1-terra"  # 기본 모델. 고른 까닭과 한계는 README의 「모델 비교」
BUDGET = 3.0  # 원고 하나에 쓸 수 있는 달러
TOTAL_SPENT = "이 서버에서 쓸 수 있는 금액을 모두 썼습니다. 서버를 껐다 켠 뒤 이어하기 파일로 계속해 주세요."
PUBLIC_SPENT = "이 공개 서버에서 쓸 수 있는 금액을 모두 썼습니다. 내려받아 내 컴퓨터에서 이어하기 파일로 계속해 주세요."
ALL_BUSY = "지금 다른 원고를 처리하고 있습니다. 끝난 뒤 다시 시작해 주세요."
PACE, LONGEST = 0.03, 0.35  # 예시를 재생할 때 실제 걸린 시간에 곱하는 수와 한 답에 쓰는 가장 긴 시간(초)
MAX_MB = 50  # 45MB 원고로 재서 정했다. 압축을 푼 크기는 docx_read.MAX_UNZIPPED가 따로 막는다
MAX_UPLOAD = MAX_MB * 1024 * 1024
PUBLIC_MB = 3  # 공개 서버는 요청 하나를 4.5MB까지 받는다. base64로 늘어나는 만큼 뺀다
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml", ".webp": "image/webp", ".png": "image/png", ".txt": "text/plain; charset=utf-8"}
SAFE = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class Bad(Exception):
    """화면에 그대로 보여 줄 오류."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class PromptEcho(RuntimeError):
    """서비스 장애처럼 예전 검토 답으로 되돌려 쓰면 안 되는 응답 검사 실패."""

    def __init__(self) -> None:
        super().__init__("모델 답을 확인할 수 없습니다. 이 의견을 다시 풀어 주세요.")


# --- 화면에 보낼 자료 ---



def _js(text: str, at: int | None) -> int | None:
    """파이썬의 글자 위치를 브라우저의 글자 위치(UTF-16)로 바꾼다."""
    return None if at is None else len(text[:at].encode("utf-16-le")) // 2


def _span(doc: Document, block_id: str | None, start: int | None, end: int | None) -> dict[str, Any]:
    b = doc.get(block_id) if block_id else None
    text = b.text if b else ""
    return {"block": block_id, "start": _js(text, start), "end": _js(text, end)}


def memo_place(doc: Document, o: Opinion) -> str | None:
    """메모가 달린 자리. 여러 문단에 걸쳐 있으면 끝도 알린다."""
    if not o.block_id:
        return None
    return place(doc, o.block_id) + (f"부터 {place(doc, o.until)}까지" if o.until else "")


def document_view(doc: Document) -> dict[str, Any]:
    tables = dict.fromkeys(b.table for b in doc.blocks if b.table)
    return {
        "name": doc.name,
        "captions": {t: cap.id for t in tables if (cap := caption_of(doc, t))},
        "blocks": [{"id": b.id, "kind": b.kind, "text": b.text, "number": b.number, "level": len(b.section), "table": b.table, "row": b.row, "col": b.col} for b in doc.blocks],
        "comments": [_span(doc, c.block_id, c.start, c.end) for c in doc.comments if not c.done],
        "resolved": sum(c.done for c in doc.comments),
        "unread": [{"kind": k, "count": len(v), "near": list(dict.fromkeys(v))[:5]} for k, v in unread_places(doc).items()],
    }


def _call_line(doc: Document, call: dict[str, Any]) -> dict[str, Any]:
    tool, args, result = call["tool"], call["args"], str(call["result"])
    line: dict[str, Any] = {"tool": tool, "ok": True}
    if tool == "outline":
        line["text"] = "차례와 표 제목을 봤습니다"
    elif tool == "read":
        wanted = args.get("section") or args.get("from") or args.get("ids") or ""
        names = [str(x) for x in wanted] if isinstance(wanted, list) else [str(wanted)]
        shown = ", ".join(dict.fromkeys(humanize(doc, n) for n in names[:4]))
        line["text"] = "남은 범위를 이어 읽었습니다" if args.get("unread") is True else f"읽기: {shown}{f' 외 {len(names) - 4}곳' if len(names) > 4 else ''}{'부터' if args.get('from') else ''}"
    elif tool == "find":
        olds = [str(c.get("old") or c.get("what") or "") for c in args.get("changes") or [] if isinstance(c, dict)]
        m = re.match(r"찾은 자리 (\d+)곳", result)
        line["text"] = f"찾기: {', '.join(f'「{o}」' for o in olds)}{f' → {m[1]}곳' if m else ''}"
    elif tool == "calc":
        line["text"] = "계산: " + (result.split(": ", 1)[1] if re.match(r"calc\d+: ", result) else str(args.get("expression", "")))
        line["ok"] = result.startswith("calc")
    elif tool == "review":
        line["text"] = result
    elif tool == "reading":
        ways = [humanize(doc, w) for w in args["ways"]]
        line["text"] = f"답을 보지 않고 의견만 읽었습니다. 의견대로 하는 길: {len(ways)}가지{', 하나로 정해 주는 글이 있음' if args['basis'] else ''}"
        if len(ways) > 1:
            line["detail"] = [f"({i}) {w}" for i, w in enumerate(ways, 1)]
    elif tool == "submit":
        line["ok"] = result == "통과"
        line["text"] = "제출한 답이 코드 검사를 통과했습니다" if line["ok"] else "코드 검사가 제출한 답을 돌려보냈습니다"
        if not line["ok"]:
            detail = plain(doc, "\n".join(result.split("\n")[1:]) or result).split("\n")
            line["detail"] = [call.get("unread_hint") or "아직 읽지 못한 범위가 있습니다." if "아래 범위가 남았습니다:" in s else s
                              for s in detail if not s.startswith('read {"unread": true}')]
    else:
        line.update(text=f"없는 도구를 불렀습니다: {tool}", ok=False)
    if tool in ("read", "find"):  # 화면에서 읽거나 찾은 문단을 표시한다
        line["blocks"] = [i for i in dict.fromkeys(re.findall(r"^- ([^\s:]+):\d" if tool == "find" else r"\[([a-z0-9]+)\]", result, re.M)) if doc.get(i)]
    return line


def step_view(doc: Document, step: dict[str, Any]) -> dict[str, Any]:
    out = {"turn": step["turn"], "by": step.get("by", "solver"), "note": humanize(doc, step["note"]), "calls": [_call_line(doc, c) for c in step["calls"]], "seconds": round(step["seconds"], 1), "cost": step["cost"]}
    checked = step.get("checked_drops", [])
    if checked:
        out.update(note="", checked_drops=list(dict.fromkeys(checked)))  # 버린 지적을 검토자의 메모로 다시 보이지 않는다
    if "objections" in step:
        out |= {"objections": [_objection_view(doc, o) for o in step["objections"]], "dropped": max(0, len(step["dropped"]) - len(checked))}
    return out


def _objection_view(doc: Document, o: dict[str, Any]) -> dict[str, Any]:
    known = doc.get(o["block_id"]) is not None
    return {"kind": o["kind"], "block": o["block_id"] if known else None, "where": place(doc, o["block_id"]) if known else "교수님 피드백", "quote": o["quote"], "why": humanize(doc, o["why"]), "should": o["should"]}


def _at(doc: Document, spot: str) -> dict[str, Any]:
    """"p7:3-7"처럼 적은 자리."""
    block_id, _, span = spot.rpartition(":")
    start, _, end = span.partition("-")
    return {**_span(doc, block_id, int(start), int(end)), "where": place(doc, block_id)}


def _spot_text(doc: Document, spot: str) -> str:
    block_id, _, span = spot.rpartition(":")
    start, _, end = span.partition("-")
    b = doc.get(block_id)
    return b.text[int(start) : int(end)] if b else ""


def answer_view(doc: Document, a: Answer) -> dict[str, Any]:
    return {"by": a.by, "text": a.text, "about": a.about, "values": [{"where": _at(doc, s)["where"], "old": _spot_text(doc, s).lstrip("= "), "new": new} for s, new in a.values]}


def _revised(doc: Document, r: Result) -> dict[str, Any] | None:
    """검토를 받고 답이 달라졌으면 앞의 답. 학생이 견주어 볼 수 있게 한다."""
    b, s = r.before_review, r.submission

    def told(x: Submission) -> tuple[Any, ...]:
        return x.decision, sorted((e.block_id, e.start, e.end, e.new) for e in x.edits), x.question

    if b is None or told(b) == told(s):
        return None
    return {"status": b.decision, "reason": humanize(doc, b.reason), "question": b.question, "edits": [{"where": place(doc, e.block_id), "old": e.old, "new": e.new} for e in b.edits]}


def _source_view(doc: Document, s: Source, r: Result) -> dict[str, Any]:
    if s.kind == "block":
        b = doc.get(s.ref)
        return {"kind": "block", "block": s.ref, "where": place(doc, s.ref), "text": b.text if b else "", "value": s.value}
    if s.kind == "calc":
        c = r.context.calcs.get(s.ref) if r.context else None
        return {"kind": "calc", "where": "계산", "text": f"{c.expression} = {round(c.result, 6).normalize():f}" if c else "", "value": s.value}
    if s.kind == "answer":
        a = _answer_of(r, s.ref)
        return {"kind": "answer", "where": {"professor": "교수님의 답", "student": "학생이 알려 준 값"}.get(a.by, "받은 답") if a else "받은 답", "text": a.text if a and not a.values else "", "value": s.value}
    return {"kind": "feedback", "where": "교수님 피드백", "text": r.context.opinion.text if r.context else "", "value": s.value}


def _answer_of(r: Result, ref: str) -> Answer | None:
    answers = r.context.answers if r.context else []
    return answers[int(ref[1:]) - 1] if re.fullmatch(r"a[1-9]\d*", ref) and int(ref[1:]) <= len(answers) else None


def result_view(doc: Document, r: Result, item: Item | None = None) -> dict[str, Any]:
    s = r.submission
    order = {b.id: i for i, b in enumerate(doc.blocks)}
    spots = []
    for a in s.spots:
        m = re.fullmatch(r"(.+):(\d+)-(\d+)", a.spot_id)
        b = doc.get(m[1]) if m else None
        if m and b:
            start, end = int(m[2]), int(m[3])
            spots.append({**_span(doc, b.id, start, end), "text": b.text[start:end], "answer": a.answer, "reason": humanize(doc, a.reason), "where": place(doc, b.id)})
    return {
        "id": r.opinion_id,
        "status": r.status,
        "reason": humanize(doc, s.reason),
        **({"unsolved_reason": unsolved_reason(doc, r)} if r.status == UNSOLVED else {}),
        "edits": [{**_span(doc, e.block_id, e.start, e.end), "old": e.old, "new": e.new, "where": place(doc, e.block_id), "sources": [_source_view(doc, x, r) for x in e.sources]} for e in (sorted(s.edits, key=lambda e: (order[e.block_id], e.start)) if r.status == FIX else [])],
        "spots": spots,
        "quotes": [{"block": q.block_id, "text": q.text, "where": place(doc, q.block_id)} for q in s.quotes],
        "question": s.question,
        "ways": [humanize(doc, w) for w in s.ways],
        "basis": _source_view(doc, s.basis, r) if s.basis else None,
        "todos": [{"text": humanize(doc, t.text), "places": [{"block": b, "where": place(doc, b)} for b in t.block_ids if doc.get(b)]} for t in s.todos],
        "issues": list(dict.fromkeys(plain(doc, i.message) for i in r.issues)),
        "attempts": r.attempts,
        "version": item.version if item else 1,
        "reanalysis": bool(s.reanalysis),
        "recounted": bool(item and item.paused),
        "reviewed": r.reviewed,
        "doubts": [_objection_view(doc, asdict(o)) for o in r.doubts],
        "revised": _revised(doc, r),
        "tied": r.tied,
        "leans": list(item.leans) if item else [],
        "answers": [answer_view(doc, a) for a in (item.answers if item else [])],
    }


# --- 실행 하나 ---

class ServerBudget(Budget):
    spent_out = TOTAL_SPENT

    def _over(self) -> BudgetExceeded:
        return BudgetExceeded(self.spent_out)

    def exhausted(self) -> bool:
        with self._changed:
            return self._blocked or self._spent >= self._limit


class DocumentBudget(Budget):
    """모델을 부르기 전에 원고 장부와 서버 장부 양쪽에 금액을 잡는다."""

    def __init__(self, limit: float, total: ServerBudget | None):
        super().__init__(limit)
        self.total = total

    def hold(self, worst: float, timeout: float = 360) -> None:
        super().hold(worst, timeout)
        if self.total is not None:
            try:
                self.total.hold(worst, timeout)
            except BaseException:
                super().settle(worst, 0.0)
                raise

    def settle(self, worst: float, actual: float) -> None:
        try:
            super().settle(worst, actual)
        finally:
            if self.total is not None:
                self.total.settle(worst, actual)

    def restore(self, spent: float) -> None:
        # 다시 연 원고의 남은 예산만 복원한다. 서버 장부는 파일로 바뀌지 않는다.
        self._spent = Decimal(str(spent))


class Paced:
    """저장한 답을 재생할 때 실제보다 빠르게, 그러나 눈으로 따라갈 수 있게 보낸다. 사용자가 과정을 건너뛰면 기다리지 않는다."""

    def __init__(self, inner: Model, run: Run, scale: float, most: float):
        self.inner, self.name, self.run, self.scale, self.most = inner, inner.name, run, scale, most

    def complete(self, system: str, messages: list[Message]) -> Reply:
        reply = self.inner.complete(system, messages)
        with self.run.cond:
            self.run.cond.wait_for(lambda: self.run.hurry or self.run.deleted, min(reply.seconds * self.scale, self.most))
        return reply


class Meter:
    """접수와 실패한 의견까지, 모델을 부를 때마다 든 돈을 더한다."""

    def __init__(self, inner: Model, run: Run):
        self.inner, self.name, self.run = inner, inner.name, run
        self.settings = getattr(inner, "settings", {})

    def complete(self, system: str, messages: list[Message]) -> Reply:
        with self.run.cond:
            if self.run.deleted:
                raise ModelError("지운 원고입니다.")
        if not self.run.replay and self.run.total is not None and self.run.total.exhausted():
            raise BudgetExceeded(self.run.total.spent_out)
        reply = None
        try:
            reply = self.inner.complete(system, messages)
            return reply
        finally:
            with self.run.cond:
                if reply is not None and getattr(self.inner, "budget", None) is not self.run.budget:
                    self.run.unbilled += reply.cost
                self.run.cost = self.run.budget.spent + self.run.unbilled


class CheckedReply:
    """지시문을 되풀이한 답은 기록하거나 모델 도구에 넘기기 전에 버린다."""

    def __init__(self, inner: Model):
        self.inner, self.name = inner, inner.name
        self.settings = getattr(inner, "settings", {})

    def complete(self, system: str, messages: list[Message]) -> Reply:
        for _ in range(2):
            reply = self.inner.complete(system, messages)
            if not copies_prompt(system, reply.text):
                return reply
        raise PromptEcho()


class Run:
    """원고 하나. 모델은 들고 있지 않고, 일을 시킬 때마다 받는다."""

    def __init__(self, home: Path, replay: bool, script: dict[str, Any] | None = None, lessons: list[L.Lesson] | None = None, *, budget: float = BUDGET, total: ServerBudget | None = None, slots: threading.BoundedSemaphore | None = None):
        self.id = secrets.token_hex(8)
        self.home = home / self.id
        self.home.mkdir(parents=True)
        self.src = self.home / "원고.docx"
        self.replay, self.script, self.lessons = replay, script or {}, lessons or []
        self.events: list[dict[str, Any]] = []
        self.busy = self.deleted = self.hurry = False
        self.cost = self.unbilled = 0.0
        self.total, self.slots = total, slots
        self.budget = DocumentBudget(budget, total)
        self.began = self.last_used = time.monotonic()
        self.cond = threading.Condition()
        self.lock = threading.Lock()
        self.lesson_lock = threading.Lock()  # 같은 원고의 교훈 생성은 한 건만 진행한다
        self.flow: Flow

    def open(self, name: str, data: bytes) -> None:
        self.src.write_bytes(data)
        self.flow = Flow(self.src, read_docx(self.src), self._on)
        self.flow.doc.name = name

    def resume(self, data: bytes) -> None:
        saved = self.home / RESUME
        saved.write_bytes(data)
        self.flow = Flow.load(saved, self.src, self._on)
        self.budget.restore(self.flow.saved_spent)
        self.cost = self.flow.saved_cost
        self.unbilled = self.cost - self.budget.spent

    @property
    def doc(self) -> Document:
        return self.flow.doc

    # --- 화면에 알리기 ---

    def _emit(self, *events: dict[str, Any]) -> None:
        with self.cond:
            self.events.extend(events)
            self.cond.notify_all()

    def hello(self, team: Team) -> None:
        reviewer = team.reviewer.name if team.reviewer else None
        self._emit({"type": "document", "document": document_view(self.doc), "replay": self.replay, "model": team.solver.name, "reviewer": reviewer, "script": self._script(), "lessons": [x.text for x in self.lessons if x.origin == "student"]})

    def _script(self) -> dict[str, Any]:
        return self.script

    def _on(self, e: dict[str, Any]) -> None:
        if self.deleted:
            raise ModelError("지운 원고입니다.")
        kind = e["type"]
        if kind == "opinions":
            self._emit({"type": kind, "opinions": [{**asdict(o), "where": memo_place(self.doc, o)} for o in e["opinions"]]})
        elif kind == "state":
            if e["state"] != SETTLED:  # 완료 상태는 결과와 함께 조회할 수 있어야 한다
                self._emit(e)
        elif kind == "step":
            self._emit({"type": kind, "opinion": e["opinion"], "step": step_view(self.doc, e["step"])})
        elif kind == "result":
            opinion = e["opinion"]
            result = result_view(self.doc, e["result"], self.flow.items[opinion])
            self._emit({"type": "state", "opinion": opinion, "state": SETTLED}, {"type": kind, "result": result})
        elif kind == "settled":
            self._settled()

    def _settled(self) -> None:
        f = self.flow
        self._emit({"type": "settled", "groups": [g.opinion_ids for g in groups(f.results)], "links": [{"before": x.before, "after": x.after, "why": humanize(f.doc, x.why), "blocks": x.block_ids} for x in f.links], "order": order(list(f.items), f.links), "seconds": round(time.monotonic() - self.began), "cost": self.cost})

    def shown(self) -> None:
        """이어하기로 연 원고의 지금 모습을 처음부터 보낸다."""
        f = self.flow
        self._on({"type": "opinions", "opinions": f.opinions})
        for i, item in f.items.items():
            self._emit({"type": "state", "opinion": i, "state": item.state})
            for s in item.result.steps if item.result else []:
                self._emit({"type": "step", "opinion": i, "step": step_view(f.doc, s)})
            self._emit({"type": "result", "result": result_view(f.doc, item.result, item)})
        self._settled()
        self._emit({"type": "idle"})

    # --- 일 시키기 ---

    def admit(self) -> None:
        if not self.replay and self.total is not None and self.total.exhausted():
            raise Bad(self.total.spent_out, 402)
        if not self.replay and self.slots is not None and not self.slots.acquire(blocking=False):
            raise Bad(ALL_BUSY, 429)

    def release(self) -> None:
        if not self.replay and self.slots is not None:
            self.slots.release()

    def begin(self, job: Callable[[], Any], *, validate: Callable[[], Any] | None = None, admitted: bool = False) -> None:
        """오래 걸리는 일을 뒤에서 한다. 한 번에 하나만 한다."""
        with self.cond:
            if self.deleted:
                raise Bad("이미 지웠거나 없는 원고입니다.", 404)
            if self.busy:
                raise Bad("아직 처리하고 있습니다. 끝난 뒤에 다시 해 주세요.", 409)
            if validate is not None:
                validate()
            if not admitted:
                self.admit()
            self.busy, self.hurry, self.began = True, False, time.monotonic()
        try:
            threading.Thread(target=self._work, args=(job,), daemon=True).start()
        except BaseException:
            with self.cond:
                self.busy = False
                if not admitted:
                    self.release()
                self.cond.notify_all()
            raise

    def _work(self, job: Callable[[], Any]) -> None:
        end: dict[str, Any] = {"type": "idle"}
        try:
            job()
        except NoOpinions as e:
            end = {"type": "failed", "message": str(e), "title": e.title}
        except (ModelError, FlowError, PromptEcho) as e:
            end = {"type": "failed", "message": str(e)}
        except Exception as e:  # noqa: BLE001 화면이 끝없이 기다리지 않게 한다
            print(f"처리하다가 멈췄습니다: {type(e).__name__}")
            end = {"type": "failed", "message": "처리하다가 멈췄습니다. 다시 시도해 주세요."}
        finally:
            with self.cond:
                self.release()
                self.events.append(end)
                self.busy = False
                self.cond.notify_all()

    def skip(self) -> None:
        """예시의 남은 과정을 기다리지 않고 끝까지 재생한다. 조사한 기록은 그대로 남는다."""
        if not self.replay:
            raise Bad("예시에서만 건너뛸 수 있습니다.", 409)
        with self.cond:
            self.hurry = True
            self.cond.notify_all()

    def wait(self, after: int, seconds: float = 20) -> dict[str, Any]:
        with self.cond:
            self.cond.wait_for(lambda: len(self.events) > after or not self.busy or self.deleted, seconds)
            return {"events": self.events[after:], "next": len(self.events), "busy": self.busy}

    def follow(self) -> Iterator[dict[str, Any]]:
        """일이 끝날 때까지 사건을 차례로 내보내고, 마지막 줄에 이어서 할 상태를 붙인다."""
        after, busy = 0, True
        while busy:
            got = self.wait(after, 10)
            after, busy = got["next"], got["busy"]
            if not busy:
                try:
                    got["state"] = _text(self.file("resume")[0])
                except FlowError:  # 다 풀지 못하고 멈췄다. 화면은 앞의 상태를 그대로 쓴다
                    pass
            yield got

    @contextmanager
    def quiet(self) -> Iterator[None]:
        """처리하고 있지 않을 때만 할 수 있는 짧은 일. 하는 동안 지우기와 다른 일이 끼어들지 않게 한다."""
        if not self.lock.acquire(blocking=False):
            raise Bad("아직 처리하고 있습니다. 끝난 뒤에 다시 해 주세요.", 409)
        try:
            with self.cond:
                if self.deleted:
                    raise Bad("이미 지웠거나 없는 원고입니다.", 404)
                if self.busy:
                    raise Bad("아직 처리하고 있습니다. 끝난 뒤에 다시 해 주세요.", 409)
                self.busy = True
            try:
                yield
            finally:
                with self.cond:
                    self.busy = False
                    self.cond.notify_all()
        finally:
            self.lock.release()

    # --- 사람의 차례 ---

    def say(self, team: Team, opinion: str, by: str, text: str) -> None:
        if by not in (PROFESSOR, WRITER, RETURNED):
            raise Bad("누구의 답인지 알 수 없습니다.")
        self._scripted(opinion, {"by": by, "text": text})
        if not text.strip():
            raise Bad("내용을 적어 주세요.")

        def validate() -> None:
            item, _ = self.flow.ready(opinion)
            if item.paused:
                raise Bad("다시 계산한 값으로 고친 의견입니다. 값을 고쳐 넣어 주세요.", 409)

        self.begin(lambda: self.flow.say(team, opinion, by, text), validate=validate)

    def retry(self, team: Team, opinion: str) -> None:
        self._scripted(opinion, {})

        def validate() -> None:
            _, result = self.flow.ready(opinion)
            if result.status != UNSOLVED:
                raise Bad("풀지 못한 의견만 다시 풀 수 있습니다.", 409)

        self.begin(lambda: self.flow.retry(team, opinion), validate=validate)

    def sheet(self, opinion: str) -> dict[str, Any]:
        rows = []
        for r in self.flow.sheet(opinion):
            where = _at(self.doc, r.spots[0])["where"]
            rows.append({"id": r.id, "old": r.old, "unit": r.unit, "group": r.group, "label": r.label, "where": where, "is_count": r.is_count, "again": r.again, "derived": r.parts is not None, "given": r.given, "spots": [_at(self.doc, s) for s in r.spots]})
        return {"rows": rows}

    def recount(self, team: Team, opinion: str, values: dict[str, str | None]) -> None:
        self._scripted(opinion, {"values": values})
        self.begin(lambda: self.flow.recount(team, opinion, values), validate=lambda: self.flow.fill(opinion, values))

    def lesson(self, team: Team, opinion: str, reason: str) -> str | None:
        with self.quiet():
            item, now = self.flow.ready(opinion)
            returned = [a for a in item.answers if a.by == RETURNED]
            if self.replay or not returned or not reason.strip() or returned[-1].text != reason.strip() or any(i.code == "return_outside" for i in now.issues):
                return None
            args = (team.solver, item.opinion, item.before, reason, now.submission, self.doc)
            version = item.version
            if not self.lesson_lock.acquire(blocking=False):
                return None
            try:
                self.admit()
            except BaseException:
                self.lesson_lock.release()
                raise
        try:
            suggestion = L.propose(*args)
            with self.cond:
                return suggestion if not self.deleted and item.version == version else None
        finally:
            self.release()
            self.lesson_lock.release()

    def _scripted(self, opinion: str, given: dict[str, Any]) -> None:
        """예시는 저장한 답을 다시 보여 주는 것이라 준비한 말만 받을 수 있다."""
        if self.replay and (opinion not in self.script or self.script[opinion] != given):
            raise Bad("예시에서는 준비한 답으로만 이어 볼 수 있습니다. 직접 해 보려면 원고를 올려 주세요.", 409)

    def finish(self, approved: dict[str, int]) -> dict[str, Any]:
        with self.quiet():
            out = self.flow.finish(self.home / "결과", approved)
            self.flow.save(self.home / RESUME, spent=self.budget.spent, cost=self.cost)
        return {"edits": len(out.edits), "notes": out.notes, "left": out.left}

    def file(self, kind: str) -> tuple[Path, str]:
        """받을 파일과 이름. 이어하기 파일은 언제든 지금 상태로 새로 만든다."""
        if kind == "resume":
            with self.quiet():
                self.flow.save(self.home / RESUME, spent=self.budget.spent, cost=self.cost)
            return self.home / RESUME, RESUME
        name = REVISED if kind == "revised" else REPORT
        return self.home / "결과" / name, name

    def delete(self, *, only_idle: bool = False) -> bool:
        with self.cond:
            # begin과 quiet가 사이에 일을 시작하지 못하게 확인과 삭제 표시를 함께 한다.
            if only_idle and self.busy:
                return False
            self.deleted = True
            self.cond.notify_all()
        with self.lock:  # 파일을 만드는 중이면 끝난 뒤에 지워야 남는 것이 없다
            shutil.rmtree(self.home, ignore_errors=True)
        return True


class App:
    def __init__(self, model: str = MODEL, budget: float = BUDGET, record: Path | None = None, pace: float = PACE, reviewer: str | None = None, *, total_budget: float | None = None):
        self.model, self.reviewer, self.budget, self.record, self.pace = model, reviewer or model, budget, record, pace
        self.total = ServerBudget(5 * budget if total_budget is None else total_budget)
        self.slots = threading.BoundedSemaphore(2)
        self.public = os.environ.get("ACHACHA_PUBLIC") == "1"
        self.hosts = public_hosts() if self.public else frozenset()
        if self.public:
            self.total.spent_out = PUBLIC_SPENT
            self.pace = 0  # 예시를 천천히 보여 주는 일은 화면이 한다
        self.home = Path(tempfile.mkdtemp(prefix="doejipi-"))
        self.runs: dict[str, Run] = {}
        self.runs_lock = threading.Lock()
        self.replay_lock = threading.Lock()

    @property
    def max_mb(self) -> int:
        return PUBLIC_MB if self.public else MAX_MB

    def state(self) -> dict[str, Any]:
        return {**({"public": True} if self.public else {}), "model": self.model, "reviewer": self.reviewer, "max_mb": self.max_mb, "max_feedback_chars": MAX_FEEDBACK_CHARS, "max_opinions": MAX_OPINIONS, "needs_key": _needs_key(self.model) or _needs_key(self.reviewer), "sends_to": " 및 ".join(dict.fromkeys(_company(m) for m in (self.model, self.reviewer))), "example": self._example()}

    @staticmethod
    def _example() -> dict[str, Any] | None:
        """저장한 예시. setup.json에는 저장할 때의 모델과 교훈이, script.json에는 이어서 넣을 답이 있다."""
        try:
            setup = json.loads((EXAMPLE / "replies" / "setup.json").read_text("utf-8"))
            script = json.loads((EXAMPLE / "script.json").read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return {"name": "캡스톤_보고서.docx", "feedback": (EXAMPLE / "피드백.txt").read_text("utf-8"), "script": script, **setup}

    def team(self, run: Run) -> Team:
        """일을 시킬 때마다 새로 만든다. 키는 서버의 환경변수에서만 읽고, 요청에 실려 온 키는 쓰지 않는다."""
        if run.replay:
            example = self._example()
            assert example is not None
            made = [Paced(Recorded(EXAMPLE / "replies", name=example[k]), run, self.pace, LONGEST) for k in ("model", "reviewer")]
        else:
            made = [connect(m, run.budget) for m in (self.model, self.reviewer)]
        safe = [CheckedReply(Meter(m, run)) for m in made]
        if self.record and not run.replay:
            safe = [CheckedReply(Recorded(self.record, m)) for m in safe]
        return Team(safe[0], safe[1], run.lessons)

    def _make_room(self) -> None:
        # 마지막 요청이 가장 오래전인 예시부터 살피되, 개별 원고의 잠금을 기다릴 때는 목록을 풀어 둔다.
        with self.runs_lock:
            examples = [run for run in self.runs.values() if run.replay]
            if len(examples) < MAX_REPLAYS:
                return
            examples.sort(key=lambda run: run.last_used)
        for run in examples:
            if run.delete(only_idle=True):
                with self.runs_lock:
                    self.runs.pop(run.id, None)
                return
        raise Bad(ALL_BUSY, 429)

    def start(self, body: dict[str, Any]) -> Run:
        if body.get("example"):
            example = self._example()
            if example is None:
                raise Bad("저장된 예시가 없습니다.", 404)
            lessons = [L.Lesson(**x) for x in example["lessons"]]
            # 예시끼리만 자리 확인부터 등록까지 직렬화한다. 재생 자체는 뒤에서 병행한다.
            with self.replay_lock:
                self._make_room()
                data = (EXAMPLE / "캡스톤_보고서.docx").read_bytes()
                run = Run(self.home, True, example["script"], lessons, slots=self.slots)
                return self._launch(run, example["name"], data, example["feedback"])
        self._agreed(body)
        name = Path(str(body.get("name") or "원고.docx")).name
        if not name.lower().endswith(".docx"):
            only = "워드 파일(.docx)만 받습니다."
            if name.lower().endswith(".pdf"):
                only += " PDF는 워드 원본을 올려 주세요."
            elif name.lower().endswith((".hwp", ".hwpx")):
                only += " 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요."
            raise Bad(only)
        feedback = str(body.get("feedback") or "")
        if len(feedback) > MAX_FEEDBACK_CHARS:
            raise Bad(f"피드백이 {MAX_FEEDBACK_CHARS:,}자를 넘습니다. 나눠서 올려 주세요.")
        data = _file(body)
        if len(data) > min(MAX_UPLOAD, self.max_mb * 1024 * 1024):
            raise Bad(f"파일이 너무 큽니다. {self.max_mb}MB까지 받습니다.", 413)
        run = Run(self.home, False, None, self._told(body), budget=self.budget, total=self.total, slots=self.slots)
        return self._launch(run, name, data, feedback)

    @staticmethod
    def _told(body: dict[str, Any]) -> list[L.Lesson]:
        lessons = body.get("lessons", [])
        if not isinstance(lessons, list) or not all(isinstance(x, str) for x in lessons):
            raise Bad("기억할 말을 목록으로 보내 주세요.")
        return L.usable([*(L.make(x, "student") for x in lessons[: L.MAX_LESSONS]), *L.load()])

    def _agreed(self, body: dict[str, Any]) -> None:
        if body.get("consent") is not True:
            raise Bad(f"원고와 피드백을 {self.state()['sends_to']}로 보내는 데 동의해야 시작할 수 있습니다.")

    def _launch(self, run: Run, name: str, data: bytes, feedback: str) -> Run:
        admitted = False
        try:
            run.admit()
            admitted = True
            run.open(name, data)
            if not any(b.text.strip() for b in run.doc.blocks if b.kind != "header"):
                raise Bad("원고에 글이 없습니다. 내용이 들어 있는 워드 파일을 올려 주세요.")
            if not feedback.strip() and not any(c.text.strip() and not c.done for c in run.doc.comments):
                raise Bad("피드백을 붙여 넣거나, 교수님 메모가 달린 원고를 올려 주세요.")
            team = self.team(run)
            run.hello(team)
            run.begin(lambda: run.flow.run(team, feedback), admitted=True)
        except BaseException:
            if admitted:
                run.release()
            run.delete()
            raise
        with self.runs_lock:
            self.runs[run.id] = run
        return run

    def resume(self, body: dict[str, Any]) -> Run:
        """이어하기 파일을 연다. 모델을 부르지 않는다."""
        self._agreed(body)
        run = Run(self.home, False, None, L.load(), budget=self.budget, total=self.total, slots=self.slots)
        try:
            run.resume(_file(body))
            run.hello(self.team(run))
            try:
                run.shown()
            except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError, RecursionError):
                raise Bad("이어하기 파일을 읽지 못했습니다. 아차차에서 저장한 파일인지 확인해 주세요.", 409) from None
        except Exception:
            run.delete()
            raise
        with self.runs_lock:
            self.runs[run.id] = run
        return run

    def restore(self, body: dict[str, Any]) -> Run:
        """공개 서버에서 화면이 들고 있던 상태로 작업을 되살린다. 모델을 부르지 않는다."""
        example = self._example() if body.get("example") is True else None
        if example is not None:
            run = Run(self.home, True, example["script"], [L.Lesson(**x) for x in example["lessons"]], slots=self.slots)
        else:
            self._agreed(body)
            run = Run(self.home, False, None, self._told(body), budget=self.budget, total=self.total, slots=self.slots)
        try:
            run.resume(_file(body))
        except BaseException:
            run.delete()
            raise
        return run

    def drop(self, run: Run) -> None:
        run.delete()
        with self.runs_lock:
            self.runs.pop(run.id, None)

    def close(self) -> None:
        with self.runs_lock:
            runs = list(self.runs.values())
        for run in runs:
            run.delete()
        shutil.rmtree(self.home, ignore_errors=True)


def public_hosts() -> frozenset[str]:
    """공개 서버의 주소. 배포한 곳이 알려 주는 주소와 직접 적은 주소만 받는다."""
    names = ",".join(os.environ.get(k, "") for k in ("ACHACHA_HOSTS", "VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL"))
    return frozenset(x.strip().lower() for x in names.split(",") if x.strip())


def _dollars(name: str, default: float) -> float:
    """환경변수에 적은 금액. 잘못 적으면 한도 없이 열지 않고 기본값을 쓴다."""
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def public_app() -> App:
    """공개 서버가 쓰는 앱. 한도는 환경변수로 받는다."""
    return App(budget=_dollars("ACHACHA_BUDGET", 1.0), total_budget=_dollars("ACHACHA_TOTAL_BUDGET", 3.0))


def connect(name: str, budget: Budget) -> Model:
    """claude-*는 Claude CLI, codex:*는 Codex CLI의 로그인을 쓴다. 나머지는 서버의 OPENAI_API_KEY로 부른다."""
    if name.startswith("claude"):
        return ClaudeCLI(name)
    if name.startswith("codex:"):
        return CodexCLI(name.removeprefix("codex:"))
    return OpenAIModel(name, budget)


def _needs_key(name: str) -> bool:
    return not name.startswith(("claude", "codex:")) and not os.environ.get("OPENAI_API_KEY", "").strip()


def _company(name: str) -> str:
    return "Anthropic" if name.startswith("claude") else "OpenAI"


def _file(body: dict[str, Any]) -> bytes:
    value = body.get("file", "")
    if not isinstance(value, str):
        raise Bad("파일을 받지 못했습니다. 다시 올려 주세요.")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise Bad("파일을 받지 못했습니다. 다시 올려 주세요.") from None
    if not data:
        raise Bad("파일이 비어 있습니다.")
    return data


def _text(file: Path) -> str:
    return base64.b64encode(file.read_bytes()).decode()


def _check_body(value: Any, depth: int = 0) -> None:
    """요청은 깊게 겹치지 않고, 문자열은 UTF-8로 보낼 수 있어야 한다."""
    if depth > 64:
        raise Bad("요청을 읽지 못했습니다.")
    if isinstance(value, str) and re.search(r"[\ud800-\udfff]", value):
        raise Bad("읽을 수 없는 글자가 있습니다. 다시 입력해 주세요.")
    if isinstance(value, dict):
        for key, item in value.items():
            _check_body(key, depth + 1)
            _check_body(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_body(item, depth + 1)


# --- HTTP ---


def _approved(data: Any) -> dict[str, int]:
    if not isinstance(data, dict) or not all(isinstance(v, int) and not isinstance(v, bool) for v in data.values()):
        raise Bad("승인한 의견을 읽지 못했습니다.")
    return data


def _values(data: Any) -> dict[str, str | None]:
    if not isinstance(data, dict) or not all(v is None or isinstance(v, str) for v in data.values()):
        raise Bad("채운 값을 읽지 못했습니다.")
    return data


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        _body_read = False

        def log_message(self, *_: Any) -> None:
            pass

        def parse_request(self) -> bool:
            self._body_read = False
            if not super().parse_request():
                return False
            if self.request_version == "HTTP/0.9":
                self.send_error(400)
                return False
            return True

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            """파서 오류와 지원하지 않는 메서드에도 같은 안내와 보안 머리글을 보낸다."""
            self.close_connection = True
            if self.request_version == "HTTP/0.9":
                self.request_version = "HTTP/1.0"
            if code == 501:
                self._send(405, "이 요청 방식은 지원하지 않습니다.".encode(), "text/plain; charset=utf-8", {"Allow": "GET, POST, DELETE"})
            else:
                self._send(code, "요청을 읽지 못했습니다.".encode(), "text/plain; charset=utf-8")

        def _send(self, status: int, data: bytes, kind: str, extra: dict[str, str] | None = None) -> None:
            incoming = getattr(self, "headers", None)
            declares_body = incoming is not None and (incoming.get_all("Content-Length", ["0"]) != ["0"] or "Transfer-Encoding" in incoming)
            if status >= 400 or (not self._body_read and (self.command == "POST" or declares_body)):
                self.close_connection = True
            self.send_response(status)
            headers = {
                "Content-Type": kind,
                "Content-Length": str(len(data)),
                **SAFE,
                **(extra or {}),
            }
            if self.close_connection:
                headers["Connection"] = "close"
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _stream(self, lines: Iterable[dict[str, Any]]) -> None:
            """한 줄에 하나씩 되는 대로 보낸다. 보내다 멈추면 끝맺지 않아 화면이 끊긴 것을 안다."""
            self.close_connection = True
            self.send_response(200)
            for k, v in {"Content-Type": "application/x-ndjson; charset=utf-8", "Transfer-Encoding": "chunked", "Connection": "close", **SAFE}.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                for line in lines:
                    data = json.dumps(line, ensure_ascii=False).encode() + b"\n"
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            except Exception as e:  # noqa: BLE001 머리글을 이미 보내서 오류 답을 따로 보낼 수 없다
                print(f"보내다가 멈췄습니다: {type(e).__name__}")

        def _guard(self) -> None:
            """다른 사이트가 이 화면을 대신 부르지 못하게 한다."""
            hosts = self.headers.get_all("Host")
            if app.public:
                scheme, allowed = "https", app.hosts
            else:
                port = self.server.server_address[1]
                scheme, allowed = "http", {f"127.0.0.1:{port}", f"localhost:{port}"}
            if hosts is None or len(hosts) != 1 or hosts[0] not in allowed:
                raise Bad("이 주소로는 열 수 없습니다.", 403)
            host = hosts[0]
            origins = self.headers.get_all("Origin")
            if self.command in ("POST", "DELETE") and origins is not None and origins != [f"{scheme}://{host}"]:
                raise Bad("다른 사이트에서는 이 화면을 쓸 수 없습니다.", 403)
            if self.command != "GET" and self.headers.get("X-Doejipi") != "1":
                raise Bad("이 화면에서만 쓸 수 있습니다.", 403)

        def _body_length(self) -> int:
            lengths = self.headers.get_all("Content-Length", ["0"])
            if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
                raise Bad("요청 본문의 길이가 올바르지 않습니다.")
            digits = lengths[0].lstrip("0") or "0"
            if len(digits) > 9 or int(digits) > (MAX_UPLOAD + 1024 * 1024) * 4 // 3 + 200_000:
                raise Bad(f"파일이 너무 큽니다. {MAX_MB}MB까지 받습니다.", 413)
            return int(digits)

        def handle_expect_100(self) -> bool:
            try:
                self._guard()
                self._body_length()
            except Bad as e:
                self.close_connection = True
                self._json({"error": str(e)}, e.status)
                return False
            return super().handle_expect_100()

        def _body(self) -> dict[str, Any]:
            size = self._body_length()
            try:
                raw = self.rfile.read(size)
                self._body_read = len(raw) == size
                body = json.loads(raw or b"{}") if self._body_read else None
            except (ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                raise Bad("요청을 읽지 못했습니다.")
            _check_body(body)
            return body

        def _run(self, run_id: str) -> Run:
            with app.runs_lock:
                run = app.runs.get(run_id)
                if run is None:
                    raise Bad("이미 지웠거나 없는 원고입니다.", 404)
                run.last_used = time.monotonic()
                return run

        def _handle(self, route: Callable[[str, list[str], dict[str, list[str]]], None]) -> None:
            try:
                self._guard()
                try:
                    if "\x00" in self.path or not self.path.startswith("/"):
                        raise ValueError
                    url = urlsplit(self.path)
                    if len(url.path) > 4096 or "\x00" in unquote(url.path):
                        raise ValueError
                    query = parse_qs(url.query, keep_blank_values=True, max_num_fields=32)
                except ValueError:
                    raise Bad("없는 주소입니다.", 404) from None
                route(url.path, url.path.strip("/").split("/"), query)
            except Bad as e:
                self._json({"error": str(e)}, e.status)
            except RecountError as e:
                self._json({"error": str(e), "rows": e.problems}, 422)
            except FinalizeError as e:
                self._json({"error": str(e), "block": e.block, "opinions": e.opinions}, 409)
            except FlowError as e:
                self._json({"error": str(e)}, 409)
            except BudgetExceeded as e:
                self._json({"error": str(e)}, 402)
            except PromptEcho as e:
                self._json({"error": str(e)}, 422)
            except (DocxReadError, ModelError) as e:
                self._json({"error": str(e)}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa: BLE001 입력으로 예측할 수 없는 서버 오류만 여기에 온다
                print(f"요청을 처리하다가 멈췄습니다: {type(e).__name__}")
                self._json({"error": "처리하다가 멈췄습니다. 다시 시도해 주세요."}, 500)

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        def do_DELETE(self) -> None:
            self._handle(self._delete)

        def _get(self, path: str, parts: list[str], query: dict[str, list[str]]) -> None:
            if parts in (["config"], ["api", "config"], ["api", "state"]):
                return self._json(app.state())
            if parts[0] != "api":
                try:
                    file = (WEB / (path.lstrip("/") or "index.html")).resolve()
                    found = file.is_relative_to(WEB) and file.suffix in TYPES and file.is_file()
                except (OSError, ValueError):
                    found = False
                if not found:
                    raise Bad("없는 주소입니다.", 404)
                return self._send(200, file.read_bytes(), TYPES[file.suffix])
            if len(parts) == 4 and parts[1] == "runs" and parts[3] == "events":
                after = query.get("after", ["0"])
                if len(after) != 1 or not re.fullmatch(r"[0-9]{1,18}", after[0]):
                    raise Bad("사건 번호가 올바르지 않습니다.")
                return self._json(self._run(parts[2]).wait(int(after[0])))
            if len(parts) == 4 and parts[1] == "runs" and parts[3] == "sheet":
                run = self._run(parts[2])
                with run.quiet():
                    return self._json(run.sheet(query.get("opinion", [""])[0]))
            if len(parts) == 5 and parts[1] == "runs" and parts[3] == "files" and parts[4] in ("revised", "report", "resume"):
                run = self._run(parts[2])
                file, kind = run.file(parts[4])
                if not file.is_file():
                    raise Bad("아직 만든 파일이 없습니다.", 404)
                name = f"{Path(run.doc.name).stem}_{kind}"
                return self._send(200, file.read_bytes(), "application/octet-stream" if kind == RESUME else DOCX, {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
            raise Bad("없는 주소입니다.", 404)

        def _post(self, path: str, parts: list[str], _: dict[str, list[str]]) -> None:
            body = self._body()
            if app.public:
                return self._once(parts, body)
            if parts == ["api", "runs"]:
                return self._json({"id": app.start(body).id}, 201)
            if parts == ["api", "runs", "open"]:
                return self._json({"id": app.resume(body).id}, 201)
            if len(parts) != 4 or parts[:2] != ["api", "runs"]:
                raise Bad("없는 주소입니다.", 404)
            answer = self._order(self._run(parts[2]), parts[3], body)
            return self._json({}, 202) if answer is None else self._json(answer)

        def _once(self, parts: list[str], body: dict[str, Any]) -> None:
            """공개 서버는 다음 요청이 다른 서버로 갈 수 있어 작업을 들고 있지 않는다. 한 요청 안에서 끝까지 하고 지운다."""
            if parts == ["api", "runs"]:
                run = app.start(body)
            elif parts == ["api", "runs", "open"]:
                run = app.resume(body)
            elif len(parts) == 4 and parts[:3] == ["api", "runs", "now"]:
                run = app.restore(body)
            else:
                raise Bad("없는 주소입니다.", 404)
            try:
                answer = None
                if parts[-1] == "sheet":
                    answer = run.sheet(str(body.get("opinion") or ""))
                elif len(parts) == 4:
                    answer = self._order(run, parts[3], body)
                if parts[-1] == "finalize" and answer is not None:
                    answer["files"] = {kind: _text(run.file(kind)[0]) for kind in ("revised", "report")}
                self._stream(run.follow() if answer is None else [answer])
            finally:
                app.drop(run)

        def _order(self, run: Run, what: str, body: dict[str, Any]) -> dict[str, Any] | None:
            """작업 하나에 시킨 일. 뒤에서 오래 하는 일이면 None을 돌려준다."""
            if what == "skip":
                return run.skip()
            if what == "finalize":
                return run.finish(_approved(body.get("approved")))
            opinion = str(body.get("opinion") or "")
            if what == "say":
                run.say(app.team(run), opinion, str(body.get("by") or ""), str(body.get("text") or ""))
            elif what == "retry":
                run.retry(app.team(run), opinion)
            elif what == "recount":
                run.recount(app.team(run), opinion, _values(body.get("values")))
            elif what == "lesson":
                return {"text": run.lesson(app.team(run), opinion, str(body.get("reason") or ""))}
            else:
                raise Bad("없는 주소입니다.", 404)
            return None

        def _delete(self, path: str, parts: list[str], _: dict[str, list[str]]) -> None:
            if len(parts) == 3 and parts[:2] == ["api", "runs"]:
                self._run(parts[2]).delete()
                with app.runs_lock:
                    app.runs.pop(parts[2], None)
                return self._json({"deleted": True})
            raise Bad("없는 주소입니다.", 404)

    return Handler


def serve(app: App, port: int, tries: int = 1) -> ThreadingHTTPServer:
    """포트를 다른 프로그램이 쓰고 있으면 다음 번호로 연다."""
    for i in range(tries):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port + i), make_handler(app))
        except OSError:
            if i == tries - 1:
                raise
            continue
        server.daemon_threads = True
        return server
    raise AssertionError


def main() -> None:
    p = argparse.ArgumentParser(prog="doejipi.server")
    p.add_argument("--port", type=int, default=8850)
    p.add_argument("--model", default=MODEL, help="gpt-*는 OpenAI API 키, claude-*는 Claude CLI, codex:gpt-*는 Codex CLI로 부른다")
    p.add_argument("--reviewer", help="검토에 쓸 모델. 적지 않으면 같은 모델을 따로 부른다")
    p.add_argument("--budget", type=float, default=BUDGET, help="원고 하나에 쓸 수 있는 금액(달러)")
    p.add_argument("--total-budget", type=float, help="서버를 켜 둔 동안 쓸 수 있는 총금액(달러, 기본은 원고 한도의 5배)")
    p.add_argument("--record", type=Path, help="모델의 답을 저장할 폴더 (예시를 만들 때만)")
    a = p.parse_args()
    if any(not math.isfinite(x) or x < 0 for x in (a.budget, 5 * a.budget if a.total_budget is None else a.total_budget)):
        p.error("예산은 0 이상의 유한한 숫자로 적어 주세요.")
    for name in ("SIGTERM", "SIGHUP"):  # 터미널 창을 그냥 닫아도 올린 원고를 지운다
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(0))
    app = App(a.model, a.budget, a.record, reviewer=a.reviewer, total_budget=a.total_budget)
    server = serve(app, a.port, tries=20)
    print(f"브라우저에서 여세요: http://127.0.0.1:{server.server_address[1]}\n끄려면 Ctrl+C를 누르세요. 끄면 올린 원고와 기록이 지워집니다.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()


if __name__ == "__main__":
    main()
