"""에이전트의 제출을 코드로 확인한다. 모델을 쓰지 않는다.

문장(Issue.message)은 모델에게 돌려주는 안내이자 화면에 보이는 설명이다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from functools import lru_cache


from .context import (
    Calculation,
    Context,
    _context,
    _denied,
    _overlap,
    _sentence,
    _span,
    _spot_text,
    _stem,
    _touches,
    after,
    apply_text,
    locate,
)
from .coverage import explicit_area, missing, protected_quotes, section_names, unread_notice
from .derived import already_issues, broken as derived_issues, copies_left, different_ratio, opposite_edits
from .find import (
    PERSON,
    Number,
    block_numbers,
    caption_of,
    changed_numbers,
    compatible,
    family,
    find_spots,
    find_text,
    has_statistics,
    is_entry,
    numbers,
    quoted,
    ratio_fits,
    rough_counts,
    rounds_to,
    table_totals,
    values_in,
)
from .josa import fit, quote
from .numerals import numeral_issues
from .pointers import (
    _citations,
    _cited,
    _cited_names,
    _co_authors,
    _known_citation,
    _new_pointers,
    _pointers,
    _targets,
    _unknown_authority,
    reference_issues,
)
from .reanalysis import _counts, _unsettled, reanalysis_issue, says_again
from .recalc_evidence import recalc_probes
from .schema import (
    ALREADY,
    ASK,
    FIX,
    SPOT_FIX,
    SPOT_KEEP,
    SPOT_RECALC,
    STUDENT,
    Block,
    Change,
    Document,
    Edit,
    Issue,
    Result,
    Spot,
    SpotAnswer,
    Source,
    Submission,
    Todo,
)
from .scope import structural_request, structure_issues, term_issues
from .sources import (
    CONSTANTS,
    CalcProblem,
    _backs,
    _calc_backs,
    _new_numbers,
    _stale,
    evaluate,
    measure,
    cell_counts,
    ratio_backed,
    same_kind,
    source_problem,
)

# 다른 모듈은 이 이름들을 여기서 가져간다
__all__ = ["Bundle", "CONSTANTS", "CalcProblem", "Calculation", "Checked", "Context", "after", "apply_text", "bundles", "check", "combine", "evaluate", "locate", "measure", "recalc_todos", "reference_issues", "source_problem", "table_issues"]


@dataclass
class Checked:
    submission: Submission  # 위치를 채우고 바뀌는 글자만 남긴 제출
    issues: list[Issue]
    notes: list[str] = field(default_factory=list)  # 막지는 않지만 학생에게 알릴 것
    scope_kept: list[SpotAnswer] = field(default_factory=list)  # 나열 밖으로 고치려던 자리. 최종 답에는 고치지 않은 자리만 남긴다
    unread: Todo | None = None  # 다른 모든 검사를 통과했을 때만 학생에게 남길 안내


def _novel_words(doc: Document, given: str, text: str) -> list[str]:
    known = {_stem(w) for t in [given, *(b.text for b in doc.blocks)] for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}", t)}
    return list(dict.fromkeys(w for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}", text) if _stem(w) not in known))


def _sentences(text: str) -> int:
    return len(re.findall(r"[가-힣]\.(?=\s|$|[가-힣])", text))


def _new_text_issue(ctx: Context, by: dict[str, list[Edit]]) -> Issue | None:
    """새 글을 지어 썼는가. 문단마다 조금씩 나눠 써도 의견 하나의 수정을 모두 합해 센다."""
    novel = _novel_words(ctx.seen, ctx.stated, " ".join(e.new for group in by.values() for e in group))
    added = any(_sentences(apply_text(b.text, group)) > _sentences(b.text) for i, group in by.items() if (b := ctx.doc.get(i)))
    if len(novel) < (3 if added else 6):
        return None
    return Issue("new_text", f"원고와 피드백에 없던 말이 많습니다({', '.join(novel[:6])}). 새 글을 쓰는 일이면 decision을 student로 내세요.", next(iter(by)))


# --- 표 ---


def _table_facts(doc: Document, table_id: str) -> set[tuple]:
    """표 안에서 성립하는 합계와 비율 관계."""
    cells = [c for c in doc.table(table_id) if (c.row or 0) > 1]
    value: dict[tuple[int, int, str | None], Number] = {}
    for c in cells:
        for n in block_numbers(doc, c):
            if n.role == "value":
                value.setdefault((c.row or 0, c.col or 0, family(n.unit)), n)
    totals = {c.row for c in cells if c.col == 1 and re.match(r"^\s*(합\s*계|총\s*계|계|전\s*체|Total)", c.text, re.I)}
    rows = sorted({r for r, _, _ in value})
    facts: set[tuple] = set()
    for total in totals:
        for col, unit in {(c, u) for r, c, u in value if r == total}:
            parts = [value[r, col, unit].value for r in rows if r not in totals and r < (total or 0) and (r, col, unit) in value]
            if len(parts) > 1 and abs(sum(parts) - value[total, col, unit].value) <= (Decimal("0.2") if unit == "%" else 0):
                facts.add(("sum", total, col, unit))
    bases = table_totals(doc, table_id)
    for (r, col, unit), pct in value.items():
        if unit != "%":
            continue
        for (r2, col2, unit2), cnt in value.items():
            if r2 == r and unit2 == PERSON and any(n and rounds_to(cnt.value / n * 100, pct.value) for n in bases):
                facts.add(("ratio", r, col, col2))
    return facts


def table_issues(doc: Document, edits: list[Edit]) -> list[Issue]:
    new, out = after(doc, edits), []
    touched = {b.table for e in edits if (b := doc.get(e.block_id)) and b.table}
    for t in {b.table for b in doc.blocks if b.table}:
        cap = caption_of(doc, t)
        if t not in touched and not (cap and any(e.block_id == cap.id for e in edits)):
            continue
        name = cap.title if cap else f"표 {t[1:]}"
        for fact in sorted(_table_facts(doc, t) - _table_facts(new, t), key=str):
            if fact[0] == "sum":
                out.append(Issue("table_sum", f"「{name}」 {fact[2]}열의 합계가 고친 뒤 맞지 않습니다. 함께 바뀌는 칸을 모두 고치세요.", f"{t}r{fact[1]}c{fact[2]}p0"))
            else:
                out.append(Issue("table_ratio", f"「{name}」 {fact[1]}행의 비율이 인원과 맞지 않게 됩니다. calc로 다시 구해 함께 고치세요.", f"{t}r{fact[1]}c{fact[2]}p0"))
    return out


# --- 전체 확인 ---


def _known_recalc(ctx: Context, sub: Submission, edits: Sequence[Edit] = ()) -> Issue | None:
    """검증 가능한 단일 수치 정정은 미루지 않는다. 원자료가 필요한 재분석을 대신 결정하지 않는다."""
    if (sub.decision != STUDENT and not any(a.answer == SPOT_RECALC for a in sub.spots)) or structural_request(ctx.opinion.text):
        return None
    for probes in (_declared_recalc(ctx, sub, edits), recalc_probes(ctx, sub, edits)):
        for e in probes:
            if not reanalysis_issue(ctx, [e]) and (ctx.can_write is None or not ctx.can_write([e])):
                return Issue("known_recalc", "새 값을 이미 구했습니다. 고칠 수 있는 자리는 수정안으로 내고, 각주처럼 고칠 수 없는 자리만 할 일로 남기세요.", e.block_id)
    return None


def _declared_recalc(ctx: Context, sub: Submission, edits: Sequence[Edit]) -> list[Edit]:
    recalc = [_span(a.spot_id) for a in sub.spots if a.answer == SPOT_RECALC]
    kept = [_span(a.spot_id) for a in sub.spots if a.answer == SPOT_KEEP]
    area = explicit_area(ctx, sub)
    candidates = []
    for c in sub.changes:
        olds, news = numbers(c.old), numbers(c.new)
        if len(olds) != 1 or len(news) != 1:
            return []  # 빈 새 값이나 여러 뜻을 가진 선언으로 정정을 강제하지 않는다
        old, new = olds[0], news[0]
        if old.role != "value" or new.role != "value" or old.value == new.value or not compatible(old.unit, new.unit):
            return []
        sources = [Source("calc", cid, new.text) for cid, calc in ctx.calcs.items() if _calc_backs(ctx, calc, new) and not _stale(ctx, calc)]
        if source_problem(ctx, new, sources, text=c.new):
            return []  # 제출에서 바꾼다고 한 값을 모두 확인할 수 있을 때만 되묻는다
        spots, _ = find_spots(ctx.visible, [c])
        for spot in spots:
            b = ctx.doc.get(spot.block_id)
            if b is None or not b.editable or spot.why == "ratio" or is_entry(b):
                continue
            if (area is not None and b.id not in area) or quoted(b.text, spot.start, spot.end):
                continue
            # 면담 인원과 전체 관람객처럼 숫자는 같아도 다른 집단일 수 있다.
            if family(old.unit) == PERSON and not b.table and not find_text(b.text, c.what):
                continue
            if recalc and not any(i == b.id and s < spot.end and spot.start < z for i, s, z in recalc):
                continue
            for n in block_numbers(ctx.visible, ctx.visible.get(b.id) or b):
                if n.role != "value" or n.value != old.value or not compatible(n.unit, new.unit) or not (spot.start <= n.start < n.end <= spot.end):
                    continue
                if any(i == b.id and s < n.end and n.start < z for i, s, z in kept) or any(e.block_id == b.id and _touches(e, n.start, n.end) for e in edits):
                    continue
                probe = Edit(b.id, n.start, n.end, b.text[n.start:n.end], new.text, sources)
                if ctx.holder(b.id, n.start, n.end) or source_problem(ctx, replace(n, value=new.value, text=new.text, spoken=new.spoken), sources, b, text=apply_text(b.text, [probe])):
                    continue
                candidates.append(probe)
    return candidates


def check(ctx: Context, sub: Submission, *, allow_unread: bool = False, check_derived: bool = True, check_read: bool = True) -> Checked:
    doc, notes = ctx.doc, []
    todos, issues = _anchored(doc, sub.todos)
    sub = replace(sub, todos=todos)
    issues += _told_issues(ctx, sub) + _choice_issues(ctx, sub)

    if sub.decision != FIX:
        if sub.edits:
            issues.append(Issue("edits_not_allowed", f"decision이 {sub.decision}이면 원고를 고칠 수 없습니다. edits를 비우거나 decision을 fix로 바꾸세요."))
        if sub.decision == ALREADY:
            if sub.todos or any(a.answer == SPOT_RECALC for a in sub.spots):
                issues.append(Issue("already_unfinished", "이 의견의 확인·계산·수정이 남았다면 already로 끝낼 수 없습니다. 끝난 일만 근거로 옮기거나, 남은 일에 맞는 판단으로 내세요."))
            if not sub.quotes:
                issues.append(Issue("no_quote", "이미 반영됐다는 근거가 되는 원고의 문장을 quotes에 적으세요."))
            for q in sub.quotes:
                b = doc.get(q.block_id)
                now = ctx.seen.get(b.id).text if b else ""  # type: ignore[union-attr]  # 다른 의견이 고친 자리면 고친 뒤의 글
                if not find_text(now, q.text):
                    old = b is not None and find_text(ctx.visible.get(b.id).text, q.text)  # type: ignore[union-attr]
                    issues.append(Issue("bad_quote", f"{q.block_id}의 「{q.text[:60]}」은(는) 다른 의견이 고치기 전의 글입니다. 고친 뒤의 글을 옮기세요: 「{now[:200]}」" if old else f"{q.block_id}에 「{q.text[:60]}」라는 글이 없습니다. 원문을 그대로 옮기세요.", q.block_id))
                elif too_short(q.text):
                    issues.append(Issue("bad_quote", f"「{q.text}」만으로는 의견이 반영됐는지 알 수 없습니다. 요구한 내용이 드러나는 만큼 길게 옮기세요.", q.block_id))
            issues += already_issues(ctx, sub)
        elif sub.decision == ASK and len(sub.question.strip()) < 10:
            issues.append(Issue("no_question", "교수님께 보낼 질문을 question에 완성된 문장으로 적으세요. 무엇과 무엇 가운데 고르면 되는지 드러나야 합니다."))
        elif sub.decision == STUDENT and not sub.todos:
            issues.append(Issue("no_todo", "학생이 무엇을 해야 하는지 todos에 적으세요."))
        if sub.decision == STUDENT and sub.reanalysis is None and has_statistics(doc) and not any(c.is_count for c in sub.changes):
            issues.append(Issue("no_reanalysis", "평균, 비율, 검정값을 다시 구해야 하는 일이면 reanalysis를 true로, 아니면 false로 적으세요. true면 문서에서 함께 바뀌는 값을 코드가 찾아 줍니다."))
        told_again = any(says_again(t) for t in (sub.reason, *(t.text for t in sub.todos)))
        if sub.decision == STUDENT and sub.reanalysis is False and told_again and has_statistics(doc) and not any(c.is_count for c in sub.changes):
            issues.append(Issue("reanalysis_conflict", "다시 분석하거나 계산하라고 적었는데 reanalysis는 false입니다. 평균, 비율, 검정값을 다시 구해야 하면 true로 바꾸고, 아니면 글을 고치세요."))
        if sub.decision == STUDENT and (known := _known_recalc(ctx, sub)):
            issues.append(known)
        if sub.decision == STUDENT and (sub.reanalysis or any(c.is_count for c in sub.changes)):
            sub = replace(sub, reanalysis=True, todos=[*sub.todos, *recalc_todos(doc, sub.changes)])
        if not issues and sub.decision == STUDENT and sub.reanalysis is False:
            sub = replace(sub, todos=_manual_todos(doc, sub.todos, _manual_values(ctx, sub)))
        return Checked(sub, issues, notes)

    # 고침
    told, issues = issues, []
    edits: list[Edit] = []
    for e in sub.edits:
        found, problem = locate(doc, e)
        if problem:
            issues.append(problem)
        edits += found
    edits = _fit_all(doc, edits)
    for i, a in enumerate(edits):
        if any(_overlap(a, b) for b in edits[i + 1 :]):
            issues.append(Issue("self_overlap", f"{a.block_id}의 같은 글자를 두 번 고쳤습니다. 하나로 합치세요.", a.block_id))
    order = _order(doc)
    fixed = replace(sub, edits=sorted(edits, key=lambda e: (order[e.block_id], e.start)))
    if not sub.edits:
        issues.append(Issue("no_edit", "decision이 fix인데 고친 곳이 없습니다."))
    if not sub.changes:
        issues.append(Issue("no_declaration", "무엇이 무엇으로 바뀌는지 changes에 적으세요. 이것으로 문서의 다른 자리를 찾습니다."))
    if issues:  # 위치를 못 잡으면 뒤의 검사가 뜻이 없다
        return Checked(fixed, issues, notes)

    if structural := structure_issues(doc, ctx.opinion.text, edits):
        return Checked(fixed, structural, notes)
    scope_issues, scope_kept = term_issues(doc, ctx.opinion.text, ctx.opinion.parent_text, edits)
    if scope_issues:
        return Checked(fixed, scope_issues, notes, scope_kept)
    blocked = reanalysis_issue(ctx, edits)
    if blocked:
        return Checked(fixed, [blocked], notes)
    refused = ctx.can_write(edits) if ctx.can_write else None
    if refused:
        issues.append(Issue("cannot_write", f"워드 파일에 이렇게 쓸 수 없습니다. {refused}\n고칠 수 없는 자리면 edits에서 빼고, spots에 이유를, todos에 할 일을 적으세요."))

    for e in edits:
        b = doc.get(e.block_id)
        assert b is not None
        if quoted(b.text, e.start, e.end):
            notes.append(f"따옴표로 옮긴 말을 고쳤습니다. 참여자나 다른 사람이 한 말이면 원래대로 두세요: 「{_context(b, e.start, e.end)}」")
    notes += _broken_sums(doc, edits)
    issues += _emptied(doc, edits)
    issues += told
    area = explicit_area(ctx, fixed)
    manual = _manual_values(ctx, fixed, area)
    issues += _spot_issues(ctx, replace(fixed, changes=[*sub.changes, *_pointed_at(ctx.opinion.text, sub.changes), *_undeclared(doc, sub.changes, edits)]), notes, area, manual)
    issues += _content_issues(ctx, edits)
    issues += reference_issues(doc, edits)
    table_problems = table_issues(doc, edits)
    issues += table_problems
    if check_derived:
        table_places = {p.where for p in table_problems}
        for p in _derived_submission(ctx, edits):
            if p.code == "possible_copy":
                notes.append(f"{p.where}: {p.message}")
            elif p.code == "derived_copy" or p.where not in table_places:
                issues.append(p)
    if known := _known_recalc(ctx, fixed, edits):
        issues.append(known)
    generated = bool(ctx.recounted and sorted(edits, key=_edit_key) == sorted(ctx.recounted, key=_edit_key))
    left = missing(ctx, fixed, area) if check_read and not generated else []
    ctx.pending_read = tuple(b.id for b in left)
    unread = None
    if left:
        unread = Todo(unread_notice(left), auto=True)
        if not allow_unread:
            names = section_names(left)
            issues.append(Issue("unread", f'같은 뜻을 다른 말로 쓴 곳을 살피려면 아래 범위가 남았습니다: {names}\nread {{"unread": true}}로 남은 곳만 이어 읽고, 읽은 뒤 다시 제출하세요.'))
    recalc = []
    for a in sub.spots:
        if a.answer == SPOT_RECALC:
            i, s, e = _span(a.spot_id)
            if not _manual_covers(manual, i, s, e):
                recalc.append(Todo(f"다시 계산할 값 「{_spot_text(doc, a.spot_id)}」: {a.reason}", [i]))
    return Checked(replace(fixed, todos=[*_manual_todos(doc, sub.todos, manual), *recalc]), issues, notes, unread=unread)


def _edit_key(e: Edit) -> tuple[str, int, int]:
    return e.block_id, e.start, e.end


def _value_label(text: str, n: Number) -> str:
    """숫자 원문과 바로 뒤에 실제로 적힌 단위만 가져온다."""
    tail = re.match(r"\s*" + re.escape(n.unit), text[n.end:]) if n.unit else None
    return text[n.start:n.end] + (tail[0] if tail else "")


@dataclass(frozen=True)
class _ManualValue:
    start: int
    end: int
    old: str
    new: str


def _manual_values(ctx: Context, sub: Submission, area: set[str] | None = None) -> dict[str, list[_ManualValue]]:
    """남아 있는 읽기 전용 수치 중 새 값의 출처도 확인한 것만 찾는다."""
    blocks = [b for b in ctx.visible.blocks if not b.editable]
    if not blocks or not sub.changes:
        return {}
    readonly = Document(ctx.doc.name, blocks)
    anchored = {i for t in sub.todos for i in t.block_ids}
    kept = {_span(a.spot_id) for a in sub.spots if a.answer == SPOT_KEEP}
    preserved = protected_quotes(ctx.opinion.text)
    values: dict[str, dict[tuple[int, int], set[_ManualValue]]] = {}
    calculated = [Source("calc", ref, "") for ref in ctx.calcs]
    copies: set[str] | None = None
    for change in sub.changes:
        olds, news = numbers(change.old), numbers(change.new)
        if len(olds) != 1 or len(news) != 1:
            continue
        old, new = olds[0], news[0]
        if old.role != "value" or new.role != "value" or old.op or new.op or old.value == new.value or not compatible(old.unit, new.unit):
            continue
        sources = [*calculated, *(src for e in sub.edits if old.value in values_in(e.old) and new.value in values_in(e.new) for src in e.sources if src.kind == "block")]
        spots, _ = find_spots(readonly, [change])
        for s in spots:
            b = readonly.get(s.block_id)
            assert b is not None
            if s.why == "ratio":
                continue
            if b.id not in anchored:
                if sub.decision == STUDENT or (area is not None and b.id not in area):
                    continue
                if any(i == b.id and lo < s.end and s.start < hi for i, lo, hi in kept):
                    if copies is None:
                        copies = {issue.where for issue in copies_left(ctx.doc, sub.edits)}
                    if b.id not in copies:
                        continue  # 명시적으로 둔 자리는 표에서 옮긴 값임이 확인될 때만 안내한다
            for n in block_numbers(readonly, b):
                if not (n.role == "value" and not n.op and n.value == old.value and s.start <= n.start < n.end <= s.end and compatible(n.unit, old.unit) and compatible(n.unit, new.unit)):
                    continue
                if quoted(b.text, n.start, n.end) or any(lo <= n.start < n.end <= hi for q in preserved for lo, hi in find_text(b.text, q)):
                    continue
                before, new_label = _value_label(b.text, n), _value_label(change.new, new)
                # 단위를 따로 쓰지 않은 선언이면 자리의 단위를 유지한다.
                if new.unit is None:
                    new_label += before[len(b.text[n.start:n.end]):]
                fresh = replace(new, start=n.start, end=n.start + len(new.text), unit=new.unit or n.unit, name=n.name)
                if source_problem(ctx, fresh, sources, b, text=b.text[:n.start] + new_label + b.text[n.start + len(before):]):
                    continue
                p = _ManualValue(n.start, n.end, before, new_label)
                values.setdefault(b.id, {}).setdefault((n.start, n.end), set()).add(p)
    # 같은 자리에 서로 다른 새 값이 걸리면 어느 쪽인지 단정하지 않는다.
    return {i: resolved for i, spots in values.items() if (resolved := [next(iter(p)) for p in spots.values() if len(p) == 1])}


def _manual_covers(manual: dict[str, list[_ManualValue]], i: str, s: int, e: int) -> bool:
    return any(p.start < e and s < p.end for p in manual.get(i, []))


def _todo_has(text: str, label: str) -> bool:
    n = next(iter(numbers(label)), None)
    return n is not None and any(x.role == n.role and x.value == n.value and family(x.unit) == family(n.unit) and x.op == n.op for x in numbers(text))


def _manual_todos(doc: Document, todos: list[Todo], manual: dict[str, list[_ManualValue]]) -> list[Todo]:
    if not manual:
        return todos
    from .pipeline import place

    out = list(todos)
    for block, values in manual.items():
        pairs = list(dict.fromkeys((p.old, p.new) for p in values))
        indices = [i for i, t in enumerate(out) if block in t.block_ids]
        label = place(doc, block)
        arrow = ", ".join(f"{old} → {new}" for old, new in pairs)
        if not indices:
            b = doc.get(block)
            if b and b.kind == "header" and len(values) == 1:
                # 각주와 달리 번호가 없으므로 머리글의 앞뒤 글도 함께 보여 준다.
                value = values[0]
                label = f"{label} 「{_context(b, value.start, value.end)}」"
            # 값이 들어간 할 일도 이어하기·내보내기에서 다른 글과 같은 출처 검사를 받는다.
            out.append(Todo(f"{label}: {arrow}. 직접 고쳐 주세요.", [block]))
            continue
        # 여러 할 일이 있어도 숫자가 가장 많이 적힌 한 줄에만 보완한다.
        i = max(indices, key=lambda k: sum(_todo_has(out[k].text, v) for pair in pairs for v in pair))
        todo = out[i]
        extra = []
        for old, new in pairs:
            old_here, new_here = _todo_has(todo.text, old), _todo_has(todo.text, new)
            if not old_here and not new_here:
                extra.append(f"{old} → {new}")
            elif not old_here:
                extra.append(f"기존 값: {old}")
            elif not new_here:
                extra.append(f"새 값: {new}")
        if extra:
            out[i] = replace(todo, text=f"{todo.text} ({label}: {', '.join(extra)})")
    return out


def recheck(ctx: Context, result: Result) -> Checked:
    """마지막 읽기 안내를 실제로 달았던 답만, 같은 안내를 지닌 채 다시 검사한다."""
    todos = {t.text for t in result.submission.todos if t.auto}
    shown = [i for i in result.issues if i.code == "unread_kept" and i.message in todos]
    checked = check(ctx, result.submission, allow_unread=bool(shown), check_derived=False)  # 승인한 묶음은 finalize가 한꺼번에 검사한다
    if shown and checked.unread:
        left = [b for i in ctx.pending_read if (b := ctx.visible.get(i))]
        if not any(
            tuple(i.related) == ctx.pending_read and i.message == checked.unread.text if i.related
            else i.message == unread_notice(left, compact=False)
            for i in shown
        ):
            checked.issues.append(Issue("unread", "읽지 못한 범위가 달라졌습니다. 이 의견을 다시 풀어 안내를 확인해 주세요."))
    return checked


def _derived_submission(ctx: Context, edits: list[Edit]) -> list[Issue]:
    """제출한 수정이 만드는 계산과 사본을 검사한다. 다른 의견에 후속 처리가 명시된 경우만 잇기에 맡긴다."""
    own = {e.block_id for e in edits}
    moved_copy = bool(ctx.moved and re.search(r"(?:옮긴|같은).*(?:자리|곳|평균|비율|증가율|증감률)", ctx.opinion.text))
    if not moved_copy and not any((b := ctx.doc.get(i)) and b.table for i in own):
        return []
    try:
        combined = combine({"앞": ctx.moved, "지금": edits}, ctx.doc)
    except ValueError:  # 서로 다른 자리 수정안의 충돌은 잇기에서 다룬다.
        combined = edits
    peers = (ctx.opinion.parent_text.replace(ctx.opinion.text, "", 1) + "\n" + ctx.heard).splitlines()
    actionable = [t for t in peers if re.search(r"다시|고치|맞추|확인|반영|계산|내고|내세요", t)]
    out = []
    for issue in [*derived_issues(ctx.doc, combined), *copies_left(ctx.doc, combined)]:
        if not own.intersection(issue.related) and not (moved_copy and issue.code in ("derived_copy", "possible_copy")):
            continue  # 다른 의견이 만든 어긋남을 이 제출의 잘못으로 보지 않는다
        if issue.code in ("derived_copy", "possible_copy"):
            b = ctx.doc.get(issue.where)
            if not b or not b.editable or any(e.block_id == b.id for _, e in ctx.held):
                continue
            if any(re.search(r"옮긴\s*자리|같은\s*(?:값|평균|합계|비율|증감률|증가율)|(?:초록|본문|결론|논의).*맞추", t) for t in actionable):
                continue
            out.append(replace(issue, message=f"{b.id}: {issue.message} 그 자리도 같은 근거로 고치고 다시 제출하세요.") if issue.code == "derived_copy" else issue)
        else:
            metric = next((word for word in ("평균", "합계", "증감률", "비율") if word in issue.message), "")
            if issue.where not in own and metric and any(metric in t or metric == "증감률" and "증가율" in t for t in actionable):
                continue
            out.append(issue)
    return [*out, *(p for p in opposite_edits(ctx.doc, combined) if p.where in own)]


# --- 고른 근거 ---

_LEFT_OPEN = re.compile(r"(?:둘|셋|두\s?\S{1,4}|세\s?\S{1,4}|여러\s?\S{1,4})\s?(?:중|가운데)[^.\n]{0,12}?(?:하나|한\s?(?:곳|쪽|문장|가지|군데))|어느\s?(?:하나|한|쪽)|중\s?하나|골라")


def _choice_issues(ctx: Context, sub: Submission) -> list[Issue]:
    """의견대로 하는 길이 둘 이상이면, 하나로 정해 주는 원문이 있어야 고칠 수 있다. 그 글이 정말 정해 주는지는 검토자가 본다."""
    if sub.decision == ASK:
        return [Issue("ask_with_basis", "하나로 정해 주는 글을 basis에 옮겼으면 여쭤볼 일이 아닙니다. 그 길로 푸세요. 정해 주지 못하는 글이면 basis를 비우세요.")] if sub.basis else []
    if sub.decision not in (FIX, ALREADY):
        return []
    how = "하나로 정해 주는 글을 의견이나 원고에서 찾아 basis에 원문 그대로 옮기세요. 그런 글이 없으면 ask로 내고, 교수님이 고르실 길을 question에 적으세요."
    if len(sub.ways) < 2:
        said = _LEFT_OPEN.search(ctx.opinion.text) if sub.ways and not ctx.answers else None
        return [Issue("left_open", f"의견의 「{said.group()}」은(는) 고를 것을 남긴 말입니다. 고를 수 있는 길을 ways에 모두 적고, {how}")] if said else []
    s = sub.basis
    if s is None:
        return [Issue("no_basis", f"의견대로 하는 길이 {len(sub.ways)}가지인데 하나로 정한 근거가 없습니다. {how}")]
    if s.kind == "block":
        b = ctx.seen.get(s.ref)
        if b is None or not find_text(b.text, s.value):
            return [Issue("bad_basis", f"{s.ref}에 「{s.value[:60]}」라는 글이 없습니다. {how}", s.ref)]
        if too_short(s.value):
            return [Issue("bad_basis", f"「{s.value}」만으로는 왜 하나로 정해지는지 알 수 없습니다. 정해 주는 내용이 드러나는 만큼 길게 옮기세요.", s.ref)]
        return []
    told = [ctx.opinion.text, ctx.heard] if s.kind == "feedback" else [a.text for a in ctx.answers]
    if not any(find_text(t, s.value) for t in told):
        return [Issue("bad_basis", f"{'의견' if s.kind == 'feedback' else '받은 답'}에 「{s.value[:60]}」라는 글이 없습니다. {how}")]
    if s.kind == "feedback" and (said := _LEFT_OPEN.search(s.value)):
        return [Issue("bad_basis", f"「{said.group()}」은(는) 고를 것을 남긴 말이지 하나로 정해 주는 말이 아닙니다. 정해 주는 낱말만 옮기세요. {how}")]
    return []


def _sums(text: str) -> list[str]:
    """차례로 적은 인원 가운데 셈이 맞는 것. "120부에서 2부를 뺀 118명", "남 60명, 여 58명, 모두 118명"."""
    found, out = [n.value for n in numbers(text) if _counts(text, n)], []
    for k in range(2, len(found)):
        for i in range(k - 1):
            for sign, total in ((" − ", found[i] - sum(found[i + 1 : k])), (" + ", sum(found[i:k]))):
                if total == found[k] and max(found[i], total) >= 10:  # 작은 수끼리는 우연히 맞는다
                    out.append(f"{sign.join(map(str, found[i:k]))} = {total}")
    return out


def _broken_sums(doc: Document, edits: list[Edit]) -> list[str]:
    """고치기 전에는 맞았는데 고친 뒤에는 맞지 않는 셈. 뺀 까닭은 코드가 알 수 없으므로 막지 않고 알린다."""
    out = []
    for i in dict.fromkeys(e.block_id for e in edits):
        b = doc.get(i)
        assert b is not None
        was, now = _sums(b.text), apply_text(b.text, [e for e in edits if e.block_id == i])
        said, still = (sum(_counts(x, n) for n in numbers(x)) for x in (b.text, now))
        if not b.table and len(_sums(now)) < len(was) and still >= said:  # 수를 덜 적었으면 그 셈을 더 말하지 않는 것이다
            out.append(f"「{now[:60]}{'…' if len(now) > 60 else ''}」에 적은 인원의 셈이 맞지 않게 됐습니다. 고치기 전에는 맞는 셈이었습니다({was[0]}). 새 분석에 맞게 고쳐 주세요.")
    return out


def _fit_all(doc: Document, edits: list[Edit]) -> list[Edit]:
    """바꾼 말 뒤의 조사를 맞춘다. 늘어난 자리가 다른 수정과 겹치면 그대로 둔다."""
    out = list(edits)
    for i, e in enumerate(edits):
        fitted = fit(doc.get(e.block_id).text, e)  # type: ignore[union-attr]
        if not any(_overlap(fitted, x) for j, x in enumerate(out) if j != i):
            out[i] = fitted
    return out


def too_short(quote: str) -> bool:
    """"이용"처럼 어디에나 있는 낱말 하나는 근거가 되지 못한다."""
    size = len(re.sub(r"\s+", "", quote))
    return size < 4 or (size < 5 and len(quote.split()) < 2)


def _emptied(doc: Document, edits: list[Edit]) -> list[Issue]:
    """문단이나 표 칸의 내용을 통째로 지웠는가. 줄표나 낱말 몇 개만 남겨도 지운 것으로 본다."""
    out = []
    final = after(doc, edits)
    for block_id in dict.fromkeys(e.block_id for e in edits):
        old, new = (len(re.findall(r"\w", d.get(block_id).text)) for d in (doc, final))  # type: ignore[union-attr]
        if new == 0 or (old >= 20 and new * 5 < old):
            out.append(Issue("whole_delete", f"{block_id}의 글을 통째로 지웠습니다. 문단이나 표의 칸을 없애는 일은 학생이 정해야 합니다. decision을 student로 내고 todos에 적으세요.", block_id))
    return out


_NAMED_WORD = re.compile(r"[\"'“‘「『<]([^\"'“”‘’「」『』<>\n]{1,40})[\"'”’」』>]")
_SWAP = re.compile(r"(?<![가-힣A-Za-z])([가-힣A-Za-z][가-힣A-Za-z ]{0,20}?)(?:은|는|을|를)\s(?:모두\s|전부\s)?([가-힣A-Za-z]+?)(?:으로|로)\s?(?:모두\s|전부\s)?(?:쓰|써|바꾸|바꿔|고치|고쳐|통일|수정|변경|적)")


def _pointed_at(text: str, changes: list[Change]) -> list[Change]:
    """의견이 바꾸라고 집은 말보다 changes의 old를 길게 적었으면, 집은 말로도 자리를 찾는다."""
    said = [m[1].strip() for m in _NAMED_WORD.finditer(text)] + [m[1].strip() for m in _SWAP.finditer(text)]
    kept = protected_quotes(text)
    out = {}
    for c in changes:
        old, new = c.old.strip(), c.new.strip()
        for word in dict.fromkeys(said):
            if not word or numbers(word) or word == old or not find_text(old, word) or find_text(new, word) or any(find_text(q, word) for q in kept):
                continue
            s, e = find_text(old, word)[0]
            head, tail = old[:s], old[e:]
            swapped = new[len(head) : len(new) - len(tail)] if new.startswith(head) and new.endswith(tail) and len(new) > len(head) + len(tail) else ""
            out[word] = Change(c.what, word, swapped)
    return list(out.values())


def _undeclared(doc: Document, changes: list[Change], edits: list[Edit]) -> list[Change]:
    """고쳤지만 changes에 적지 않은 값. 같은 값이 남은 자리를 찾는 데 쓴다."""
    declared = {n.value for c in changes for n in changed_numbers(c)}
    out = {}
    for e in edits:
        b = doc.get(e.block_id)
        if b is None or not numbers(e.new):
            continue
        new = values_in(e.new)
        for n in block_numbers(doc, b):
            small = n.unit in (None, "통계") and n.value % 1 == 0 and abs(n.value) < 10
            if n.role == "value" and _touches(e, n.start, n.end) and n.value not in declared | new and not small:
                unit = "" if n.unit in (None, "통계") else n.unit
                out[n.value, unit] = Change("함께 바뀐 값", f"{n.text}{unit}", "")
    return list(out.values())


def _still_fits(final: Document, s: Spot, edits: list[Edit]) -> bool:
    """고친 뒤에도 옆의 인원과 맞는 비율인가. 합계 줄의 100.0%가 그렇다."""
    b = final.get(s.block_id)
    assert b is not None
    start = s.start + sum(len(e.new) - len(e.old) for e in edits if e.block_id == s.block_id and e.end <= s.start)
    return any(n.start == start and ratio_fits(final, b, n) for n in block_numbers(final, b))


_EMPTY_WORDS = ("해당", "사항", "없", "확인", "함", "완료", "그대로", "둠", "둡", "두었", "유지", "문제", "이상", "수정", "변경", "고치", "고칠", "불필요", "필요", "않", "합니다", "했습니다", "하였습니다", "됩니다", "입니다", "이유", "자리", "이것", "그냥", "생략", "검토", "맞", "괜찮")


def _says_nothing(reason: str) -> bool:
    """"해당 없음", "확인했습니다"처럼 그 자리에 대해 아무것도 말하지 않는 이유."""
    return sum(len(w) for w in re.findall(r"[가-힣]+", reason) if not w.startswith(_EMPTY_WORDS)) < 2


def _spot_issues(ctx: Context, sub: Submission, notes: list[str], area: set[str] | None = None, manual: dict[str, list[_ManualValue]] | None = None) -> list[Issue]:
    doc, out = ctx.doc, []
    spots, _ = find_spots(doc, sub.changes)
    listed = {s.block_id: [x for x in spots if x.block_id == s.block_id] for s in spots}
    spots += [s for s in _unsettled(ctx, sub) if not any(x.start < s.end and s.start < x.end for x in listed.get(s.block_id, []))]
    final = after(doc, sub.edits)
    answers = {a.spot_id: a for a in sub.spots}
    adding = any(c.old.strip() and c.old.strip() in c.new for c in sub.changes)  # "3.84점" → "5점 만점에 3.84점"
    missing = []
    preserved = protected_quotes(ctx.opinion.text)
    for s in spots:
        b = doc.get(s.block_id)
        assert b is not None
        covered = any(e.block_id == s.block_id and (_touches(e, s.start, s.end) or (adding and e.start == e.end and s.start <= e.start <= s.end)) for e in sub.edits)
        a = answers.get(s.id)
        if covered:
            if a and a.answer != SPOT_FIX:
                out.append(Issue("spot_conflict", f"{s.id} 「{s.text}」는 고쳤는데 spots에는 {a.answer}라고 적었습니다.", s.block_id))
            continue
        if area is not None and s.block_id not in area and a is None:
            continue  # 지목한 범위 밖에는 이 의견의 수정을 제안하지 않는다
        if a is None and different_ratio(doc, b, s.start, s.end, sub.edits):
            continue
        if a is None and any(lo <= s.start < s.end <= hi for q in preserved for lo, hi in find_text(b.text, q)):
            continue  # 그대로 두라고 명시한 인용을 다시 설명하게 하지 않는다
        if s.why == "ratio" and a is None and _still_fits(final, s, sub.edits):
            continue
        if a and a.answer in (SPOT_KEEP, SPOT_RECALC):
            if _says_nothing(a.reason):
                out.append(Issue("no_reason", f"{s.id} 「{s.text}」를 그대로 두는 이유를 적으세요. 그 자리가 무엇을 나타내는지 드러나야 합니다.", s.block_id))
            continue
        if not b.editable:
            if not manual or not _manual_covers(manual, b.id, s.start, s.end):
                notes.append(f"각주나 머리글은 직접 고쳐 주세요: 「{_context(b, s.start, s.end)}」")
            continue
        if a and a.answer == SPOT_FIX:
            out.append(Issue("spot_not_fixed", f"{s.id} 「{s.text}」를 고친다고 했는데 edits에 없습니다.", s.block_id))
        else:
            missing.append(f"- {s.id} 「{_context(b, s.start, s.end)}」")
    if missing:
        out.append(Issue("spot_missing", "아직 답하지 않은 자리가 있습니다. edits로 고치거나, spots에 keep과 이유를 적으세요.\n" + "\n".join(missing)))
    return out


_DAY = re.compile(r"(\d{4})\s?[.\-/년]\s?(\d{1,2})\s?[.\-/월]\s?(\d{1,2})(?!\d)일?")


def _days(text: str) -> list[tuple[int, int, tuple[int, ...]]]:
    return [(*m.span(), tuple(map(int, m.groups()))) for m in _DAY.finditer(text)]


def _content_issues(ctx: Context, edits: list[Edit]) -> list[Issue]:
    doc, out = ctx.doc, []
    by: dict[str, list[Edit]] = {}
    for e in edits:
        by.setdefault(e.block_id, []).append(e)
    days = {day for t in [ctx.stated, *(b.text for b in doc.blocks)] for _, _, day in _days(t)}
    final, facts = after(doc, edits), [ctx.stated, *(b.text for b in ctx.seen.blocks)]
    rough = {x for t in facts for x in rough_counts(t)}
    # 수식은 읽지 못해 번호를 모를 수 있으므로, 원고나 의견이 말한 식 번호도 있는 것으로 본다
    have = _targets(final) | {(p.kind, p.label) for t in facts for p in _pointers(t) if p.kind == "식"}
    for block_id, group in by.items():
        b = doc.get(block_id)
        assert b is not None
        new_text = apply_text(b.text, group)
        at_start = len(out)
        out += _new_pointers(ctx, have, b, new_text)
        for x in dict.fromkeys(x for x in rough_counts(new_text) if x not in rough):
            out.append(Issue("no_source", f"{b.id}에 새로 넣은 어림수 「{x}」는 원고와 피드백에 없습니다.", b.id))
        for n, e in _new_numbers(b, doc, group):
            if n.role in ("value", "date"):
                if any(s <= n.start < z and day in days for s, z, day in _days(new_text)) or ratio_backed(ctx, new_text, n, e.sources):
                    continue  # 있던 날짜를 다른 꼴로 적은 것, 80.0과 20.0을 8:2로 적은 것
                problem = source_problem(ctx, n, e.sources, b, text=new_text) if n.role == "value" else "원고와 피드백에 없는 날짜입니다."
                if problem:
                    out.append(Issue("no_source", f"{b.id}에 새로 넣은 숫자 {n.text}: {problem}", b.id))
            elif n.role == "list" and not _follows(ctx, final, b, n):
                out.append(Issue("no_source", f"{b.id}의 맨 앞에 넣은 번호 {n.text}은(는) 앞뒤 번호와 이어지지 않고 피드백에도 없습니다.", b.id))
        if not any(i.code == "no_source" for i in out[at_start:]):
            out += numeral_issues(ctx, b, group, new_text)
        # 저자나 연도 어느 쪽을 바꿔도 다른 인용이 된다
        clean = len(out)
        old_cites = {(y, tuple(_cited_names(who)), tuple(_co_authors(who))) for y, who in _citations(b.text)}
        for n, who in _cited(new_text):
            if (n.value, tuple(_cited_names(who)), tuple(_co_authors(who))) not in old_cites and not _known_citation(ctx, b, who, n):
                out.append(_no_citation(b, new_text[max(0, n.start - 16) : n.end + 1].strip()))
        said = _unknown_authority(ctx, new_text, b.text)
        if said and len(out) == clean:  # 한 인용을 두 번 탓하지 않는다
            out.append(_no_citation(b, said))
    written = _new_text_issue(ctx, by)
    return [*out, written] if written else out


def _no_citation(b: Block, cited: str) -> Issue:
    return Issue("new_citation", f"{b.id}에 원고와 피드백에 없는 참고문헌 「{cited}」를 넣었습니다. 참고문헌은 지어낼 수 없습니다. 새 문헌이 필요하면 decision을 student로 내세요.", b.id)


def _follows(ctx: Context, final: Document, b: Block, n: Number) -> bool:
    """새로 붙인 목록이나 제목의 번호가 의견에 있거나 앞뒤 번호와 이어지는가."""
    if any(m.value == n.value for m in ctx.given_numbers):
        return True

    def label(x: Block) -> list[int] | None:
        m = re.match(r"\s*제?\s*(\d+(?:\.\d+)*)", x.text)
        return [int(p) for p in m[1].split(".")] if m else None

    if b.kind == "heading":
        others = [x for x in final.blocks if x.kind == "heading" and x.id != b.id]
    else:
        at = next(i for i, x in enumerate(final.blocks) if x.id == b.id)
        others = [*final.blocks[max(0, at - 1) : at], *final.blocks[at + 1 : at + 2]]
    mine = label(final.get(b.id))  # type: ignore[arg-type]
    if not mine or mine[-1] == 1:
        return True
    return any(x[:-1] == mine[:-1] and abs(x[-1] - mine[-1]) == 1 for o in others if (x := label(o)))


# --- 학생과 교수님이 읽는 글 ---

# 고친 자리를 세거나, 쪽과 마감을 말할 때 쓰는 숫자. 연구의 값이 아니라서 근거를 묻지 않는다
_PLACES = r"(?:곳|군데|자리|문장|문단|낱말|용어|표현|제목|각주|항목|칸|의견|숫자|값|표|그림|인용|문헌)"
_PLAIN_AFTER = re.compile(rf"(?:\s?[-–~]\s?\d+)?\s?(?:곳|군데|자리|가지|문장|문단|행|열|칸|줄|쪽|페이지|개(?:의)?\s?{_PLACES}|번(?:째|\s?(?:의견|문항|질문|항목|피드백)))")
_PLAIN_BEFORE = re.compile(rf"(?:pp?\.\s?(?:\d+\s?)?[-–~]?|{_PLACES}(?:은|는|이|가|을|를)?\s)$")
_DEADLINE = re.compile(r"(?:(\d{4})(?:\s?년|\.)\s?)?(?:\d{1,2}(?:\s?월|\.)\s?)?(?:\d{1,2}(?:\s?일|\.)?)?\s?(?:까지|이전|전까지|안에)")
_FEW = {"번", "번째", "집단", "그룹", "종류", "단계", "차례", "편"}
_DRAW = re.compile(r"\s?[)\]>〉】]?\s?(?:으로|로)\s(?:[가-힣]+\s){0,2}?(?:그려|그리|만들|정리해)\s?(?:넣|주|보|추가|세요|십시오|기)")  # "그림 1로 그려 넣어 주세요"
_WAS_BEFORE = re.compile(r"(?:원래|기존|이전|예전|종전|당초|처음|옛|(?:고치기|바꾸기|바뀌기|수정하기|수정)\s전)[^.\d\n]{0,16}$")
_WAS_AFTER = re.compile(r"\s?[가-힣%]{0,3}?(?:이던|였던|이었|였)")
_TO_MAKE = re.compile(r"[^.\n]{0,24}(?:새로|만들|만드|추가[하해]|덧붙|없습|없어|없는|없다)")  # 아직 없는 표를 만들라거나 없다고 알리는 말


def _plain(text: str, n: Number) -> bool:
    if n.role in ("ref", "list", "cite"):  # 가리킨 것과 인용은 따로 본다
        return True
    this_year = date.today().year
    if any(m.start() <= n.start < m.end() and (not m[1] or int(m[1]) >= this_year) for m in _DEADLINE.finditer(text)):
        return True
    if n.role == "date" or n.value % 1 or n.spoken:
        return False
    if n.unit == "년" and this_year <= n.value <= 2099 or n.unit == "%" and n.value == 100:
        return True
    if not n.text.isdigit() and n.value <= 10 and (n.unit in _FEW or n.text == "한"):  # "두 집단", "한 번"
        return True
    if n.unit in (None, "개") and _PLAIN_BEFORE.search(text[: n.start]):
        return True
    return _PLAIN_AFTER.match(text, n.end) is not None


def _unquote(ctx: Context, text: str, seen: str) -> str:
    """원문을 그대로 옮긴 낫표 안의 글을 뺀다. "118명"에서 「18」만 떼어 온 것은 옮긴 것이 아니다."""

    def check(m: re.Match[str]) -> str:
        quote = m[1]
        whole = re.search(r"(?<![\d.,])" + re.escape(quote) + r"(?!\d)", seen)
        return " " if len(quote) >= 8 and whole or len(quote) >= 30 and quote in seen else quote

    return re.sub(r"「([^「」]+)」", check, text)


def _untitled(ctx: Context, text: str) -> str:
    """원고에 있는 제목을 번호까지 그대로 부른 것을 뺀다. "2.2 설문"의 2.2는 값이 아니다."""
    for t in {b.title for b in ctx.doc.blocks if b.kind == "heading"}:
        if re.match(r"\d[\d.\-]*\s*[^\d\s]", t):
            text = re.sub(rf"(?<![\d.,]){re.escape(t)}", " ", text)
    return text


def _was(text: str, n: Number) -> bool:
    """고치기 전의 값이라고 밝혀 말했는가. "15초에서 10초로", "원래 15초"."""
    found = numbers(text)
    i = next((i for i, m in enumerate(found) if m.start == n.start), None)
    if i is None:
        return False
    later = found[i + 1] if i + 1 < len(found) else None
    turned = later is not None and compatible(n.unit, later.unit) and later.start - n.end <= 12 and re.match(r"\s?[가-힣%]{0,3}?(?:에서|을|를|→|➝|->)", text[n.end :]) and re.match(r"\s?[가-힣%]{0,3}?(?:으로|로)", text[later.end :])
    return bool(turned) or _denied(text, found, i) or _WAS_BEFORE.search(text[: n.start]) is not None or _WAS_AFTER.match(text, n.end) is not None


def _told_issues(ctx: Context, sub: Submission) -> list[Issue]:
    """학생과 교수님이 읽는 글에도 지어낸 숫자, 인용, 표 번호가 들어가지 않게 한다."""
    doc = ctx.visible
    said = [ctx.stated, ctx.heard, *(ctx.seen.get(i).text for i in {e.block_id for e in ctx.moved})]  # type: ignore[union-attr]
    seen = "\n".join([ctx.given, ctx.heard, *(b.text for b in ctx.doc.blocks)])
    given = [(n, t) for t in said for n in numbers(t)]
    now = [(b, n) for b in ctx.seen.blocks for n in block_numbers(ctx.seen, b)]
    old = [(b, n) for b in (doc.get(i) for i in {e.block_id for e in ctx.moved}) if b for n in block_numbers(doc, b)]
    days = {day for t in [*said, *(b.text for b in doc.blocks)] for _, _, day in _days(t)}
    rough = {x for t in [*said, *(b.text for b in doc.blocks)] for x in rough_counts(t)}
    pointed: set[tuple[str, str]] | None = None
    out = []

    def bad(name: str, what: str, how: str) -> None:
        out.append(Issue("told_number", f"{name}에 쓴 {what}은(는) 원고, 피드백, 계산 어디에도 없는 {how}"))

    for name, text in (("reason", sub.reason), ("question", sub.question), *(("todos", t.text) for t in sub.todos if not t.auto), *(("spots의 reason", a.reason) for a in sub.spots)):
        text = _untitled(ctx, _unquote(ctx, text, seen))
        for n in numbers(text):
            if _plain(text, n) or any(s <= n.start < z and day in days for s, z, day in _days(text)):
                continue

            def rounded(m: Number, n: Number = n) -> bool:
                return bool(n.value % 1) and m.role == "value" and compatible(m.unit, n.unit) and rounds_to(m.value, n.value)

            def backed(places: list[tuple[Block, Number]], n: Number = n, text: str = text) -> bool:
                return any(rounded(m) or _backs(m, n) and same_kind(m, "" if b.table else b.text, n, text) and not (is_entry(b) and m.unit is None and n.unit) and cell_counts(ctx.seen, b, m, n, text) for b, m in places)

            if any(rounded(m) or _backs(m, n) and same_kind(m, t, n, text) for m, t in given) or backed(now):
                continue
            if backed(old):  # 다른 의견이 이미 바꾼 값
                if not name.startswith("spots") and not _was(text, n):
                    out.append(Issue("told_number", f"{name}에 쓴 {n.text}은(는) 다른 의견에서 이미 바뀐 옛값입니다. 바뀐 뒤의 값을 쓰세요."))
                continue
            if not any(_calc_backs(ctx, c, n) for c in ctx.calcs.values()):
                bad(name, n.text, "값입니다. 빼거나 calc로 계산한 값을 쓰세요.")
        for x in rough_counts(text):
            if x not in rough:
                bad(name, f"「{x}」", "어림수입니다.")
        for n, who in _cited(text):
            if not _known_citation(ctx, None, who, n):
                bad(name, f"「{text[max(0, n.start - 12) : n.end + 1].strip()}」", "문헌입니다. 문헌은 지어낼 수 없습니다.")
        authority = _unknown_authority(ctx, text)
        if authority:
            bad(name, f"「{authority}」", "문헌입니다. 문헌은 지어낼 수 없습니다.")
        for p in _pointers(text):
            if pointed is None:
                pointed = _targets(doc) | {(p.kind, p.label) for t in [ctx.given, ctx.heard, *(b.text for b in doc.blocks)] for p in _pointers(t)}
            renumber = "번호" in _sentence(text, p.start)
            if (p.kind, p.label) not in pointed and not _TO_MAKE.match(text, p.end) and not (name == "todos" and p.kind in ("표", "그림") and _DRAW.match(text, p.end)) and not renumber:
                bad(name, f"「{text[p.start : p.end]}」", "표, 그림, 장이나 절입니다.")
    return out


def recalc_todos(doc: Document, changes: Sequence[Change] = ()) -> list[Todo]:
    """다시 분석하면 바뀌는 값이 있는 곳을 한 줄로 모은 할 일."""
    from .links import analysis  # links가 이 모듈을 쓰므로 여기서 부른다

    places: dict[str, str] = {}  # 화면에 보일 이름 → 그곳의 첫 자리
    for b in sorted((b for b, _ in analysis(doc, list(changes))), key=lambda b: _order(doc)[b.id]):
        places.setdefault(_place_name(doc, b), b.id)
    if not places:
        return []
    return [Todo(f"다시 계산할 값이 있는 곳: {', '.join(places)}", list(places.values()), auto=True)]


def _place_name(doc: Document, b: Block) -> str:
    if b.table or b.kind == "caption":
        cap = caption_of(doc, b.table) if b.table else b
        title = cap.title if cap else ""
        named = [title[p.start : p.end].strip(" <[(〈【") for p in _pointers(title) if p.kind == "표"]
        return named[0] if named else f"{b.table[1:]}번째 표" if b.table else f"「{b.title[:30]}」"
    if b.kind == "heading":
        return f"「{b.title[:30]}」"
    if b.kind in ("footnote", "header"):
        from .pipeline import place  # pipeline이 이 모듈을 쓰므로 여기서 부른다

        return place(doc, b.id)
    return b.section[-1] if b.section else "맨 앞"


def _order(doc: Document) -> dict[str, int]:
    return {b.id: i for i, b in enumerate(doc.blocks)}


def _anchored(doc: Document, todos: list[Todo]) -> tuple[list[Todo], list[Issue]]:
    """할 일의 자리에 적은 표 번호(t1)를 그 표의 제목이나 첫 칸으로 바꾼다."""
    out, issues = [], []
    for t in todos:
        ids = []
        for i in t.block_ids:
            if doc.get(i) is None and (cells := doc.table(i)):
                i = (caption_of(doc, i) or cells[0]).id
            if doc.get(i) is None:
                issues.append(Issue("no_block", f"todos에 적은 {i}라는 자리는 없습니다.", i))
            ids.append(i)
        out.append(replace(t, block_ids=list(dict.fromkeys(ids))))
    return out, issues


# --- 의견끼리 만나는 자리 ---


@dataclass
class Bundle:
    opinion_ids: list[str]
    conflict: str = ""  # 비어 있지 않으면 서로 부딪친다


def _clash(a: str, b: str, ea: Edit, eb: Edit, doc: Document | None, said: dict[str, str]) -> str:
    """교수님께 그대로 물을 수 있는 말로 적는다. doc을 받으면 자리를, said를 받으면 두 의견의 원문을 넣는다."""
    from .pipeline import place  # pipeline이 이 모듈을 쓰므로 여기서 부른다

    where = f"{place(doc, ea.block_id)}에서 " if doc else ""

    def side(i: str, e: Edit) -> str:
        what = f"{quote(e.old, '을')} {quote(e.new, '으로')} 고치게" if e.old and e.new else f"{quote(e.old, '을')} 지우게" if e.old else f"{quote(e.new, '을')} 넣게"
        return f"{'「' + said[i].strip()[:80] + '」 의견대로면' if said.get(i) else i.removeprefix('o') + '번 의견대로면'} {what}"

    return f"{where}두 의견의 수정이 부딪칩니다. {side(a, ea)} 되고, {side(b, eb)} 됩니다."


def bundles(edits_by_opinion: dict[str, list[Edit]], doc: Document | None = None, said: dict[str, str] | None = None) -> list[Bundle]:
    """같은 자리를 고치는 의견을 묶는다. said는 의견 번호마다의 원문이다."""
    ids = list(edits_by_opinion)
    parent = {i: i for i in ids}

    def root(i: str) -> str:
        while parent[i] != i:
            i = parent[i]
        return i

    clash: dict[frozenset[str], str] = {}
    for x, a in enumerate(ids):
        for b in ids[x + 1 :]:
            for ea in edits_by_opinion[a]:
                for eb in edits_by_opinion[b]:
                    if _overlap(ea, eb):
                        parent[root(b)] = root(a)
                        if (ea.start, ea.end, ea.new) != (eb.start, eb.end, eb.new):
                            clash[frozenset((a, b))] = _clash(a, b, ea, eb, doc, said or {})
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(root(i), []).append(i)
    return [Bundle(g, next((m for k, m in clash.items() if k <= set(g)), "")) for g in groups.values()]


def combine(edits_by_opinion: dict[str, list[Edit]], doc: Document | None = None) -> list[Edit]:
    """승인한 의견의 수정을 글의 차례로 모은다. 똑같은 수정은 하나만 남긴다. 부딪치면 ValueError."""
    for b in bundles(edits_by_opinion, doc):
        if b.conflict:
            raise ValueError(b.conflict)
    out: dict[tuple, Edit] = {}
    for edits in edits_by_opinion.values():
        for e in edits:
            out.setdefault((e.block_id, e.start, e.end, e.new), e)
    order = _order(doc) if doc else {}  # doc이 없으면 번호의 크기로 "p8"을 "p13" 앞에 둔다
    return sorted(out.values(), key=lambda e: (order.get(e.block_id, 0), [int(x) for x in re.findall(r"\d+", e.block_id)], e.start))


_PROMPT_COPY = 30


@lru_cache(maxsize=32)
def _prompt_parts(instructions: str) -> frozenset[str]:
    return frozenset(instructions[i : i + _PROMPT_COPY] for i in range(len(instructions) - _PROMPT_COPY + 1))


def copies_prompt(instructions: str, reply: str) -> bool:
    """응답 원문과 JSON으로 읽은 문장 모두에서 지시문을 그대로 옮긴 부분을 찾는다."""
    parts = _prompt_parts(instructions.partition("\n<표기취향>\n")[0])

    def copied(text: str) -> bool:
        return any(text[i : i + _PROMPT_COPY] in parts for i in range(len(text) - _PROMPT_COPY + 1))

    try:
        start = reply.index("{")
        decoded, end = json.JSONDecoder(strict=False).raw_decode(reply[start:])
    except (ValueError, RecursionError):
        return copied(reply)
    # 지시문의 JSON 예시와 같은 일반적인 키·괄호 배열은 복사가 아니다.
    if copied(reply[:start]) or copied(reply[start + end :]):
        return True
    waiting = [decoded]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str) and copied(item):
            return True
        if isinstance(item, dict):
            waiting.extend(item)
            waiting.extend(item.values())
        elif isinstance(item, list):
            waiting.extend(item)
    return False
