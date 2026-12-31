"""검사하는 동안 함께 보는 것: 원고, 의견, 받은 답, 계산. 고친 글자의 자리도 여기서 찾는다."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal

from .find import Number, compatible, numbers
from .schema import RETURNED, Answer, Block, Document, Edit, Issue, Opinion, Source

# 직접 준 글에서 쓰지 말라고 한 값. 그 숫자부터 다음 숫자나 마디 끝까지에 이런 말이 있으면 출처가 아니다
_DENIAL = re.compile(r"(?:옳|맞|올바르|정확하)지\s?(?:않|못)|아니(?!에요\?|죠)|아닌(?![가지])|아닙|말고|대신|틀렸|틀린|틀리|잘못|오타|오기|착오|(?:쓰|적|넣)지\s?(?:마|말)|안\s?(?:되|됩|돼)|→|⇒|[-=]>|[(（]\s?[xX×✗]|✗")
_CLAUSE_END = re.compile(r"[.!?;\n]|,\s|(?<![라다])[고며]\s|지만|는데|인데|(?:맞|옳|정확)(?!하?지\s?(?:않|못))")
_DENIED_BEFORE = re.compile(r"(?:잘못(?:된|\s?적은|\s?적힌|\s?센)|틀린|옛)\s?(?:값|수|인원|숫자)?(?:인|은|는)?\s?$")
_FROM = re.compile(r"\s?[가-힣%]{0,4}?(?:에서|을|를|은|는)\s$")  # "113명에서 118명으로 고치세요"의 113
_TO = re.compile(r"\s?[가-힣%]{0,3}?으?로\s?(?:고|바|수정|변경|정정|쓰|써|적|하)")


def _denied(text: str, found: list[Number], i: int) -> bool:
    n, later = found[i], found[i + 1] if i + 1 < len(found) else None
    rest = text[n.end : later.start if later else len(text)]
    end = _CLAUSE_END.search(rest)
    if _DENIAL.search(rest[: end.start()] if end else rest) or _DENIED_BEFORE.search(text[: n.start]):
        return True
    return later is not None and compatible(n.unit, later.unit) and bool(_FROM.fullmatch(rest) and _TO.match(text, later.end))


@dataclass
class Calculation:
    id: str
    expression: str
    result: Decimal
    inputs: list[Source] = field(default_factory=list)


@dataclass
class Context:
    """의견 하나를 푸는 동안 쌓인 것."""

    doc: Document
    opinion: Opinion
    calcs: dict[str, Calculation] = field(default_factory=dict)
    read: set[str] = field(default_factory=set)  # 에이전트가 읽은 Block.id
    heard: str = ""  # 함께 받은 다른 의견. 질문에 그 숫자를 옮길 수 있다
    can_write: Callable[[list[Edit]], str | None] | None = None  # 워드에 쓸 수 없으면 그 이유
    answers: list[Answer] = field(default_factory=list)  # 멈춘 뒤에 받은 답
    moved: list[Edit] = field(default_factory=list)  # 다른 의견이 이미 바꾼 글. 출처는 바꾼 뒤의 글에서 찾는다
    held: list[tuple[str, Edit]] = field(default_factory=list)  # (의견 번호, 그 의견이 맡은 수정). 새 값에 맞춰 그 의견이 다시 푼다
    searched: set[str] = field(default_factory=set)  # 결과를 모두 보여 준 원고 전체의 찾기
    pending_read: tuple[str, ...] = ()  # 최근 검사에 남은 읽을 자리
    recounted: tuple[Edit, ...] = ()  # 코드가 채운 수정. 이어하기에서는 다시 만들어 확인한다
    _docs: dict[str, tuple] = field(default_factory=dict, init=False, repr=False)  # 한 번 만든 문서를 다시 쓴다

    @property
    def given(self) -> str:
        """교수님과 학생이 직접 준 글. 여기 적힌 낱말은 새로 지은 말이 아니다."""
        return "\n".join([self.opinion.text, *(a.text for a in self.answers), *(self._with_unit(spot, new) for a in self.answers for spot, new in a.values)])

    def _with_unit(self, spot_id: str, new: str) -> str:
        """다시 계산한 값은 숫자만 온다. 원고의 그 자리 뒤에 %가 있으면 붙여 읽는다."""
        block_id, _, end = _span(spot_id)
        b = self.doc.get(block_id)
        return f"{new}%" if b and re.match(r"\s?%", b.text[end:]) and "%" not in new else new

    @property
    def stated(self) -> str:
        """사실로 받아들이는 글. 돌려보낸 이유는 "왜 3.9점인가요?" 같은 물음일 수 있어 뺀다."""
        return replace(self, answers=[a for a in self.answers if a.by != RETURNED]).given

    @property
    def given_numbers(self) -> list[Number]:
        """직접 준 글의 숫자. "113명이 아니라 118명"의 113처럼 아니라고 한 값은 뺀다."""
        text = self.stated
        found = numbers(text)
        return [n for i, n in enumerate(found) if not _denied(text, found, i)]

    @property
    def visible(self) -> Document:
        """사람이 볼 수 있는 원고. 화면에 보이지 않는 글자는 빈칸으로 바꾸어 자리만 남긴다."""
        hidden: dict[str, list[int]] = getattr(self.doc, "hidden", {})
        if not hidden:
            return self.doc

        def make() -> Document:
            gone = {i: set(at) for i, at in hidden.items()}
            blocks = [replace(b, text="".join(" " if i in gone[b.id] else c for i, c in enumerate(b.text))) if b.id in gone else b for b in self.doc.blocks]
            return Document(self.doc.name, blocks, self.doc.unread, self.doc.comments)

        return self._once("visible", hidden, make)

    @property
    def seen(self) -> Document:
        """출처로 삼을 수 있는 원고. 다른 의견의 수정이 들어간 뒤의 글이라 옛값은 없고 새 값은 있다."""
        return self._once("seen", list(self.moved), lambda: after(self.visible, self.moved)) if self.moved else self.visible

    def holder(self, block_id: str, start: int, end: int) -> tuple[str, Edit] | None:
        """이 자리를 맡은 다른 의견."""
        return next(((no, e) for no, e in self.held if e.block_id == block_id and e.start < end and start < e.end), None)

    def _once(self, name: str, key: object, make: Callable[[], Document]) -> Document:
        if name not in self._docs or self._docs[name][0] != key:
            self._docs[name] = (key, make())
        return self._docs[name][1]


_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+|[가-힣]+|[A-Za-z]+|\s+|.", re.S)


def locate(doc: Document, edit: Edit) -> tuple[list[Edit], Issue | None]:
    """old를 원문에서 찾고, 실제로 바뀌는 글자만 남긴다."""
    b = doc.get(edit.block_id)
    if b is None:
        return [], Issue("no_block", f"{edit.block_id}라는 자리는 없습니다. 읽은 자리의 번호를 그대로 쓰세요.", edit.block_id)
    if edit.start >= 0:  # 이미 자리를 잡은 수정. 원문이 그대로인지만 본다
        if b.text[edit.start : edit.end] != edit.old:
            return [], Issue("no_text", f"{b.id}의 글이 고치려던 때와 다릅니다.", b.id)
        return [edit], None
    n = b.text.count(edit.old)
    if n == 0:
        return [], Issue("no_text", f"{b.id}에 「{edit.old[:60]}」라는 글이 글자 그대로는 없습니다. 원문: 「{b.text[:300]}」", b.id)
    if n > 1:
        return [], Issue("many_text", f"{b.id}에 「{edit.old[:60]}」가 {n}번 나옵니다. 앞뒤 글자를 더 넣어 한 곳만 가리키세요.", b.id)
    if edit.old == edit.new:
        return [], Issue("no_change", f"{b.id}의 수정은 바뀌는 글자가 없습니다.", b.id)
    if not b.editable:
        return [], Issue("not_editable", f"{b.id}는 각주나 머리글이라 고칠 수 없습니다. edits에서 빼고 todos에 적으세요.", b.id)
    base = b.text.index(edit.old)
    a, z = _TOKEN.findall(edit.old), _TOKEN.findall(edit.new)
    at = [0]
    for t in a:
        at.append(at[-1] + len(t))
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, z, autojunk=False).get_opcodes():
        if tag != "equal":
            s, e = base + at[i1], base + at[i2]
            out.append(replace(edit, start=s, end=e, old=b.text[s:e], new="".join(z[j1:j2])))
    merged: list[Edit] = []
    for x in out:  # 사이에 빈칸만 남은 조각은 하나로 합친다
        if merged and not b.text[merged[-1].end : x.start].strip():
            last = merged.pop()
            gap = b.text[last.end : x.start]
            x = replace(x, start=last.start, old=last.old + gap + x.old, new=last.new + gap + x.new)
        merged.append(x)
    return merged, None


def apply_text(text: str, edits: list[Edit]) -> str:
    for e in sorted(edits, key=lambda e: (e.start, e.end), reverse=True):
        text = text[: e.start] + e.new + text[e.end :]
    return text


def after(doc: Document, edits: list[Edit]) -> Document:
    by: dict[str, list[Edit]] = {}
    for e in edits:
        by.setdefault(e.block_id, []).append(e)
    return Document(doc.name, [replace(b, text=apply_text(b.text, by[b.id])) if b.id in by else b for b in doc.blocks], doc.unread, doc.comments)


def _touches(e: Edit, start: int, end: int) -> bool:
    if e.start == e.end:
        return start < e.start < end
    return e.start < end and start < e.end


def _overlap(a: Edit, b: Edit) -> bool:
    if a.block_id != b.block_id:
        return False
    if a.start == a.end and b.start == b.end:
        return a.start == b.start
    return _touches(a, b.start, b.end) if a.start == a.end else _touches(b, a.start, a.end)


def _context(b: Block, s: int, e: int, width: int = 30) -> str:
    return b.text[max(0, s - width) : e + width].strip()


# --- 새로 쓴 글 ---


def _stem(word: str) -> str:
    return word[:2] if re.match(r"[가-힣]", word) else word.lower()


def _sentence(text: str, at: int) -> str:
    start = max(text.rfind(". ", 0, at) + 1, 0)
    end = text.find(". ", at)
    return text[start : end if end >= 0 else len(text)]


def _span(spot_id: str) -> tuple[str, int, int]:
    """"p12:34-37"을 (자리, 시작, 끝)으로. 모양이 다르면 어디에도 닿지 않는 자리다."""
    m = re.fullmatch(r"(.+):(\d+)-(\d+)", spot_id)
    return (m[1], int(m[2]), int(m[3])) if m else ("", 0, 0)


def _spot_text(doc: Document, spot_id: str) -> str:
    block_id, start, end = _span(spot_id)
    b = doc.get(block_id)
    return b.text[start:end] if b else ""
