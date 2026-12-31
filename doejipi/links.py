"""걸린 의견 찾기: 앞 의견을 다시 계산하면 값이 바뀔 수 있는 뒤 의견을 찾는다. 모델을 쓰지 않는다.

문단이 아니라 값으로 본다. 같은 문단을 고쳐도 바뀔 값과 상관없으면 걸리지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

from .context import _span, _touches
from .derived import related
from .find import (
    _STAT_TEXT,
    CASES,
    PERSON,
    Number,
    _memo,
    block_numbers,
    caption_of,
    cells,
    changed_numbers,
    compatible,
    family,
    find_spots,
    find_text,
    numbers,
    ratio_fits,
    table_totals,
    values_in,
)
from .schema import (
    ALREADY,
    FIX,
    SPOT_KEEP,
    SPOT_RECALC,
    STUDENT,
    Block,
    Change,
    Document,
    Edit,
    Result,
    Source,
)
from .verify import Calculation, apply_text, locate


@dataclass(frozen=True)
class Link:
    before: str  # 먼저 끝내야 하는 의견
    after: str  # 그 뒤에 값이 바뀔 수 있는 의견
    block_ids: list[str]  # 겹치는 자리
    why: str  # 화면에 그대로 보이는 문장


@dataclass(frozen=True)
class _Moving:
    """앞 의견이 바꿀 값 하나의 자리."""

    block_id: str
    start: int
    end: int
    number: Number | None  # 숫자가 아닌 글이면 None
    text: str  # 화면에 보일 글


def links(doc: Document, results: Sequence[Result]) -> list[Link]:
    out = []
    for a in results:
        moving = _moving(doc, a)
        if not moving:
            continue
        for b in results:
            hit = _uses(doc, b, moving) if b.opinion_id != a.opinion_id else []
            if hit:
                at = {m.block_id for m in hit}
                out.append(Link(a.opinion_id, b.opinion_id, [x.id for x in doc.blocks if x.id in at], _why(a, b, hit)))
    return out


def rests_on(doc: Document, r: Result, edits: Sequence[Edit]) -> list[str]:
    """이 답이 출처로 쓴 자리 가운데 다른 의견의 수정(edits)이 바꾸는 것. 옛값을 썼든 새 값을 썼든 찾는다."""
    if r.status not in (FIX, ALREADY):
        return []
    edits = [e for raw in edits for e in locate(doc, raw)[0]]
    if not edits:
        return []
    moving = []
    for e in edits:
        b = doc.get(e.block_id)
        if b is None:
            continue
        new = replace(b, text=apply_text(b.text, [e]))
        for x, end, text in ((b, e.end, e.old), (new, e.start + len(e.new), e.new)):
            there = [n for n in block_numbers(doc, x) if n.start < end and e.start < n.end]
            moving += [_Moving(b.id, n.start, n.end, n, "") for n in there]
            if not there and len(text.strip()) > 1:
                moving.append(_Moving(b.id, e.start, end, None, text.strip()))
    calcs = getattr(r.context, "calcs", None) or {}
    # 교수님이나 학생이 직접 준 값은 원고에서 온 것이 아니다
    hit = {m.block_id for e in r.submission.edits for m in _from_sources([s for s in e.sources if s.kind != "answer"], values_in(e.new), moving, calcs, set())}
    if r.status == ALREADY:
        hit.update(e.block_id for e in edits if _quote_touched(doc, r, e))
        # 근거로 옮긴 문장과 그 문장이 속한 표의 계산 관계만 본다. 조사 중 시험한 셈은 근거가 아니다.
    hit.update(kept_on(r, edits))
    return [x.id for x in doc.blocks if x.id in hit]


def kept_on(r: Result, edits: Sequence[Edit]) -> set[str]:
    """유지의 근거가 바뀐 자리. 다른 의견이 같은 값으로 사본을 마저 고치면 유지 판단을 뒤집은 것이 아니다."""
    ranges = [_span(a.spot_id) for a in r.submission.spots if a.answer == SPOT_KEEP]
    if r.status != ALREADY and not ranges:
        return set()
    wanted = {c.new for c in r.submission.changes if c.new}
    values = [values_in(x) for x in wanted]
    hit = {e.block_id for e in edits if any(i == e.block_id and _touches(e, s, z) for i, s, z in ranges) and (
        r.status == ALREADY or not (e.new in wanted or (v := values_in(e.new)) and v in values)
    )}
    if r.context:
        inputs = {i for rel in related(r.context, r.submission) for i in (rel.target, *rel.inputs)}
        hit.update(e.block_id for e in edits if e.block_id in inputs)
    return hit


def _quote_touched(doc: Document, r: Result, e: Edit) -> bool:
    b = doc.get(e.block_id)
    if b is None:
        return False
    return any(
        s < end and e.start < z or s < e.start < z and e.start == end
        for q in r.submission.quotes if q.block_id == b.id
        for text, end in ((b.text, e.end), (apply_text(b.text, [e]), e.start + len(e.new)))
        for s, z in find_text(text, q.text)
    )


def order(opinion_ids: Sequence[str], links: Iterable[Link]) -> list[str]:
    """먼저 할 일부터. 앞뒤가 서로 물린 의견끼리는 원래 순서를 지킨다."""
    ids = list(dict.fromkeys(opinion_ids))
    ahead: dict[str, set[str]] = {i: set() for i in ids}  # 나보다 먼저 끝나야 하는 의견
    for x in links:
        if x.before in ahead and x.after in ahead and x.before != x.after:
            ahead[x.after].add(x.before)
    for k in ids:  # 건너서 이어진 것까지
        for i in ids:
            if k in ahead[i]:
                ahead[i] |= ahead[k]
    out: list[str] = []
    while len(out) < len(ids):
        left = [i for i in ids if i not in out]
        for i in left:
            ring = [j for j in left if j == i or (j in ahead[i] and i in ahead[j])]
            if all(j in ring or j in out for j in ahead[i]):
                out += ring
                break
    return out


def _why(a: Result, b: Result, hit: list[_Moving]) -> str:
    names = list({(m.number.value, family(m.number.unit)) if m.number else m.text: m.text for m in reversed(hit)}.values())[::-1]
    what = ", ".join(names[:2]) + (" 등" if len(names) > 2 else "")
    no = a.opinion_id.removeprefix("o")
    when = f"{no}번 의견대로 다시 분석하면" if _recounts(a) else f"{no}번 의견에서 남겨 둔 값을 다시 계산하면"
    where = "근거로 든 문장의" if b.status == ALREADY else "여기에 쓴"
    return f"{when} {where} {what}도 바뀔 수 있습니다."


# --- 앞 의견이 바꿀 값 ---

_CITE = re.compile(r"\((?:[^()]*,\s*)?(?:19|20)\d{2}[a-z]?\)")
_NOT_ANALYSED = re.compile(r"배포|배부|회수|발송|모집단|재학(?!생?\s*$)|전교생|정원|기준|목표")
_COLLECTED = re.compile(r"\s?[명부인건]?[을를이가]?\s?(?:배포|배부|회수|발송|나누어|돌려받)")
_NOT_RESULT = re.compile(r"(?:회수|응답)[율률][^.]{0,6}$")


def _recounts(r: Result) -> bool:
    return r.status == STUDENT and (r.submission.reanalysis is True or any(c.is_count for c in r.submission.changes))


def _moving(doc: Document, r: Result) -> list[_Moving]:
    found: dict[tuple[str, int, int], _Moving] = {}

    def add(b: Block, start: int, end: int, n: Number | None = None) -> None:
        n = n or next((x for x in block_numbers(doc, b) if x.start < end and start < x.end), None)
        found.setdefault((b.id, start, end), _Moving(b.id, start, end, n, _shown(b, start, end, n)))

    if r.status in (FIX, STUDENT):
        for a in r.submission.spots:
            m = re.fullmatch(r"(.+):(\d+)-(\d+)", a.spot_id)
            b = doc.get(m[1]) if m else None
            if a.answer == SPOT_RECALC and m and b and int(m[2]) < int(m[3]) <= len(b.text):
                add(b, int(m[2]), int(m[3]))
    if _recounts(r):
        keep = {a.spot_id for a in r.submission.spots if a.answer == SPOT_KEEP}
        for b, n in analysis(doc, r.submission.changes):
            if f"{b.id}:{n.start}-{n.end}" not in keep:
                add(b, n.start, n.end, n)
    return list(found.values())


def _shown(b: Block, start: int, end: int, n: Number | None) -> str:
    if n is None:
        return f"「{b.text[start:end][:20]}」"
    unit = "" if n.unit in (None, "통계") else str(n.unit)
    m = re.match(r"\s?" + re.escape(unit), b.text[n.end :])
    return b.text[n.start : n.end] + (m.group() if m else unit)


# --- 무엇의 값인가 ---

_WORD_NAMES = {
    "평균": r"평균|[Mm]eans?\b",
    "표준편차": r"표준\s?편차|[Ss]tandard deviations?",
    "표준오차": r"표준\s?오차",
    "p": r"유의\s?확률",
    "r": r"상관(?:\s?계수)?|[Cc]orrelations?\b",
    "B": r"비표준화(?:된)?\s?(?:회귀\s?)?계수",
    "β": r"(?<!비)표준화(?:된)?\s?(?:회귀\s?)?계수|β",
    "α": r"신뢰도|크론바흐|Cronbach|α",
    "VIF": r"분산\s?팽창\s?(?:계수|지수|요인)|VIF",
    "더빈-왓슨": r"더빈\s?[-–]?\s?왓슨|Durbin\s?[-–]\s?Watson",
    "R²": r"결정\s?계수|R²",
    "d": r"효과\s?크기",
    "신뢰구간": r"신뢰\s?구간|CI\b",
    "자유도": r"자유도",
    "공차": r"공차",
    "카이제곱": r"카이\s?제곱|χ²",
    **{x: x for x in ("중앙값", "최솟값", "최댓값", "왜도", "첨도", "정확도", "정밀도", "재현율", "F1", "설명력", "제곱합")},
}
_SYMBOLS = {"M": "평균", "SD": "표준편차", "SE": "표준오차", "df": "자유도", "χ²": "카이제곱", **{x: x for x in ("t", "F", "z", "p", "r", "B", "β", "α", "R²", "d", "VIF")}}
_WORD = re.compile("|".join(f"(?P<n{i}>{x})" for i, x in enumerate(_WORD_NAMES.values())))
_SYMBOL = re.compile(rf"(?<![A-Za-z])(?:{'|'.join(sorted(_SYMBOLS, key=len, reverse=True))})(?![A-Za-z\d²])")
_BEFORE_SIGN = re.compile(r"([A-Za-zΑ-Ωα-ω][\w²-]*)\s*(?:\([^()]*\))?\s*[=<>≤≥]\s*$")  # CFI=.95처럼 표에 없는 이름도 그대로 이름으로 쓴다
_JUST_BEFORE = re.compile(r"\)?\s*(?:값|점수)?\s*(?:\([^()]*\))?\s*(?:은|는|이|가|의)?\s*(?:약|각각|모두)?\s*[=:<>≤≥]?\s*")
_JOINED = r"\s*(?:에서|부터|~|∼|〜|–|-|−|와|과|및|,|·|/|and|to)\s*(?:각각\s*)?"  # 1.02에서 1.12, 3.71과 3.97
_PHASE = re.compile(r"사전|사후|직후|지연|추후")
_BEFORE_AFTER = {"전": "사전", "후": "사후"}


def _word_names(text: str) -> list[tuple[str, int]]:
    names = list(_WORD_NAMES)
    return [(names[int(str(m.lastgroup)[1:])], m.end()) for m in _WORD.finditer(text)]


def _head_names(text: str) -> list[str]:
    """머리글에 적힌 통계 이름. "M(SD)"이면 둘이다."""
    symbols = [_SYMBOLS[x] for x in _SYMBOL.findall(text)] if _SYMBOL.match(text.strip()) else []
    return list(dict.fromkeys(symbols + [x for x, _ in _word_names(text)]))


def heads(doc: Document, table: str) -> tuple[dict[int, list[str]], int]:
    """(열마다 머리글, 머리글이 차지한 줄 수). 집단 이름 아래에 평균과 표준편차를 나눈 두 줄짜리 머리글도 읽는다."""
    known = _memo(doc).setdefault("heads", {})
    if table not in known:
        at = {(r or 0, c or 0): x.text for (r, c), x in cells(doc, table).items()}
        last = 1
        while (row := [x for (r, c), x in at.items() if r == last + 1 and c > 1]) and any(map(_head_names, row)) and not any(re.search(r"\d", x) for x in row):
            last += 1
        parts = {}
        for col in {c for _, c in at}:
            parts[col] = [at[r, col] for r in range(1, last + 1) if (r, col) in at]
            if last > 1 and (1, col) not in at:  # 옆으로 합친 칸은 왼쪽 칸의 글이 머리글이다
                parts[col][:0] = [at[1, c] for c in [max((c for r, c in at if r == 1 and c < col), default=0)] if c]
        known[table] = parts, last
    return known[table]


def _row_labels(doc: Document, b: Block) -> list[str]:
    return [x.text for (r, c), x in cells(doc, b.table).items() if r == b.row and (c or 0) < (b.col or 0) and not re.fullmatch(r"[\d\s.,%()*+\-−]*", x.text)]


def name_of(doc: Document, b: Block, n: Number) -> str:
    """무엇의 값인가: "r", "β", "평균". 알 수 없으면 빈 글."""
    said, sure = _said(b.text, n)
    if not b.table or said and sure:
        return said
    names = list(dict.fromkeys(x for p in heads(doc, b.table)[0].get(b.col or 0, []) for x in _head_names(p)))
    if not names and n.unit in (None, "통계", "점"):  # 줄마다 평균, 표준편차를 적은 표
        names = [x for p in _row_labels(doc, b) for x in _head_names(p) if re.fullmatch(rf"(?:{_WORD_NAMES.get(x, x)}|{_SYMBOL.pattern})\s*(?:값|\(.*\))?", p.strip())]
    inside = [x.start for x in block_numbers(doc, b) if x.role == "value"]
    if len(names) > 1 and len(names) == len(inside):
        return names[inside.index(n.start)]
    if not names and n.value % 1 and n.unit is None and "상관" in _title(doc, b.table):
        return "r"
    return names[0] if len(names) == 1 else ""


def _said(text: str, n: Number) -> tuple[str, bool]:
    """글에서 숫자 앞에 적힌 이름과, 그 이름이 바로 앞에 있는지."""
    before = text[_sentence(text, n.start)[0] : n.start]
    if n.name == "척도":
        return "", False
    if re.search(r"(?<![A-Za-z])(?:t|F|χ²)\s*\([\d.,\s]*$", before) and re.match(r"[\d.,\s]*\)", text[n.end :]):
        return "자유도", True
    if m := _BEFORE_SIGN.search(before):
        adjusted = re.search(r"(?:수정|조정|[Aa]dj)\S*\s*$", before[: m.start()])
        return "" if m[1] in "Nn" else ("수정된 " if adjusted else "") + _SYMBOLS.get(m[1], m[1]), True
    said = _word_names(before)
    if said and _JUST_BEFORE.fullmatch(before[said[-1][1] :]):
        return said[-1][0], True
    ahead = [x for x in numbers(text) if x.end <= n.start]
    if ahead and ahead[-1].role == "value" and (family(ahead[-1].unit) == family(n.unit) or n.unit is None and n.value % 1):
        between = text[ahead[-1].end : n.start]
        if re.fullmatch(re.escape(_unit_text(text, ahead[-1])) + _JOINED, between):  # "1.02에서 1.12"의 뒤쪽은 앞쪽과 이름이 같다
            return _said(text, ahead[-1])
    if n.unit not in (None, "통계"):
        return "", False
    left = re.sub(r"\([^()]*[=<>≤≥][^()]*\)", "", before)  # (F=25.74, p<.001)의 이름은 뒤에 오는 값의 이름이 아니다
    said = _word_names(left)
    return (said[-1][0], False) if said else ("", False)


def _unit_text(text: str, n: Number) -> str:
    m = re.match(r"\s?" + re.escape(n.unit or ""), text[n.end :]) if n.unit not in (None, "통계") else None
    return m.group() if m else ""


def phase_of(doc: Document, b: Block, n: Number) -> str:
    """사전과 사후 가운데 어느 때의 값인가. 하나로 정해지지 않으면 빈 글."""
    if b.table:
        labels = [*heads(doc, b.table)[0].get(b.col or 0, []), *_row_labels(doc, b)]
        found = {x for t in labels for x in _PHASE.findall(t)} | {_BEFORE_AFTER[m[1]] for t in labels if (m := re.search(r"[가-힣]\s(전|후)$", t.strip()))}
    else:
        start = max([_sentence(b.text, n.start)[0], *(x.end for x in numbers(b.text) if x.end <= n.start)])
        found = set(_PHASE.findall(b.text[start : n.start]))
    return found.pop() if len(found) == 1 else ""


# --- 다시 분석하면 바뀌는 값 ---

_BOUND = re.compile(r"\s*(?:점|%|회|분|초|명|건|개)?\s*(?:이상|이하|미만|초과|이내|안에|[을를]\s?(?:넘|웃돌))")
_LEVEL = re.compile(r"(?:유의\s?수준|신뢰\s?수준|기준|목표)[가-힣]{0,2}\s*(?:p\s*)?[=<≤]?\s*$|[*†]\s*p\s*[<≤=]\s*$")  # 유의수준 .05, "* p<.05" 같은 별표 풀이
_RESULTS = re.compile(r"상관|회귀|기술\s?통계|검정|검증|분산\s?분석|요인\s?분석|신뢰도|[Cc]orrelation|[Rr]egression")
_OURS = re.compile(r"본\s?(?:연구|조사|실험|논문|팀)|이\s연구|이번\s?(?:연구|조사|실험)|[Tt]his study")
_PILOT = re.compile(r"예비\s?(?:조사|연구|검사|설문|실험)|사전\s?(?:조사|설문)|파일럿|[Pp]ilot|개발\s?당시|원\s?(?:척도|도구)")
_LIKE = re.compile(r"달리|같이|마찬가지|비슷|일치|대로")
_ADAPTED = re.compile(r"사용|활용|수정|보완|번안")
_TRIALS = re.compile(r"(?:시험|시행|측정|반복|요청|전송|호출|실행)\s?(?:횟수|건수|수)(?![가-힣])|기록\s?수|\d+\s?(?:회|번|장|건|대)(?:씩)?[^.]{0,20}(?:쟀|재었|측정|보내|시험)")
_PEOPLE = re.compile(r"참여자|참가자|응답자|이용자|사용자|대상자|피험자|학생|사람|\d\s?명")


def fixed(b: Block, n: Number) -> bool:
    """3.5점 이상, 유의수준 .05처럼 분석을 다시 해도 그대로인 기준값인가."""
    return bool(_BOUND.match(b.text, n.end) or _LEVEL.search(b.text[: n.start]))


def analysis(doc: Document, changes: list[Change]) -> list[tuple[Block, Number]]:
    """다시 분석하면 바뀌는 값: 분석 인원, 그 인원으로 만든 표의 값, 글 속의 통계값.

    changes에 인원 변경(is_count)이 없으면 분석 방법만 바뀌는 것으로 본다. 이때 인원과, 인원끼리 나눈 비율은 그대로다.
    """
    return _analysis(doc, changes)[0]


def unsure(doc: Document, changes: list[Change]) -> list[tuple[Block, Number]]:
    """바뀔 수 있지만 코드가 정할 수 없는 값: 방법에 적은 신뢰도, 글에만 나오는 집단의 인원. 학생에게 묻는다."""
    return _analysis(doc, changes)[1]


def _analysis(doc: Document, changes: list[Change]) -> tuple[list[tuple[Block, Number]], list[tuple[Block, Number]]]:
    recounted = any(c.is_count for c in changes)
    said = [n for c in changes if c.is_count for n in changed_numbers(c)]
    tables = list(dict.fromkeys(b.table for b in doc.blocks if b.table))
    if not said:  # 몇 명이 바뀌는지 적지 않았으면 표를 만든 인원으로 본다
        said = [Number(v, PERSON, 0, 0, str(v)) for t in tables for v in table_totals(doc, t)]
    counts = {n.value for n in said}
    out: dict[tuple[str, int], tuple[Block, Number]] = {}
    ask: dict[tuple[str, int], tuple[Block, Number]] = {}

    def add(b: Block, n: Number, sure: bool = True) -> None:
        if recounted or not (family(n.unit) == PERSON or family(n.unit) == "%" and ratio_fits(doc, b, n)):
            (out if sure else ask).setdefault((b.id, n.start), (b, n))

    # 표: 바뀌는 인원이나 그 안의 집단을 센 표. 다른 사람들을 센 표와, 사람이 아니라 기기나 시행을 잰 표는 건드리지 않는다
    apart = [t for t in tables if recounted and {family(n.unit) for n in said} <= {PERSON, None} and _other_subject(doc, t)]
    groups, left, shown = set(counts), [t for t in tables if t not in apart], set()
    while True:
        mine = [t for t in left if _same_people(doc, t, groups)]
        if not mine:
            break
        left = [t for t in left if t not in mine]
        for t in mine:
            for b, n in _table_values(doc, t):
                add(b, n)
                if family(n.unit) == PERSON and n.value >= 10:
                    groups.add(n.value)
                elif n.value % 1:
                    shown.add(n.value)
    measured = [n for t in apart for _, n in _table_values(doc, t) if n.value not in shown]

    # 글: 그 인원이 적힌 곳
    for s in find_spots(doc, [Change("분석 인원", f"{n.text}{n.unit or PERSON}", "") for n in said])[0]:
        b = doc.get(s.block_id)
        assert b is not None
        whose = _whose(doc, b, s.start)
        if b.table and b.table in (*left, *apart) or _COLLECTED.match(b.text, s.end) or _NOT_RESULT.search(b.text[: s.start]) or whose == "theirs":
            continue
        for n in block_numbers(doc, b):
            if n.start < s.end and s.start < n.end:
                add(b, n, whose == "ours")

    # 글: 평균, 검정값, 비율
    for b in doc.blocks:
        if b.table or b.kind == "header" or any("참고문헌" in s for s in b.section):
            continue
        stats, here = _stat_spans(b.text), numbers(b.text, b.kind == "heading")
        for n in here:
            if n.role != "value" or fixed(b, n) or _NOT_RESULT.search(b.text[: n.start]):
                continue
            start, end, _ = _sentence(b.text, n.start)
            line = [m for m in here if start <= m.start < end and family(m.unit) == PERSON and m.role == "value"]
            whose, (name, near) = _whose(doc, b, n.start), _said(b.text, n)
            if family(n.unit) == PERSON:
                if whose != "theirs" and any(n in run for run in runs([(m, m.value) for m in line if m.value not in counts], counts)):
                    add(b, n, False)  # 재학생은 289명, 휴학생은 9명(더하면 분석 인원 298명)
                continue
            if any(n.value == m.value and (n.unit and family(n.unit) == family(m.unit) or _tells(doc, b, t)) for t in apart for m in measured):
                continue
            decimal, known = n.value % 1 != 0, n.value in shown and n.value % 1
            others = bool(line and groups) and not {m.value for m in line} & groups
            stat = any(s < n.end and n.start < e for s, e in stats) or near and name not in ("", "α") and (decimal or name == "자유도")
            if known and whose != "theirs":
                add(b, n)
            elif not others and whose != "theirs" and (stat or (name or n.unit == "점") and decimal or family(n.unit) == "%" and not re.match(r"[%\s]*(?:신뢰|CI)", b.text[n.end :])):
                add(b, n, whose == "ours" and (stat or family(n.unit) == "%"))
    return list(out.values()), [x for k, x in ask.items() if k not in out]


def runs(items: list[tuple], wholes: set[Decimal]) -> list[list]:
    """차례로 더하면 전체가 되는 묶음들(남 + 여, 석사 + 박사). 처음부터 끝까지 나누어떨어질 때만."""
    for whole in wholes:
        out, now, total = [], [], Decimal(0)
        for x, v in items:
            now, total = [*now, x], total + v
            if total == whole and len(now) > 1:
                out, now, total = [*out, now], [], Decimal(0)
        if out and not now:
            return out
    return []


def _whose(doc: Document, b: Block, at: int) -> str:
    """이 연구의 값인가(ours), 다른 논문이나 예비조사의 값인가(theirs). 정할 수 없으면 unsure."""
    start, _, line = _sentence(b.text, at)
    before = b.text[start:at]
    marks = [(m.end(), kind) for kind, rx in (("ours", _OURS), ("cite", _CITE), ("pilot", _PILOT)) for m in rx.finditer(before)]
    if not marks:
        return "theirs" if any(_PILOT.search(s) for s in b.section) else "unsure" if _CITE.search(line) else "ours"
    last, kind = max(marks)
    if kind == "pilot":  # 사전조사와 사후조사를 견주는 연구이면 같은 사람의 값이다
        return "ours" if before[last - 5 : last].strip().startswith("사전") and any(re.search(r"사후\s?(?:조사|설문)", x.text) for x in doc.blocks) else "theirs"
    if kind == "cite":
        adapted = _ADAPTED.search(before[last:]) and re.search(_WORD_NAMES["α"], before[last:])  # 남의 척도를 써서 잰 신뢰도
        return "unsure" if adapted or _LIKE.search(before[last:]) else "theirs"
    return "ours"


def _sentence(text: str, at: int) -> tuple[int, int, str]:
    ends = [m.end() for m in re.finditer(r"(?<=[가-힣)」\"”])[.?!](?=\s|$)|\n", text)]
    s = max((e for e in ends if e <= at), default=0)
    e = min((e for e in ends if e > at), default=len(text))
    return s, e, text[s:e]


def _stat_spans(text: str) -> list[tuple[int, int]]:
    out = []
    for m in _STAT_TEXT.finditer(text):
        inside = [n for n in numbers(text) if n.start < m.end() and m.start() < n.end]
        if inside and re.match(r"[가-힣]", m.group()):  # "평균은 5점 만점에 3.84"에서 바뀌는 것은 3.84뿐이다
            inside = inside[-1:]
        out += [(n.start, n.end) for n in inside]
    return out


def _title(doc: Document, table: str) -> str:
    cap = caption_of(doc, table)
    return cap.text if cap else ""


def _table_values(doc: Document, table: str) -> list[tuple[Block, Number]]:
    cols, last = heads(doc, table)
    names = {c.row: c.text for c in doc.table(table) if c.col == 1}
    results = _RESULTS.search(_title(doc, table)) or any(re.search(r"\d\s?\*", c.text) for c in doc.table(table))
    out = []
    for c in doc.table(table):
        found = [n for n in block_numbers(doc, c) if n.role == "value" and not fixed(c, n)]
        if (c.row or 0) <= last or c.col == 1:
            out += [(c, n) for n in found if re.search(r"\(\s*[Nn]\s*=\s*$", c.text[: n.start])]  # 실험집단 (n=43)
            continue
        head = " ".join(cols.get(c.col or 0, []))
        if _NOT_ANALYSED.search(head) or _NOT_ANALYSED.search(names.get(c.row, "")):
            continue
        out += [(c, n) for n in found if family(n.unit) in (PERSON, "%", "통계") or n.unit in CASES or name_of(doc, c, n) or any(map(_head_names, cols.get(c.col or 0, []))) or results and n.unit is None and n.value % 1]
    return out


def _same_people(doc: Document, table: str, groups: set[Decimal]) -> bool:
    people = table_totals(doc, table) | {n.value for b, n in _table_values(doc, table) if family(n.unit) == PERSON and (b.row or 0) > heads(doc, table)[1] and b.col != 1}
    return bool(people & groups) if people else True


def _tells(doc: Document, b: Block, table: str) -> bool:
    """표를 말하는 문단인가."""
    m = re.search(r"표\s*(\d+(?:[-.]\d+)*)", _title(doc, table))
    return bool(m and b.kind != "caption" and re.search(rf"표\s*{re.escape(m[1])}(?![\d]|[-.]\d)", b.text))


def _other_subject(doc: Document, table: str) -> bool:
    """사람이 아니라 기기나 시행을 잰 표임이 적혀 있는가. 사람을 말하는 낱말이 하나라도 있으면 아니다."""
    said = [_title(doc, table), *(c.text for c in doc.table(table) if c.row == 1 or c.col == 1), *(b.text for b in doc.blocks if not b.table and _tells(doc, b, table))]
    return any(_TRIALS.search(x) for x in said) and not any(_PEOPLE.search(x) for x in said) and not table_totals(doc, table)


# --- 뒤 의견이 쓴 값 ---


def _uses(doc: Document, r: Result, moving: list[_Moving]) -> list[_Moving]:
    """moving 가운데 이 의견이 고치거나, 출처로 쓰거나, 계산에 넣은 것."""
    hit: list[_Moving] = []
    if r.status == ALREADY:
        for q in r.submission.quotes:
            b = doc.get(q.block_id)
            for s, e in find_text(b.text, q.text) if b else []:
                hit += [m for m in moving if m.block_id == q.block_id and m.start < e and s < m.end]
    elif r.status == FIX:
        calcs = getattr(r.context, "calcs", None) or {}
        for raw in r.submission.edits:
            for e in [raw] if raw.start >= 0 else locate(doc, raw)[0]:
                here = [m for m in moving if m.block_id == e.block_id and _changes(e, m)]
                hit += here + _from_sources(e.sources, values_in(e.new), moving, calcs, set())
                hit += [] if here else _unsourced(doc, e, moving)
    return [m for m in moving if m in hit]


def _changes(e: Edit, m: _Moving) -> bool:
    return m.start < e.start < m.end if e.start == e.end else e.start < m.end and m.start < e.end


def _from_sources(sources: list[Source], used: set[Decimal], moving: list[_Moving], calcs: dict[str, Calculation], seen: set[str]) -> list[_Moving]:
    out: list[_Moving] = []
    for s in sources:
        if s.kind == "calc":
            c = calcs.get(s.ref)
            if c and s.ref not in seen:
                seen.add(s.ref)
                put = {Decimal(x) for x in re.findall(r"\d+(?:\.\d+)?|\.\d+", c.expression)}
                # 식에 넣지 않은 재료는 값에 영향을 주지 않는다
                out += _from_sources([i for i in c.inputs if not values_in(i.value) or {abs(v) for v in values_in(i.value)} & put], put, moving, calcs, seen)
        elif s.kind == "block":
            there = [m for m in moving if m.block_id == s.ref]
            mine = numbers(s.value)
            mine = [n for n in mine if abs(n.value) in {abs(v) for v in used}] or mine  # 출처 문장에 숫자가 여럿이면 실제로 옮긴 것만
            out += [m for m in there if (any(m.number and n.value == m.number.value and compatible(n.unit, m.number.unit) for n in mine) if mine else m.number is None and (s.value in m.text or m.text.strip("「」") in s.value))]
        else:
            out += _same_value(numbers(s.value), moving)
    return out


def _unsourced(doc: Document, e: Edit, moving: list[_Moving]) -> list[_Moving]:
    """출처를 적지 않고 의견에 적힌 값을 넣은 수정."""
    told = {v for s in e.sources for v in values_in(s.value)}
    b = doc.get(e.block_id)
    if b is None or any(s.kind == "calc" for s in e.sources):
        return []
    now = block_numbers(doc, replace(b, text=apply_text(b.text, [e])))  # 바뀐 글자만 보면 단위를 알 수 없다
    return _same_value([n for n in now if n.start < e.start + len(e.new) and e.start < n.end and n.value not in told], moving)


def _same_value(found: list[Number], moving: list[_Moving]) -> list[_Moving]:
    """자리를 모르고 값만 알 때. 우연히 같기 쉬운 값은 빼고 인원과 소수 둘째 자리까지 적은 값만 본다."""
    sure = [n for n in found if n.role == "value" and (n.value >= 10 if family(n.unit) == PERSON else int(n.value.as_tuple().exponent) <= -2)]
    return [m for m in moving for n in sure if m.number and n.value == m.number.value and compatible(n.unit, m.number.unit)]
