"""다시 계산한 값을 표로 받아 코드가 직접 원고에 넣는다. 이 길에서는 모델이 숫자를 쓰지 않는다."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from .find import (
    _TOTAL,
    CASES,
    PERSON,
    Number,
    block_numbers,
    caption_of,
    changed_numbers,
    compatible,
    family,
    find_spots,
    numbers,
    rounds_to,
)
from .josa import fit
from .links import _whose, analysis, fixed, heads, name_of, phase_of, runs, unsure
from .numerals import keep_written_number
from .reanalysis import analysed_places
from .schema import (
    FIX,
    SPOT_KEEP,
    WRITER,
    Answer,
    Block,
    Change,
    Document,
    Edit,
    Opinion,
    Source,
    Spot,
    SpotAnswer,
    Submission,
    Todo,
)
from .verify import Calculation

_PEOPLE = (PERSON, *sorted(CASES))  # 분석한 하나하나를 세는 단위. 사람일 수도, 기록일 수도 있다
_SIGN = re.compile(r"[=<>≤≥]\s*$")
_TYPED = re.compile(r"([=<>≤≥]?)\s*([-−]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?)")


class RecountError(ValueError):
    """채운 값을 받을 수 없을 때. 줄마다 이유를 담고, 이유는 화면에 그대로 보인다."""

    def __init__(self, problems: dict[str, str]):
        super().__init__(" ".join(dict.fromkeys(problems.values())))
        self.problems = problems


@dataclass(frozen=True)
class Row:
    """학생이 채울 값 하나. 표의 값이 글에도 나오면 함께 묶어 한 번만 묻는다."""

    id: str  # 첫 자리. "t2r2c3p0:0-4"
    old: str  # "14.2". 부등호가 있으면 "<.001"
    unit: str
    group: str  # 표 제목이나 절 이름. 화면에서 한데 모아 보인다
    label: str
    spots: tuple[str, ...]  # 함께 바뀌는 자리
    is_count: bool = False
    again: bool = False  # 함께 바뀌는지 코드가 정할 수 없다. 학생이 정한다
    parts: tuple[str, str] | None = None  # 비율이면 (나눠지는 줄, 나누는 줄). 묻지 않고 코드가 계산한다
    given: str = ""  # 다른 의견에서 이미 넣은 새 값. 분석을 함께 다시 했으면 같은 값이다


def _span(b: Block, n: Number) -> tuple[int, int]:
    """부등호나 등호까지 한 덩어리로 본다. p<.001이 p=.032로 바뀔 수 있다."""
    m = _SIGN.search(b.text[: n.start])
    return (m.start() if m else n.start), n.end


_VALUE_ONLY = re.compile(r"[\d\s.,%()<>=*+\-−]+")


def _label(doc: Document, b: Block, n: Number) -> tuple[str, str]:
    """(어디에 있는 값인가, 무슨 값인가)"""
    if b.table:
        cap = caption_of(doc, b.table)
        cells = doc.table(b.table)
        names = [c.text for c in cells if c.row == b.row and (c.col or 0) < (b.col or 0) and not _VALUE_ONLY.fullmatch(c.text)]
        cols, last = heads(doc, b.table)
        head = " ".join(cols.get(b.col or 0, []))
        if (b.row or 0) <= last:  # 머리글에 적힌 "실험집단 (n=43)"
            names, head = [], b.text
        title = re.sub(r"\s*\([Nn]\s*=[^)]*\)\s*$", "", cap.text) if cap else f"{b.table[1:]}번째 표"
        return title, ", ".join(x for x in dict.fromkeys([*names, head]) if x)
    left, right = max(0, n.start - 24), n.end + 12
    said = ("…" if left else "") + b.text[left:right].strip() + ("…" if right < len(b.text) else "")
    return b.section[-1] if b.section else "맨 앞", said


def _unit(n: Number) -> str:
    return "" if n.unit in (None, "통계") else str(n.unit)


def _spot(b: Block, n: Number) -> str:
    return "{}:{}-{}".format(b.id, *_span(b, n))


_Place = tuple[Block, Number]


def _same(doc: Document, group: list[_Place], b: Block, n: Number) -> bool:
    """값이 같고, 통계 이름이나 사전, 사후가 서로 다르다고 적혀 있지 않은가."""
    first = group[0][1]
    if first.value != n.value or first.op != n.op or not compatible(first.unit, n.unit):
        return False
    return all(not x or not y or x == y for m in group for of in (name_of, phase_of) for x, y in [(of(doc, *m), of(doc, b, n))])


def _beside(doc: Document, b: Block, n: Number) -> set[tuple[str, Decimal]]:
    """나란히 적힌 다른 값: 표에서는 같은 줄, 글에서는 같은 괄호 안과 그 바로 앞의 값. "p<.001"이 어느 검정의 것인지 알려 준다."""
    if b.table:
        near = [(c, m) for c in doc.table(b.table) if c.row == b.row for m in block_numbers(doc, c)]
    else:
        end = b.text.find(")", n.end)
        near = [(b, m) for m in block_numbers(doc, b) if m.start < n.start or m.start < end]
        opened = b.text.rfind("(", 0, n.start)
        if b.text.rfind(")", 0, n.start) < opened or re.search(r"[A-Za-zχ²]\s*\([\d,.\s]*\)[^()]*$", b.text[: n.start]):  # t(82)의 괄호는 건너뛴다
            while opened > 0 and re.match(r"[\d,.\s]*\)", b.text[opened + 1 :]):
                opened = b.text.rfind("(", 0, opened)
            before = [m for _, m in near if m.end <= opened]
            near = [(b, m) for _, m in near if m.start > opened or before and m is before[-1] and opened - m.end < 4]
        else:
            near = [(b, m) for _, m in near if n.start - 40 < m.start < n.start]
    return {(name, m.value) for c, m in near if m != n and m.value % 1 and (name := name_of(doc, c, m)) != "p"}


def _together(doc: Document, x: _Place, y: _Place) -> bool:
    return any(v == w and (not a or not b or a == b) for a, v in _beside(doc, *x) for b, w in _beside(doc, *y))


def _home(doc: Document, groups: list[list[_Place]], b: Block, n: Number) -> list[_Place] | None:
    """글의 값이 들어갈 줄. 하나로 정할 수 없으면 None이고, 따로 묻는다."""
    near = [g for g in groups if _same(doc, g, b, n)]
    name = name_of(doc, b, n)
    if n.op and name == "p":  # p<.001은 서로 다른 검정에서도 똑같이 적는다
        near = [g for g in near if any(_together(doc, m, (b, n)) for m in g)]
    near = [g for g in near if g[0][0].table] or near
    if len(near) > 1:
        near = [g for g in near if any(_together(doc, m, (b, n)) for m in g)] or near
    if len(near) > 1:
        near = [g for g in near if name and any(name_of(doc, *m) == name for m in g)]
    return near[0] if len(near) == 1 else None


def rows(doc: Document, sub: Submission) -> list[Row]:
    """분석을 다시 하면 바뀔 수 있는 값을 하나도 빼지 않고 적은 표."""
    named = {n.value: c.what for c in sub.changes if c.is_count for n in changed_numbers(c)}  # 전체 인원과 일부 집단의 인원이 함께 올 수 있다

    def is_whole(b: Block, n: Number) -> bool:
        return n.value in named and family(n.unit) in (None, *_PEOPLE) and not name_of(doc, b, n)

    def grouped(found: list[_Place]) -> list[list[_Place]]:
        groups: list[list[_Place]] = []
        # 이름이 적힌 글부터 넣는다. 이름 없는 값이 먼저 자리를 잡으면 후보가 둘인 것을 알 수 없다
        for b, n in sorted(found, key=lambda x: (not x[0].table, not x[0].table and not name_of(doc, *x))):
            if is_whole(b, n):
                home = next((g for g in groups if is_whole(*g[0]) and g[0][1].value == n.value), None)
            else:
                home = None if b.table else _home(doc, [g for g in groups if not is_whole(*g[0])], b, n)
            if home is None:
                groups.append([(b, n)])
            else:
                home.append((b, n))
        order = {b.id: i for i, b in enumerate(doc.blocks)}
        groups = [sorted(g, key=lambda x: (not x[0].table, order[x[0].id], x[1].start)) for g in groups]
        return sorted(groups, key=lambda g: (not g[0][0].table, order[g[0][0].id], g[0][1].start))

    def row(g: list[_Place], again: bool = False) -> Row:
        b, n = g[0]
        counted = not again and is_whole(b, n)
        s, e = _span(b, n)
        where = ("", named[n.value] or "분석한 인원") if counted else _label(doc, b, n)
        return Row(_spot(b, n), b.text[s:e].lstrip("= "), _unit(n) or (PERSON if counted else ""), *where, tuple(_spot(*x) for x in g), counted, again)

    out = [r for r in map(row, grouped(analysis(doc, sub.changes))) if r.old not in ("100.0", "100")]
    out = [replace(r, parts=_parts(doc, r, out)) for r in out]
    maybe = [row(g, again=True) for g in grouped(unsure(doc, sub.changes))]
    return sorted(out, key=lambda r: not r.is_count) + maybe + _again(doc, out, maybe)


def _value(text: str) -> Decimal:
    return Decimal(text.lstrip("<>≤≥= ").replace(",", "").replace("−", "-"))


def _parts(doc: Document, r: Row, known: list[Row]) -> tuple[str, str] | None:
    """"28명(23.7%)"의 23.7처럼 같은 줄이나 칸의 인원을 다른 인원으로 나눈 비율인가. 하나로 정해질 때만 코드가 계산한다."""
    b = doc.get(_at(r.id)[0])
    if r.unit != "%" or b is None or not b.table:
        return None
    people = [(x, [c for s in x.spots if (c := doc.get(_at(s)[0])) and c.table == b.table]) for x in known if x.unit in _PEOPLE]
    part = [x for x, cells in people if any(c.row == b.row or c.col == b.col for c in cells)]
    whole = [x for x, cells in people if (x.is_count or cells) and _value(x.old)]
    fits = [(x.id, w.id) for x in part for w in whole if x is not w and rounds_to(_value(x.old) / _value(w.old) * 100, _value(r.old))]
    return fits[0] if len(fits) == 1 else None


def _again(doc: Document, known: list[Row], maybe: list[Row]) -> list[Row]:
    """값은 같지만 함께 바뀌는지 코드가 정할 수 없는 자리."""
    taken = [_at(s) for r in (*known, *maybe) for s in r.spots]
    out = []
    for r in known:
        for s in find_spots(doc, [_change(r, "")])[0]:
            b = doc.get(s.block_id)
            assert b is not None
            if not b.editable or any(i == b.id and x < s.end and s.start < z for i, x, z in taken):
                continue
            n = next((n for n in block_numbers(doc, b) if n.start < s.end and s.start < n.end), None)
            if n and not fixed(b, n) and not (n.value == 100 and family(n.unit) == "%"):  # "3.5점 이상"의 기준값과 합계의 100%는 분석을 다시 해도 그대로다
                out.append(Row(_spot(b, n), b.text[n.start : n.end], _unit(n), *_label(doc, b, n), (_spot(b, n),), again=True))
                taken.append((b.id, *_span(b, n)))
    return out


def _at(spot: str) -> tuple[str, int, int]:
    block_id, span = spot.rsplit(":", 1)
    s, e = span.split("-")
    return block_id, int(s), int(e)


def _change(r: Row, new: str) -> Change:
    return Change(r.label, f"{r.old.lstrip('<>≤≥ ')}{r.unit}", f"{new}{r.unit}" if new else "", [], r.is_count)


def _typed(doc: Document, r: Row, text: str) -> tuple[str, str]:
    """(부등호, 숫자)로 읽는다. 읽을 수 없으면 ValueError."""
    text = text.strip()
    m = _TYPED.fullmatch(text.removesuffix(r.unit).strip() if r.unit else text)
    if not m or not m[2].strip("-−"):
        raise ValueError(f"「{text}」는 숫자로 읽을 수 없습니다. {r.old}처럼 숫자만 넣어 주세요.")
    if r.unit in ("부", *_PEOPLE) and "." in m[2]:
        raise ValueError("건수는 정수로 넣어 주세요." if r.unit in CASES else "인원은 정수로 넣어 주세요.")
    plain = [s for s in r.spots if (b := doc.get(_at(s)[0])) and not b.table and not _SIGN.match(b.text[_at(s)[1] :][:1])]
    if m[1] and m[1] != "=" and plain:
        raise ValueError("이 값은 문장 속에 있어 부등호를 쓸 수 없습니다. 숫자만 넣어 주세요.")
    return m[1].replace("=", ""), m[2]


def fill(doc: Document, opinion: Opinion, sub: Submission, values: dict[str, str | None], ref: str) -> tuple[Submission, Answer, dict[str, Calculation]]:
    """채운 값으로 수정안을 만든다. None은 "바뀌지 않음"이다. 빈 줄이 하나라도 있으면 만들지 않는다."""
    problems: dict[str, str] = {}
    changes, edits, given, watch, calcs = [], [], [], [], {}
    table = rows(doc, sub)
    now: dict[str, str] = {}  # 줄마다 정해진 값. 비율을 계산할 때 쓴다
    for r in sorted(table, key=lambda r: r.parts is not None):
        sign, source = "", Source("answer", ref, "")
        if r.parts:
            if not all(p in now for p in r.parts):
                continue  # 위에서 이미 빠진 칸이라고 알렸다
            made = _ratio(r, now, ref, f"calc{len(calcs) + 1}")
            if made is None:
                problems[r.parts[1]] = "전체 인원은 0일 수 없습니다."
                continue
            number, calcs[made.id] = _rounded(made.result, r.old), made
            source = Source("calc", made.id, "")
        else:
            text = values.get(r.id, "")
            if text is None:
                now[r.id] = r.old
                continue
            if not text.strip():
                problems[r.id] = "새 값을 넣거나 「그대로」를 골라 주세요."
                continue
            try:
                sign, number = _typed(doc, r, text)
            except ValueError as e:
                problems[r.id] = str(e)
                continue
            now[r.id] = number
        before = len(edits)
        for spot in r.spots:
            block_id, s, e = _at(spot)
            b = doc.get(block_id)
            assert b is not None
            old = b.text[s:e]
            shown = re.match(r"([=<>≤≥]?)(\s*)", old)
            assert shown
            mark = sign or ("=" if shown[1] and b.text[:s].strip() else "")  # 표의 칸에 "<.001"만 있었으면 ".032"만 적는다
            original = next((n for n in block_numbers(doc, b) if s <= n.start < n.end == e), None)
            shown_number = keep_written_number(original, number, b.text[e:], opinion.text) if original else number
            new = mark + (shown[2] if mark else "") + shown_number  # "β = -.43"의 띄어쓰기를 지킨다
            if new != old:
                edits.append(fit(b.text, Edit(block_id, s, e, old, new, [replace(source, value=number)])))
                given.append((spot, sign + number))
        if len(edits) > before:
            changes.append(_change(r, number))
            watch += _worth_a_look(doc, opinion, r, sign, number)
    problems = problems or _uneven(doc, table, now)
    if problems:
        raise RecountError(problems)
    if not edits:
        raise RecountError({"": "바뀐 값이 하나도 없습니다. 다시 계산한 값을 넣어 주세요."})
    def within(s: Spot, places: list[tuple[str, int, int]]) -> bool:
        return any(i == s.block_id and x < s.end and s.start < z for i, x, z in places)

    touched, asked = [(e.block_id, e.start, e.end) for e in edits], [_at(s) for r in table for s in r.spots]
    spots = [SpotAnswer(s.id, SPOT_KEEP, "학생이 바뀌지 않는다고 확인했습니다." if within(s, asked) else "분석을 다시 해도 바뀌지 않는 값입니다.") for s in find_spots(doc, changes)[0] if not within(s, touched)]
    todos = [*_apart(doc, table, now), *_stars(doc, edits), *(t for t in sub.todos if not t.auto)]
    reason = f"다시 계산해 주신 값을 {len(edits)}곳에 넣었습니다. 값은 코드가 그대로 옮겼습니다."
    changed = {spot for spot, _ in given}
    kept = tuple(s for r in table for s in r.spots if s not in changed)
    answer = Answer(WRITER, "분석을 다시 해서 아래 값이 바뀌었습니다.", opinion.id, tuple(given), kept)
    return Submission(FIX, reason, changes, edits, spots, todos=[*watch, *todos]), answer, calcs


def restore_fill(doc: Document, opinion: Opinion, paused: Submission, answer: Answer, ref: str) -> tuple[Submission, dict[str, Calculation]]:
    """저장된 학생 선택만 복원한다. 계산식·파생 값은 원고로부터 다시 만든다."""
    if not paused.reanalysis or answer.by != WRITER or len(dict(answer.values)) != len(answer.values):
        raise ValueError
    entered, kept = dict(answer.values), set(answer.kept)
    values = {}
    for r in rows(doc, paused):
        if r.parts:
            continue  # 저장된 비율은 입력으로 사용하지 않는다
        saved = {entered[s] for s in r.spots if s in entered}
        if len(saved) > 1 or not all(s in entered or s in kept for s in r.spots):
            raise ValueError
        values[r.id] = next(iter(saved)) if saved else None
    sub, restored, calcs = fill(doc, opinion, paused, values, ref)
    if dict(restored.values) != entered or set(restored.kept) != kept or restored.about != answer.about:
        raise ValueError
    return sub, calcs


def _uneven(doc: Document, table: list[Row], now: dict[str, str]) -> dict[str, str]:
    """고치기 전에는 더해서 전체와 맞았는데(남 + 여 = 전체) 새 값으로는 맞지 않는 줄."""
    whole = max((r for r in table if r.is_count), key=lambda r: _value(r.old), default=None)
    at = {_at(s)[0]: r for r in table if r.unit in _PEOPLE and not r.again for s in r.spots}
    out: dict[str, str] = {}
    for t in dict.fromkeys(b.table for b in doc.blocks if b.table) if whole else ():
        cells = doc.table(t)
        totals = {c.row for c in cells if c.col == 1 and _TOTAL.match(c.text)}
        labels = {c.row: c.text.strip() for c in cells if c.col == 1 and c.text.strip()}
        top = heads(doc, t)[1]
        for line in [[c for c in cells if c.row <= top], *([c for c in cells if c.col == col and c.row > top] for col in dict.fromkeys(c.col for c in cells))]:  # 머리글의 (n=43), (n=41)과 열마다
            column = [(max((x for x in labels if x <= c.row), default=0), at[c.id]) for c in line if c.id in at and c.row not in totals and at[c.id] is not whole]
            for part in [column, *([x for x in column if x[0] == k] for k in dict.fromkeys(k for k, _ in column))]:  # 열 전체, 그리고 성별이나 학년처럼 묶인 줄끼리
                for run in runs([(r, _value(r.old)) for _, r in part], {_value(whole.old)}):
                    total = sum((_value(now[r.id]) for r in run), Decimal(0))
                    if total != _value(now[whole.id]):
                        if totals and len(run) == len(column):
                            return {}  # 합계 칸과 어긋나면 검사(verify)가 표 이름을 대며 거절한다
                        why = f"{' + '.join(now[r.id] for r in run)} = {total}{whole.unit}입니다. 전체 {now[whole.id]}{whole.unit}과 맞지 않습니다."
                        out |= {r.id: why for r in run}
    return out


def _apart(doc: Document, table: list[Row], now: dict[str, str]) -> list[Todo]:
    """표의 줄과 같은 값이라 따로 물은 자리인데, 채운 값이 서로 달라진 것."""
    def place(r: Row) -> _Place:
        block_id, _, end = _at(r.id)
        b = doc.get(block_id)
        assert b is not None
        return b, next(n for n in block_numbers(doc, b) if n.end == end)

    out = []
    for r in table:
        if not r.again:
            continue
        b, n = place(r)
        twins = [x for x in table if not x.again and x.id in now and doc.get(_at(x.id)[0]).table and _same(doc, [place(x)], b, n)]  # type: ignore[union-attr]
        if twins and all(_value(now[x.id]) != _value(now[r.id]) for x in twins):
            x = twins[0]
            out.append(Todo(f"「{r.label}」의 값은 {now[r.id]}{r.unit}인데, 같은 값이던 {x.group}의 「{x.label}」 값은 {now[x.id]}{x.unit}입니다. 달라도 되는지 확인해 주세요.", [b.id], auto=True))
    return out


def elsewhere(doc: Document, done: Submission, edits: list[Edit]) -> list[Todo]:
    """분석한 인원이라고 적었지만 처음부터 표와 달라서 값 표가 묻지 않은 자리. 어느 의견도 고치지 않으면 학생에게 알린다."""
    new = [(n.value, c) for c in done.changes if c.is_count for n in numbers(c.new)]
    if not new:
        return []
    value, change = max(new, key=lambda x: x[0])
    known = {n.value for b in doc.blocks if b.table for n in block_numbers(doc, b)} | {n.value for c in done.changes if c.is_count for n in changed_numbers(c)} | {value}
    out = []
    for b, n in analysed_places(doc):
        if b.table or n.value in known or _whose(doc, b, n.start) != "ours" or any(e.block_id == b.id and e.start < n.end and n.start < e.end for e in edits):
            continue
        known.add(n.value)  # 같은 값은 한 번만 알린다
        said = b.text[max(0, n.start - 20) : n.end + 14].strip()
        out.append(Todo(f"「…{said}…」에 적힌 인원({n.text}{_unit(n)})이 새로 넣은 분석 인원({change.new})과 맞는지 확인해 주세요.", [b.id], auto=True))
    return out


def _stars(doc: Document, edits: list[Edit]) -> list[Todo]:
    at = [e.block_id for e in edits if (b := doc.get(e.block_id)) and b.text[e.end :].lstrip().startswith("*")]
    return [Todo("별표가 붙은 값이 바뀌었습니다. 별표의 수가 새 유의확률과 맞는지 확인해 주세요.", at, auto=True)] if at else []


def _ratio(r: Row, now: dict[str, str], ref: str, cid: str) -> Calculation | None:
    assert r.parts
    part, whole = (now[p].replace(",", "") for p in r.parts)
    if not _value(whole):
        return None
    return Calculation(cid, f"{part}/{whole}*100", _value(part) / _value(whole) * 100, [Source("answer", ref, part), Source("answer", ref, whole)])


def _rounded(value: Decimal, like: str) -> str:
    """옛값과 같은 자릿수로 반올림한다."""
    places = len(like.partition(".")[2])
    return str(value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


_ALPHA = Decimal("0.05")
_OUT = re.compile(r"(\d+)\s?명[^.\n]{0,12}?(?:빼|뺀|제외)")


def _significant(sign: str, value: Decimal) -> bool:
    return value <= _ALPHA if sign in ("<", "≤") else value < _ALPHA and sign not in (">", "≥")


def _worth_a_look(doc: Document, opinion: Opinion, r: Row, sign: str, number: str) -> list[Todo]:
    """새 값 때문에 글이 틀렸을 수 있는 곳. 새 해석은 지어 쓸 수 없으므로 학생에게 알린다."""
    block_id, start, _ = _at(r.spots[0])
    b = doc.get(block_id)
    assert b is not None
    old, new = _value(r.old), _value(number)
    if any(name_of(doc, b, n) == "p" for n in block_numbers(doc, b) if start <= n.start < _at(r.spots[0])[2]):
        was = _significant(r.old[:1] if r.old[:1] in "<>≤≥" else "", old)
        if was != _significant(sign, new):
            at = [x.id for x in doc.blocks if x.editable and re.search(r"유의(?!\s?(?:수준|확률))|채택|기각", x.text)]
            return [Todo(f"유의확률이 {r.old}에서 {sign}{number}(으)로 바뀌어 유의수준 .05를 넘나듭니다. 유의한지, 가설을 채택하는지 적은 문장을 새 결과에 맞게 고쳐 주세요.", at, auto=True)]
    if r.is_count and (m := _OUT.search(opinion.text)) and old - new != Decimal(m[1]):
        return [Todo(f"분석한 인원이 {r.old}명에서 {number}명으로 바뀌었습니다. 의견에는 {m[1]}명을 빼라고 되어 있으니 맞는지 확인하고, 다르면 까닭을 적어 주세요.", [block_id], auto=True)]
    return []
