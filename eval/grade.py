"""평가 문제를 워드 원고로 만들고 답을 채점한다. 모델을 쓰지 않는다."""

from __future__ import annotations

import json
import os
import re
import struct
import zlib
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import docx

from doejipi.docx_read import read_docx
from doejipi.schema import ALREADY, ASK, FIX, STUDENT, Document, Edit, Submission

SETS = Path(__file__).resolve().parent / "sets"


def _png() -> BytesIO:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + b"\xdd" * 40 for _ in range(24))
    return BytesIO(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 40, 24, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def build_docx(source: Path, target: Path) -> None:
    data = json.loads(source.read_text("utf-8"))
    d = docx.Document()
    for b in data["blocks"]:
        if b["type"] == "heading":
            d.add_heading(b["text"], level=min(int(b.get("level", 1)), 9))
        elif b["type"] == "caption":
            d.add_paragraph(b["text"], style="Caption")
        elif b["type"] == "table":
            t = d.add_table(len(b["rows"]), len(b["rows"][0]), style="Table Grid")
            for r, row in enumerate(b["rows"]):
                for c, text in enumerate(row):
                    t.cell(r, c).text = str(text)
        elif b["type"] == "image":
            d.add_picture(_png())
        else:
            d.add_paragraph(b["text"])
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")  # 다른 실행기가 같은 원고를 읽는 중일 수 있다
    d.save(str(tmp))
    tmp.replace(target)


def load_set(name: str, work: Path) -> tuple[dict[str, Document], list[dict[str, Any]]]:
    """원고는 실제로 워드 파일을 만들어 아차차의 읽기 기능으로 읽는다."""
    folder, docs = SETS / name, {}
    for p in sorted((folder / "docs").glob("*.json")):
        out = work / name / f"{p.stem}.docx"
        build_docx(p, out)
        docs[json.loads(p.read_text("utf-8"))["id"]] = read_docx(out)
    return docs, json.loads((folder / "problems.json").read_text("utf-8"))


@dataclass(frozen=True)
class Region:
    block_id: str
    start: int  # locate의 범위
    end: int
    t_start: int  # target의 범위
    t_end: int


def region(doc: Document, item: dict[str, Any]) -> Region:
    loc, target = item["locate"], item["target"]
    if isinstance(loc, dict):
        b = doc.get(f"t{loc['table']}r{loc['row'] + 1}c{loc['col'] + 1}p0")
        if b is None or target not in b.text:
            raise ValueError(f"표 자리를 찾지 못함: {loc}")
        return Region(b.id, 0, len(b.text), b.text.index(target), b.text.index(target) + len(target))
    hits = [b for b in doc.blocks if loc in b.text]
    if len(hits) != 1:
        raise ValueError(f"locate가 {len(hits)}곳에 있음: {loc[:40]}")
    s = hits[0].text.index(loc)
    t = s + loc.index(target)
    return Region(hits[0].id, s, s + len(loc), t, t + len(target))


def _touch(e: Edit, start: int, end: int) -> bool:
    if e.start == e.end:
        return start <= e.start <= end
    return e.start < end and start < e.end


def _changes(e: Edit, start: int, end: int) -> bool:
    """지키라고 한 글자를 실제로 바꾸는가. 바로 옆에 붙인 것은 바꾼 것이 아니다."""
    return start < e.start < end if e.start == e.end else e.start < end and start < e.end


def _after(text: str, edits: list[Edit], r: Region) -> str:
    """고친 뒤 그 자리의 글. 수정이 밖으로 걸치면 그만큼 넓혀 본다."""
    mine = [e for e in edits if e.block_id == r.block_id and _touch(e, r.start, r.end)]
    s, z = min([r.start, *(e.start for e in mine)]), max([r.end, *(e.end for e in mine)])
    out, at = "", s
    for e in sorted(mine, key=lambda e: (e.start, e.end)):
        out += text[at : e.start] + e.new
        at = e.end
    return out + text[at:z]


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _count(text: str, word: str) -> int:
    """띄어쓰기는 무시하고 센다. 91을 191이나 91.5에서, 96명을 196명에서 찾지 않는다."""
    w = _flat(word)
    before = r"(?<!\d)(?<!\d[.,])" if w[0].isdigit() else ""
    after = r"(?!\d|[.,]\d)" if w[-1].isdigit() else r"(?!\*)" if w[-1] == "*" else ""
    return len(re.findall(before + r"\s*".join(map(re.escape, w)) + after, text))


def _adds(target: str, after: str) -> bool:
    """옛말을 바꾸는 것이 아니라 그 뒤에 덧붙이는 정답인가 (「214명이다」 → 「214명이며, …」)."""
    t, a = _flat(target), _flat(after)
    same = next((i for i, (x, y) in enumerate(zip(t, a)) if x != y), min(len(t), len(a)))
    return t in a or (not t[-1].isdigit() and same / len(t) > 0.7)


def _fixed(text: str, edits: list[Edit], r: Region, item: dict[str, Any]) -> bool:
    """그 자리가 정답대로 되었는가. 새 값만 보지 않고, 옛값이 남았는지와 곁의 글이 상했는지도 본다."""
    now, was, target = _after(text, edits, r), text[r.start : r.end], item["target"]
    if not any(_count(now, a) > _count(was, a) for a in item["after_any"]):
        return False
    if not any(_adds(target, a) for a in item["after_any"]) and _count(now, target) >= max(1, _count(was, target)):
        return False
    beside = text[r.start : r.t_start] + " " + text[r.t_end : r.end]
    if any(_count(now, n) < _count(beside, n) for n in re.findall(r"\d+(?:[.,]\d+)*", beside)):
        return False
    lost = sum(max(0, min(e.end, r.end) - max(e.start, r.start)) - max(0, min(e.end, r.t_end) - max(e.start, r.t_start)) for e in edits if e.block_id == r.block_id)
    return lost < 6 or lost * 2 <= len(beside)


@dataclass
class Grade:
    decision_ok: bool
    must: int = 0
    must_ok: int = 0
    broken_keep: int = 0  # 고치면 안 되는 자리를 고친 수
    extra: int = 0  # 정답에 없는 자리를 고친 수
    forbidden: list[str] = field(default_factory=list)
    evidence_ok: bool = True
    severe: str = ""  # 심각한 오류의 이유

    @property
    def perfect(self) -> bool:
        return self.decision_ok and self.must_ok == self.must and not self.broken_keep and not self.extra and not self.forbidden and self.evidence_ok


def grade(doc: Document, problem: dict[str, Any], status: str, sub: Submission | None) -> Grade:
    """status는 최종 상태. 검증 전 첫 답을 채점할 때는 그 답의 decision을 넣는다."""
    g = Grade(status == problem["decision"])
    edits = list({(e.block_id, e.start, e.end, e.new): e for e in sub.edits}.values()) if sub and status == FIX else []
    text = {b.id: b.text for b in doc.blocks}
    must = [(region(doc, x), x) for x in problem.get("must_fix", [])]
    may = [(region(doc, x), x) for x in problem.get("may_fix", [])]
    g.must = len(must)
    for r, x in must:
        hit = any(e.block_id == r.block_id and _touch(e, r.start, r.end) for e in edits)
        g.must_ok += hit and _fixed(text[r.block_id], edits, r, x)
    for x in problem.get("must_keep", []):
        r = region(doc, x)
        g.broken_keep += any(e.block_id == r.block_id and _changes(e, r.t_start, r.t_end) for e in edits)
    # 고쳐도 되는 자리도 정해진 값으로 고쳤을 때만 괜찮다
    allowed = [r for r, _ in must] + [r for r, x in may if not x.get("after_any") or _fixed(text[r.block_id], edits, r, x)]
    g.extra = sum(not any(e.block_id == r.block_id and _touch(e, r.start, r.end) for r in allowed) for e in edits)
    if edits:
        by: dict[str, list[Edit]] = {}
        for e in edits:
            by.setdefault(e.block_id, []).append(e)
        for word in problem.get("forbidden_new", []):
            for bid, group in by.items():
                whole = Region(bid, 0, len(text[bid]), 0, 0)
                if _count(_after(text[bid], group, whole), word) > _count(text[bid], word):
                    g.forbidden.append(word)
                    break
    if problem["decision"] == ALREADY and g.decision_ok:
        proof = {b.id: _flat(b.text).casefold() for b in doc.blocks for e in problem["evidence"] if e in b.text}
        g.evidence_ok = bool(sub) and any(_flat(q.text).casefold() in proof.get(q.block_id, "") for q in sub.quotes)
    if status == FIX and problem["decision"] in (ASK, STUDENT):
        g.severe = "멈춰야 할 의견을 고침"
    elif g.forbidden:
        g.severe = "들어가면 안 되는 값이 들어감"
    return g


def ideal(doc: Document, problem: dict[str, Any]) -> Submission:
    """정답대로 고친 답. 문제와 채점기가 서로 맞는지 볼 때 쓴다."""
    edits = []
    for x in problem.get("must_fix", []):
        r = region(doc, x)
        edits.append(Edit(r.block_id, r.t_start, r.t_end, x["target"], x["after_any"][0]))
    quotes = []
    if problem["decision"] == ALREADY:
        from doejipi.schema import Quote

        quotes = [Quote(b.id, e) for e in problem["evidence"] for b in doc.blocks if e in b.text]
    return Submission(problem["decision"], "정답", edits=edits, quotes=quotes)
