"""아차차의 모든 모듈이 함께 쓰는 자료 형식.

글자 위치(start, end)는 언제나 원본 Block.text의 파이썬 글자 번호다.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

FIX = "fix"  # 고침
ALREADY = "already"  # 이미 반영됨
ASK = "ask"  # 교수님께 여쭤보기
STUDENT = "student"  # 학생이 할 일
UNSOLVED = "unsolved"  # 검증을 통과하지 못해 넘김 (모델은 고를 수 없다)
DECISIONS = (FIX, ALREADY, ASK, STUDENT)

SPOT_FIX = "fix"
SPOT_KEEP = "keep"
SPOT_RECALC = "recalc"
SPOT_ANSWERS = (SPOT_FIX, SPOT_KEEP, SPOT_RECALC)


class SchemaError(ValueError):
    """모델의 답이 정해진 형식과 다를 때. 문장은 모델에게 그대로 돌려준다."""


@dataclass(frozen=True)
class Block:
    """문서에서 글자가 있는 가장 작은 자리: 문단 하나 또는 표 칸 안의 문단 하나."""

    id: str  # 본문 "p12", 표 칸 "t1r2c3p0", 각주 "fn2p0", 머리글 "hd1p0"
    kind: str  # heading | para | caption | cell | footnote | header
    text: str
    section: tuple[str, ...] = ()  # 이 자리를 감싸는 제목들
    editable: bool = True  # 각주와 머리글은 False
    table: str | None = None  # 표 칸이면 "t1"
    row: int | None = None
    col: int | None = None
    number: str = ""  # 워드가 자동으로 붙인 번호. "1.1", "가.", 각주면 "2". text에는 들어 있지 않다
    rows: int = 1  # 세로로 합친 칸이면 합친 행 수

    @property
    def title(self) -> str:
        """화면에 보이는 대로 번호를 붙인 글. section에 들어가는 제목도 이 꼴이다."""
        return f"{self.number} {self.text.strip()}" if self.number else self.text.strip()


@dataclass(frozen=True)
class Unread:
    """읽지 못한 것. 학생에게 그대로 알린다."""

    kind: str  # image | textbox | equation | other
    near: str  # 가장 가까운 Block.id


@dataclass(frozen=True)
class DocComment:
    """원고에 달린 워드 메모."""

    id: str
    author: str
    text: str
    block_id: str | None = None
    start: int | None = None
    end: int | None = None
    until: str | None = None  # 여러 문단에 걸친 메모면 마지막 Block.id
    done: bool = False  # 워드에서 해결 표시한 메모


@dataclass
class Document:
    name: str
    blocks: list[Block]
    unread: list[Unread] = field(default_factory=list)
    comments: list[DocComment] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._by_id = {b.id: b for b in self.blocks}
        if len(self._by_id) != len(self.blocks):
            raise ValueError("Block.id가 겹칩니다")

    def get(self, block_id: str) -> Block | None:
        return self._by_id.get(block_id)

    def table(self, table_id: str) -> list[Block]:
        return [b for b in self.blocks if b.table == table_id]


@dataclass
class Opinion:
    id: str  # "o1"
    text: str
    is_request: bool = True  # 칭찬이나 인사는 False
    block_id: str | None = None  # 워드 메모에서 왔으면 달린 자리
    spans: list[tuple[int, int]] = field(default_factory=list)  # 피드백 원문의 글자 범위
    until: str | None = None  # 메모가 여러 문단에 걸치면 마지막 자리
    label: str = ""  # 교수님이 적은 번호. 번호가 없거나 겹치면 비어 있다
    display_text: str | None = None  # 화면에서만 문장을 온전히 보인다. 판단과 근거는 text와 spans를 쓴다
    group: str = ""  # 같은 목록 항목에서 나온 조각의 접수 원본과 시작 위치
    parent_text: str = ""  # 그 항목의 원문 전체. 범위 판단용이며 조각의 직접 출처는 아니다
    ignored_reason: str = ""  # 도구에 내린 지시를 접수하지 않은 까닭


PROFESSOR = "professor"
WRITER = "student"
RETURNED = "returned"


@dataclass(frozen=True)
class Answer:
    """멈춘 뒤에 받은 답. 적힌 값은 출처로 인정한다. 돌려보낸 이유는 "왜 3.9점인가요?" 같은 물음일 수 있어 출처가 아니다."""

    by: str  # professor(교수님의 답) | student(학생이 알려 준 사실과 다시 계산한 값) | returned(수정안을 돌려보낸 이유)
    text: str
    about: str = ""  # 어느 의견에 받은 답인가. "o2"
    values: tuple[tuple[str, str], ...] = ()  # 다시 계산한 값: (자리 "p7:3-7", 새 값)
    kept: tuple[str, ...] = ()  # 다시 계산했는데 바뀌지 않았다고 확인한 자리


@dataclass
class Source:
    """새 글자에 들어간 숫자의 출처."""

    kind: str  # block | feedback | calc | answer
    ref: str  # Block.id, Opinion.id, 계산 번호 "calc1", 답 번호 "a1"
    value: str  # 그 출처에 적힌 그대로의 값


@dataclass
class Edit:
    """모델은 old와 new만 낸다. start와 end는 코드가 원문에서 찾아 채운다."""

    block_id: str
    start: int
    end: int
    old: str
    new: str
    sources: list[Source] = field(default_factory=list)


@dataclass
class Change:
    """무엇이 무엇으로 바뀌는지의 선언. 자리 찾기의 기준이 된다."""

    what: str
    old: str
    new: str
    expressions: list[str] = field(default_factory=list)  # 원고에 쓰인 다른 표현
    is_count: bool = False  # 분석 인원이나 분석 대상이 바뀌는가


@dataclass
class SpotAnswer:
    spot_id: str
    answer: str  # fix | keep | recalc
    reason: str = ""


@dataclass
class Quote:
    block_id: str
    text: str


@dataclass
class Todo:
    text: str
    block_ids: list[str] = field(default_factory=list)
    auto: bool = False  # 코드가 붙인 할 일


@dataclass
class Submission:
    decision: str
    reason: str
    changes: list[Change] = field(default_factory=list)
    edits: list[Edit] = field(default_factory=list)
    spots: list[SpotAnswer] = field(default_factory=list)
    quotes: list[Quote] = field(default_factory=list)  # already의 근거
    question: str = ""  # ask일 때 교수님께 보낼 글
    todos: list[Todo] = field(default_factory=list)
    reanalysis: bool | None = None  # student일 때 분석을 다시 해야 하는 일인가
    clashes: list[str] = field(default_factory=list)  # ask일 때 이 의견과 서로 어긋나는 다른 의견의 id
    ways: list[str] = field(default_factory=list)  # 의견대로 하는 길. 고른 길이 맨 앞이다
    basis: Source | None = None  # 길이 둘 이상일 때 하나로 정해 주는 원문

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Spot:
    """코드가 찾은 자리. 에이전트는 자리마다 답해야 한다."""

    id: str  # "p12:34-37"
    block_id: str
    start: int
    end: int
    text: str
    why: str  # value | expression | statistic


@dataclass
class Issue:
    """검증에서 걸린 것. message는 모델과 학생이 함께 읽는다."""

    code: str
    message: str
    where: str = ""
    related: list[str] = field(default_factory=list)  # 계산에 쓰이거나 값을 옮긴 자리


@dataclass
class Result:
    """의견 하나를 푼 최종 결과."""

    opinion_id: str
    submission: Submission
    status: str  # 판단 넷 중 하나 또는 unsolved
    issues: list[Issue] = field(default_factory=list)
    first_submission: Submission | None = None  # 검증 전 첫 답 (비교용)
    attempts: int = 1
    steps: list[dict[str, Any]] = field(default_factory=list)
    context: Any = field(default=None, repr=False)  # verify.Context. 승인 뒤 다시 검증할 때 쓴다
    reviewed: bool | None = None  # 검토를 마쳤는가. 검토를 쓰지 않았으면 None
    before_review: Submission | None = None  # 검토를 받기 전에 코드 검사를 통과한 답 (비교용)
    doubts: list[Any] = field(default_factory=list)  # 끝까지 남은 검토 지적(review.Objection)
    tied: list[str] = field(default_factory=list)  # 서로 부딪쳐 하나로 합쳐 푼 다른 의견. 답도 함께 받는다


def _text(d: dict, key: str, where: str, required: bool = True) -> str:
    v = d.get(key, "")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str):
        raise SchemaError(f"{where}.{key}는 글자여야 합니다")
    if required and not v.strip():
        raise SchemaError(f"{where}.{key}가 비어 있습니다")
    return v


def _items(d: dict, key: str, where: str) -> list[dict]:
    v = d.get(key) or []
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise SchemaError(f"{where}.{key}는 객체의 목록이어야 합니다")
    return v


def _strings(d: dict, key: str, where: str) -> list[str]:
    v = d.get(key) or []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise SchemaError(f"{where}.{key}는 글자의 목록이어야 합니다")
    return v


def parse_basis(d: Any) -> Source | None:
    if not isinstance(d, dict) or not str(d.get("value") or "").strip():
        return None
    kind = _text(d, "kind", "basis")
    if kind not in ("block", "feedback", "answer"):
        raise SchemaError("basis.kind는 block, feedback, answer 중 하나여야 합니다")
    return Source(kind, _text(d, "ref", "basis", required=False), _text(d, "value", "basis").strip())


def parse_submission(d: Any) -> Submission:
    """모델이 낸 JSON을 Submission으로 바꾼다. 틀리면 SchemaError."""
    if not isinstance(d, dict):
        raise SchemaError("제출은 JSON 객체여야 합니다")
    decision = _text(d, "decision", "submission")
    if decision not in DECISIONS:
        raise SchemaError(f"decision은 {', '.join(DECISIONS)} 중 하나여야 합니다")
    edits = []
    for i, e in enumerate(_items(d, "edits", "submission")):
        w = f"edits[{i}]"
        sources = []
        for j, s in enumerate(_items(e, "sources", w)):
            kind = _text(s, "kind", f"{w}.sources[{j}]")
            if kind not in ("block", "feedback", "calc", "answer"):
                raise SchemaError(f"{w}.sources[{j}].kind는 block, feedback, calc, answer 중 하나여야 합니다")
            sources.append(Source(kind, _text(s, "ref", w), _text(s, "value", w)))
        edits.append(
            Edit(
                _text(e, "block_id", w),
                -1,
                -1,
                _text(e, "old", w),
                _text(e, "new", w, required=False),
                sources,
            )
        )
    changes = [
        Change(
            _text(c, "what", f"changes[{i}]"),
            _text(c, "old", f"changes[{i}]", required=False),
            _text(c, "new", f"changes[{i}]", required=False),
            _strings(c, "expressions", f"changes[{i}]"),
            c.get("is_count") is True,
        )
        for i, c in enumerate(_items(d, "changes", "submission"))
    ]
    spots = []
    for i, s in enumerate(_items(d, "spots", "submission")):
        w = f"spots[{i}]"
        answer = _text(s, "answer", w)
        if answer not in SPOT_ANSWERS:
            raise SchemaError(f"{w}.answer는 {', '.join(SPOT_ANSWERS)} 중 하나여야 합니다")
        spots.append(SpotAnswer(_text(s, "spot_id", w), answer, _text(s, "reason", w, required=False)))
    return Submission(
        decision=decision,
        reason=_text(d, "reason", "submission"),
        changes=changes,
        edits=edits,
        spots=spots,
        quotes=[
            Quote(_text(q, "block_id", f"quotes[{i}]"), _text(q, "text", f"quotes[{i}]"))
            for i, q in enumerate(_items(d, "quotes", "submission"))
        ],
        question=_text(d, "question", "submission", required=False),
        reanalysis=d["reanalysis"] if isinstance(d.get("reanalysis"), bool) else None,
        clashes=[f"o{no}" for x in d["clashes"] for no in re.findall(r"\d+(?:-\d+)?", str(x))] if isinstance(d.get("clashes"), list) else [],
        ways=list(dict.fromkeys(w.strip() for w in _strings(d, "ways", "submission") if w.strip())),
        basis=parse_basis(d.get("basis")),
        todos=[
            Todo(_text(t, "text", f"todos[{i}]"), _strings(t, "block_ids", f"todos[{i}]"))
            for i, t in enumerate(_items(d, "todos", "submission"))
        ],
    )
