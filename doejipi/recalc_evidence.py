"""변경 목록이 없을 때도 자리와 새 값의 근거가 맞는지 확인하는 검사 재료."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from .context import Calculation, Context, _sentence, _span, _touches, after, apply_text
from .coverage import explicit_area, protected_quotes
from .derived import _copied, _single, relations
from .find import Number, block_numbers, cells, compatible, find_text, is_entry, numbers, quoted, values_in
from .schema import SPOT_RECALC, STUDENT, Block, Edit, Source, Submission
from .sources import _stale, source_problem

# 글에 직접 이어 쓴 값만 가져온다. 할 일이나 모델의 설명은 출처가 아니다.
_ROW_END = r"\s*(?:회차|회|측정값|수치|값)?\s*(?:은|는|이|가|[:=])\s*"
_COUNT_LABEL = re.compile(r"(?:항목|문항|회차|기록지)\s*수")


def _recipients(ctx: Context, sub: Submission, edits: Sequence[Edit]) -> dict[str, tuple[Block, Number]]:
    spans = [_span(a.spot_id) for a in sub.spots if a.answer == SPOT_RECALC]
    if not spans and sub.decision == STUDENT:
        spans = [(i, 0, len(b.text)) for t in sub.todos for i in t.block_ids if (b := ctx.visible.get(i))]
    out = {}
    ambiguous = set()
    area = explicit_area(ctx, sub)
    protected = protected_quotes(ctx.opinion.text)
    for i, s, e in spans:
        b, now = ctx.visible.get(i), ctx.seen.get(i)
        if not b or not now or not b.editable or b.text != now.text or is_entry(b) or (area is not None and i not in area):
            continue
        found = [n for n in block_numbers(ctx.visible, b) if n.role == "value" and not n.op and 0 <= s <= n.start < n.end <= e <= len(b.text)]
        if len(found) != 1:
            continue
        n = found[0]
        if any(lo <= n.start < n.end <= hi for text in protected for lo, hi in find_text(b.text, text)):
            continue
        if quoted(b.text, n.start, n.end) or ctx.holder(b.id, n.start, n.end) or any(x.block_id == b.id and _touches(x, n.start, n.end) for x in edits):
            continue
        if b.id in out and out[b.id][1] != n:
            ambiguous.add(b.id)
        out[b.id] = b, n
    return {i: pair for i, pair in out.items() if i not in ambiguous}


def _row_name(ctx: Context, b: Block) -> str:
    if not b.table or b.col == 1 or not b.row or b.row <= 1:
        return ""
    row = cells(ctx.doc, b.table).get((b.row, 1))
    return row.text.strip() if row else ""


def _feedback(ctx: Context, b: Block, old: Number) -> Number | None:
    text = ctx.opinion.text
    # 예: '셋째 회차는 21 g', 또는 '18 g → 21 g'. 같은 단위의 숫자라는 것만으로는 부족하다.
    prefix = []
    label = _row_name(ctx, b)
    if label:
        prefix.extend(m.end() for m in re.finditer(rf"(?<!\w){re.escape(label)}{_ROW_END}", text))
    # 옛 숫자만 같은 다른 지표는 바꾸지 않는다. 명시된 메모 위치나 행 이름이 있는 경우만 화살표를 따른다.
    identified = ctx.opinion.block_id == b.id or (label and re.search(rf"(?<!\w){re.escape(label)}(?=\s|[은는이가을를]|$)", text))
    for n in numbers(text) if identified else ():
        if n.role == "value" and n.value == old.value and compatible(n.unit, old.unit):
            unit = re.match(r"\s*" + re.escape(n.unit), text[n.end:]) if n.unit else None
            end = n.end + (unit.end() if unit else 0)
            m = re.match(r"\s*(?:→|⇒|대신\s*|이\s*아니라\s*|가\s*아니라\s*)\s*", text[end:])
            if m:
                prefix.append(end + m.end())
    given = [n for n in ctx.given_numbers if n.end <= len(text) and n.start in prefix and n.role == "value" and not n.op and n.value != old.value and compatible(n.unit, old.unit)]
    return given[0] if given and len({(n.value, n.unit) for n in given}) == 1 else None


def _probe(ctx: Context, b: Block, old: Number, new: Number, sources: list[Source]) -> Edit | None:
    fresh = replace(old, value=new.value, text=new.text, spoken=new.spoken)
    e = Edit(b.id, old.start, old.end, b.text[old.start:old.end], new.text, sources)
    if ctx.holder(b.id, old.start, old.end) or source_problem(ctx, fresh, sources, b, text=apply_text(b.text, [e])):
        return None
    return e


def _count_for(ctx: Context, b: Block, calc: Calculation) -> bool:
    """단독 count는 의견이 지목한 표의 항목 수이고, 그 열의 모든 항목을 셌을 때만 쓴다."""
    label = _row_name(ctx, b)
    if not _COUNT_LABEL.fullmatch(label) or label not in ctx.opinion.text or not re.search(r"세|몇|개수|맞추|바로잡", ctx.opinion.text):
        return False
    grid = cells(ctx.seen, b.table)
    expected = {x.id: x.text for (r, c), x in grid.items() if c == 1 and r and 1 < r < (b.row or 0) and x.text.strip()}
    given = {s.ref: s.value for s in calc.inputs if s.kind == "block"}
    return bool(expected) and expected == given and calc.result == len(expected)


def _rounded_like(value: Decimal, like: Decimal) -> Decimal | None:
    # 긴 소수는 기본 Decimal 정밀도보다 많은 자리가 필요하다. 지나치게 긴 입력은 단정하지 않는다.
    places = max(0, -int(like.as_tuple().exponent))
    width = max(value.adjusted() + 1, 1) + places + 1
    if width > 256:
        return None
    try:
        with localcontext() as dc:
            dc.prec = max(dc.prec, width)
            return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def recalc_probes(ctx: Context, sub: Submission, edits: Sequence[Edit]) -> Iterator[Edit]:
    """새 수정안을 만들지는 않는다. 이미 답할 수 있는 자리를 확인해 재제출을 요청하는 데만 쓴다."""
    targets = _recipients(ctx, sub, edits)
    if not targets:
        return
    rows = []
    base = ctx.seen
    for r in relations(base) if ctx.calcs else ():
        if old := r.values(base):
            related = [
                (b, n) for b, n in targets.values() if b.id == r.target or (
                    not b.table and n.value == old[0].value and _copied(r, _sentence(b.text, n.start), n)
                )
            ]
            if related:
                rows.append((r, old[0], related))
    relevant = dict(targets)
    for r, _, _ in rows:
        for i in r.inputs:
            b = base.get(i)
            if b and (n := _single(base, b)):
                relevant.setdefault(i, (b, n))
    provided = {i: v for i, (b, n) in relevant.items() if (v := _feedback(ctx, b, n))}
    # 같은 피드백 숫자를 여러 자리 중 어디에 쓸지 모호하면 단정하지 않는다.
    occurrences = Counter(n.start for n in provided.values())
    direct = {}
    for i, new in provided.items():
        b, n = relevant[i]
        if occurrences[new.start] != 1:
            continue
        if e := _probe(ctx, b, n, new, [Source("feedback", ctx.opinion.id, new.text)]):
            direct[i] = e
            if i in targets:
                yield e
    projected = after(base, list(direct.values())) if direct else base
    current = [c for c in ctx.calcs.values() if not _stale(ctx, c)]
    matched = Counter(b.id for _, _, related in rows for b, _ in related)
    for r, old, related in rows:
        pair = r.values(projected)
        if pair is None or (expected := _rounded_like(pair[1], old.value)) is None or expected == old.value:
            continue
        for c in current:
            if not c.id.startswith("calc") or _rounded_like(c.result, expected) != expected:
                continue
            # 계산에 해당 행의 값들이 있어야 한다. 회차 수 count는 보조 입력일 뿐이다.
            if not all(any(
                s.kind == "feedback" and i in direct and provided[i].value in values_in(s.value)
                or s.kind == "block" and s.ref == i and (n := _single(projected, projected.get(i))) and n.value in values_in(s.value)
                for s in c.inputs
            ) for i in r.inputs):
                continue
            for b, n in related:
                if matched[b.id] == 1 and (e := _probe(ctx, b, n, replace(n, value=c.result, text=f"{c.result:f}", spoken=False), [Source("calc", c.id, str(c.result))])):
                    yield e
    for b, n in targets.values():
        for c in current:
            if c.id.startswith("count") and c.result != n.value and _count_for(ctx, b, c):
                if e := _probe(ctx, b, n, replace(n, value=c.result, text=f"{c.result:f}", spoken=False), [Source("calc", c.id, str(c.result))]):
                    yield e
