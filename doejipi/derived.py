"""명시된 표의 산술 관계. 셈은 코드가 하고 무엇을 고칠지는 해결·검토와 승인이 정한다."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

from .context import Context, _sentence, _span, after
from .find import Number, _memo, block_numbers, caption_of, cells, family, find_text, numbers, quoted, rounds_to
from .schema import SPOT_KEEP, Block, Document, Edit, Issue, Submission

_AVG = re.compile(r"(?:산술\s*)?평균|Average|Mean", re.I)
_SUM = re.compile(r"합\s*계|총\s*계|Total", re.I)
_RATE = re.compile(r"증감률|성장률|증가율|전년\s*대비|YoY", re.I)
_PCT = re.compile(r"\s*\(\s*%\s*\)\s*$")
_TRIAL = re.compile(r"회차|측정\s*순서|시행\s*순서|Trial", re.I)
_COUNTS = re.compile(r"(.*?)(?:기록지\s*수|건수|인원|응답\s*수|사례\s*수)\s*$")
_RECALC = re.compile(r"다시\s*(?:계산|산출)|계산(?:을)?\s*다시|(?:평균|합계|비율|증감률|증가율)[^.\n]{0,12}다시\s*(?:구하|내[고라세])")
_NON_DETAIL = re.compile(r"(?<![가-힣])(?:소\s*계|중간\s*합계|부분\s*합계|합\s*계|총\s*계|subtotal|total)(?![가-힣A-Za-z])|평균|비율|증감률|증가율|감소율|중앙값|표준편차|\b(?:rate|mean|avg|average|median|ratio|percent)\b", re.I)
_NON_ADDITIVE = re.compile(r"단가|단위\s*가격|unit\s+price|\(%\)", re.I)
_INLINE_RATE = re.compile(r"(?<![\d.])(?P<rate>\d{1,10}(?:\.\d{1,10})?)\s*(?:%|퍼센트)\s*\(\s*(?P<part>\d{1,12})\s*/\s*(?P<total>\d{1,12})\s*\)")
_RATE_WORDS = re.compile(r"[가-힣]*(?:비율|[가-힣]+[률율])(?=(?:을|를|은|는|이|가)?\W|$)")


@dataclass(frozen=True)
class Relation:
    kind: str
    target: str
    inputs: tuple[str, ...]
    label: str = ""
    unit: str = ""

    def values(self, doc: Document) -> tuple[Number, Decimal] | None:
        ns = [_single(doc, doc.get(i)) for i in (self.target, *self.inputs)]
        if not all(ns):
            return None
        printed, *ins = [n for n in ns if n is not None]
        vals = [n.value for n in ins]
        units = {family(n.unit) for n in ins if n.unit}
        if len(units) > 1 or self.kind in ("평균", "합계") and printed.unit and units and family(printed.unit) not in units:
            return None
        if self.kind == "평균":
            return printed, sum(vals) / len(vals)
        if self.kind == "합계":
            return printed, sum(vals)
        if vals[1] <= 0:
            return None
        return printed, ((vals[0] - vals[1]) if self.kind == "증감률" else vals[0]) / vals[1] * 100


def _single(doc: Document, b: Block | None) -> Number | None:
    if b is None or not re.fullmatch(r"\s*[+−-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?:%|[가-힣A-Za-z]+)?\s*", b.text):
        return None
    ns = [n for n in block_numbers(doc, b) if n.role == "value"]
    return ns[0] if len(ns) == 1 else None


def _table(doc: Document, t: str) -> Iterator[Relation]:
    grid = cells(doc, t)
    text = {p: b.text.strip() for p, b in grid.items()}
    ids = {p: b.id for p, b in grid.items() if _single(doc, b)}
    rows, cols = sorted({r for r, _ in grid if r and r > 1}), sorted({c for _, c in grid if c and c > 1})
    cap = caption_of(doc, t)

    def aggregate(kind: str, target: tuple[int, int], parts: list[tuple[int, int]], head: str) -> Iterator[Relation]:
        if len(parts) > 1 and target in ids and all(p in ids for p in parts):
            unit = re.search(r"\(([^()]+)\)$", head)
            yield Relation(kind, ids[target], tuple(ids[p] for p in parts), f"{head} {cap.text if cap else ''}", unit[1] if unit else "")

    def detail(label: str) -> bool:
        return bool(label and not _NON_DETAIL.search(label) and not _NON_ADDITIVE.search(label))

    for r in rows:
        name = text.get((r, 1), "")
        for c in cols:
            head = text.get((1, c), "")
            if _AVG.fullmatch(name) and _TRIAL.search(text.get((1, 1), "")):
                yield from aggregate("평균", (r, c), [(i, c) for i in rows if i < r and detail(text.get((i, 1), ""))], head)
            elif _SUM.fullmatch(name) and detail(head):
                yield from aggregate("합계", (r, c), [(i, c) for i in rows if i < r and detail(text.get((i, 1), ""))], head)
            if _AVG.fullmatch(head) and all(_TRIAL.search(text.get((1, j), "")) for j in cols if j < c):
                yield from aggregate("평균", (r, c), [(r, j) for j in cols if j < c], name)
            elif _SUM.fullmatch(head) and detail(name):
                # 가로로 놓인 서로 다른 지표(단가×수량 등)는 덧셈이 아니다.
                # 같은 단위로 이름 붙인 세부 열끼리만 더한다.
                parts = [(r, j) for j in cols if j < c and detail(text.get((1, j), ""))]
                units = [re.search(r"\(([^()]+)\)$", text[1, j]) for _, j in parts]
                banned = any(_NON_ADDITIVE.search(text.get((1, j), "")) and not _NON_DETAIL.search(text.get((1, j), "")) for j in cols if j < c)
                if units and all(units) and len({m[1] for m in units if m}) == 1 and not banned:
                    yield from aggregate("합계", (r, c), parts, name)
            if _RATE.search(head) and _PCT.search(head) and re.search(r"연도|년도|year", text.get((1, 1), ""), re.I):
                # 한 가지 연간 계열이 바로 왼쪽에 있고 연도가 연속될 때만 전년 대비로 본다.
                series = [j for j in cols if j != c and (r, j) in ids and not _PCT.search(text.get((1, j), ""))]
                a, b = text.get((r, 1), ""), text.get((r - 1, 1), "")
                if series == [c - 1] and all(re.fullmatch(r"\d{4}", x) for x in (a, b)) and int(a) == int(b) + 1 and all(p in ids for p in ((r, c), (r, c - 1), (r - 1, c - 1))):
                    yield Relation("증감률", ids[r, c], (ids[r, c - 1], ids[r - 1, c - 1]), text.get((1, c - 1), ""), "%")
            if (r, c) in ids and (m := re.fullmatch(r"(.+?)\s*비율\s*\(%\)", name)):
                # 지표별 한 열: 같은 이름의 건수와 유일한 전체/검토 건수가 있을 때만.
                key = m[1].strip()
                nums, bases = [], []
                for i in rows:
                    if (i, c) not in ids or not (label := _COUNTS.fullmatch(text.get((i, 1), ""))):
                        continue
                    prefix = label[1].strip()
                    if prefix == key:
                        nums.append(ids[i, c])
                    elif prefix in {"전체", "총", "검토"}:
                        bases.append(ids[i, c])
                if len(nums) == len(bases) == 1:
                    yield Relation("비율", ids[r, c], (nums[0], bases[0]), key, "%")


def relations(doc: Document) -> list[Relation]:
    memo = _memo(doc)
    if "derived" not in memo:
        memo["derived"] = [r for t in dict.fromkeys(b.table for b in doc.blocks if b.table) for r in _table(doc, t)]
    return memo["derived"]


def _has_label(text: str, label: str) -> bool:
    return bool(label and re.search(rf"(?<![^\W_]){re.escape(label)}(?=(?:은|는|이|가|을|를|의|도|만)?(?:\W|$))", text, re.I))


def _opposite(text: str, label: str) -> bool:
    return bool(label and re.search(rf"(?<![^\W_])(?:불|비|미|무|非)\s*{re.escape(label)}", text))


def _copied(r: Relation, quote: str, n: Number) -> bool:
    if re.search(r"무관하|(?:와|과)\s*관계없|별도\s*(?:지표|비율|항목)", quote):
        return False
    if r.kind == "비율":
        return family(n.unit) == "%" and _has_label(quote, r.label) and not _opposite(quote, r.label)
    nearby = {w for w in re.findall(r"[가-힣A-Za-z]{2,}", r.label) if w not in {"표", "최대", "산술평균", "평균", "합계"}}
    if r.kind == "증감률":
        return bool(family(n.unit) == "%" and "할인" not in quote and (_RATE.search(quote) or "전년보다" in quote) and (not nearby or any(_has_label(quote, w) for w in nearby) or _has_label(quote, "매출액") and "매출" in r.label))
    marker = _AVG if r.kind == "평균" else _SUM
    return bool(r.unit and family(n.unit) == family(r.unit) and marker.search(quote) and nearby and any(_has_label(quote, w) for w in nearby))


def opposite_edits(doc: Document, edits: list[Edit]) -> list[Issue]:
    """비율을 고치면서 명시적으로 반대 항목인 비율에 같은 값을 옮겼는가."""
    touched = {e.block_id for e in edits}
    rows = [r for r in relations(doc) if r.kind == "비율" and r.target in touched]
    if not rows:
        return []
    new = after(doc, edits)
    out = []
    for r in rows:
        old, now = r.values(doc), r.values(new)
        if not old or not now or old[0].value == now[0].value or not rounds_to(now[1], now[0].value):
            continue
        for e in edits:
            b = doc.get(e.block_id)
            if not b or b.table:
                continue
            quote = _sentence(b.text, e.start)
            same_source = any(s.kind == t.kind and s.ref == t.ref for x in edits if x.block_id == r.target for t in x.sources for s in e.sources)
            if same_source and _opposite(quote, r.label) and not _has_label(quote, r.label) and any(n.value == old[0].value and family(n.unit) == "%" and n.start < e.end and e.start < n.end for n in block_numbers(doc, b)) and now[0].value in {n.value for n in numbers(e.new)}:
                out.append(Issue("opposite_ratio", f"{b.id}은(는) 표와 반대 항목을 말합니다. 표의 비율과 같은 값으로 바꿀 근거가 없습니다.", b.id))
    return out


def different_ratio(doc: Document, b: Block, start: int, end: int, edits: list[Edit]) -> bool:
    """다른 비율로 확인된 자리에는 설명을 다시 적게 하지 않는다."""
    if b.table or not any((cell := doc.get(e.block_id)) and cell.table for e in edits):
        return False
    given = {e.block_id for e in edits}
    quote = _sentence(b.text, start)
    return any(r.kind == "비율" and r.target in given and _opposite(quote, r.label) and not _has_label(quote, r.label) and
               (old := r.values(doc)) and any(n.value == old[0].value and family(n.unit) == "%" and n.start < end and start < n.end for n in block_numbers(doc, b))
               for r in relations(doc))


def _evidence(ctx: Context, sub: Submission) -> list[tuple[str, str]]:
    doc = ctx.seen
    quoted = [(q.block_id, q.text) for q in sub.quotes if (b := doc.get(q.block_id)) and find_text(b.text, q.text)]
    for s in sub.spots:
        if s.answer == SPOT_KEEP:
            i, a, z = _span(s.spot_id)
            if (b := ctx.visible.get(i)) and 0 <= a < z <= len(b.text):
                if b.table:
                    quoted.append((i, b.text[a:z]))
                elif any(n.start < z and a < n.end for n in numbers(b.text)):
                    quoted.append((i, _sentence(b.text, a)))
    return quoted


def related(ctx: Context, sub: Submission) -> list[Relation]:
    """근거로 인용하거나 유지하기로 한 값에 대응하는 표의 관계."""
    doc, quoted = ctx.seen, _evidence(ctx, sub)
    out = []
    for r in relations(ctx.visible):
        expected = r.values(doc)
        # 수정으로 숫자 모양을 잃어도 옛 인용으로 입력 의존성을 찾을 수 있다.
        originals = r.values(ctx.visible)
        pool = {v[0].value for v in (expected, originals) if v}
        if any(i == r.target or (not b.table and any(n.value in pool and _copied(r, q, n) for n in numbers(q))) for i, q in quoted if (b := doc.get(i))):
            out.append(r)
    return out


def _problem(r: Relation, value: Decimal) -> Issue:
    return Issue("derived_mismatch", f"{r.target}의 {r.kind}이(가) 입력 값으로 다시 계산한 값({value:.8g})과 맞지 않습니다. {', '.join(r.inputs)}의 값을 확인하고 calc로 다시 구하세요.", r.target, [r.target, *r.inputs])


def already_issues(ctx: Context, sub: Submission) -> list[Issue]:
    """인용이 있다고 셈까지 맞은 것은 아니다. 확인할 수 없으면 완료로 세지 않는다."""
    related_rows = related(ctx, sub)
    out = []
    for r in related_rows:
        pair = r.values(ctx.seen)
        if not pair:
            out.append(Issue("derived_unknown", f"{r.target}의 {r.kind}을(를) 확인할 입력 값이 부족합니다.", r.target))
        elif not rounds_to(pair[1], pair[0].value):
            out.append(_problem(r, pair[1]))
        else:
            original = r.values(ctx.visible)
            for i, q in _evidence(ctx, sub):
                if original and (b := ctx.seen.get(i)) and not b.table and any(n.value == original[0].value and _copied(r, q, n) and not rounds_to(pair[1], n.value) for n in numbers(q)):
                    out.append(Issue("derived_copy", f"{i}에 옮긴 {r.kind}이(가) {r.target}의 다시 계산한 값과 맞지 않습니다.", i))
    if not related_rows and _RECALC.search(ctx.opinion.text):
        labels = _RATE_WORDS.findall(ctx.opinion.text)
        inline = [(i, m) for i, q in _evidence(ctx, sub) if not ctx.seen.get(i).table
                  for m in _INLINE_RATE.finditer(q) if not labels or any(_has_label(_sentence(q, m.start()), label) for label in labels)]
        if len(inline) == 1:
            i, m = inline[0]
            part, total = Decimal(m["part"]), Decimal(m["total"])
            if not total or part > total or not rounds_to(part / total * 100, Decimal(m["rate"])):
                out.append(Issue("derived_mismatch", f"{i}에 적힌 비율이 같은 문장에 적힌 분자·분모와 맞지 않습니다.", i))
        else:
            out.append(Issue("derived_unknown", "다시 계산하라는 의견입니다. 일치 여부를 확인할 표와 결과를 근거에 적으세요. 확인할 수 없으면 이미 반영됨으로 끝내지 마세요."))
    return out


def broken(doc: Document, edits: Sequence[Edit]) -> list[Issue]:
    """승인한 묶음이 맞던 표 계산을 깨거나, 계산 결과를 직접 틀리게 고치지 못하게 한다."""
    touched = {e.block_id for e in edits}
    if not touched:
        return []
    new = after(doc, list(edits))
    out = []
    for r in relations(doc):
        if not touched.intersection((r.target, *r.inputs)) or not (old := r.values(doc)):
            continue
        if r.target not in touched and not rounds_to(old[1], old[0].value):
            continue  # 이번 승인과 상관없는 기존 불일치는 마무리에서 막지 않는다
        pair = r.values(new)
        if pair and not rounds_to(pair[1], pair[0].value):
            out.append(_problem(r, pair[1]))
        elif not pair and _single(new, new.get(r.target)):
            out.append(Issue("derived_unknown", f"{r.target}의 {r.kind}을(를) 확인할 입력 값이 사라졌습니다.", r.target, [r.target, *r.inputs]))
    return out


def copies_left(doc: Document, edits: list[Edit]) -> list[Issue]:
    """바뀐 표 값이 뜻과 단위가 같은 글에 옛값으로 남았는가. 근거가 겹치는 사본은 단정하지 않는다."""
    if not edits:
        return []
    new = after(doc, edits)
    all_rows = [(r, old, now) for r in relations(doc) if (old := r.values(doc)) and (now := r.values(new))]
    changed = {r for r, old, now in all_rows if old[0].value != now[0].value and rounds_to(now[1], now[0].value)}
    if not changed:
        return []
    out = {}
    for b in new.blocks:
        if b.table or b.kind not in ("para", "footnote", "header"):
            continue
        for n in block_numbers(new, b):
            if n.role != "value" or quoted(b.text, n.start, n.end):
                continue
            matches = [r for r, old, _ in all_rows if n.value == old[0].value and _copied(r, _sentence(b.text, n.start), n)]
            candidates = [r for r in matches if r in changed]
            if not candidates:
                continue
            r = candidates[0]
            quote = _sentence(b.text, n.start)
            explicit = len(matches) == 1 and _named_copy(doc, r, quote, all_rows)
            msg = f"표에서 다시 계산한 {r.kind}의 옛값이 남아 있습니다." if explicit else f"표에서 다시 계산한 {r.kind}과 같은 값을 쓴 곳인지 확인해 주세요."
            issue = Issue("derived_copy" if explicit else "possible_copy", msg, b.id, list(dict.fromkeys(i for m in candidates for i in (m.target, *m.inputs))))
            if b.id not in out or explicit:
                out[b.id] = issue
    return list(out.values())


def _named_copy(doc: Document, r: Relation, quote: str, rows: list[tuple]) -> bool:
    if re.search(r"표(?:\s*\d+)?(?:에서|의|를\s*기준|와\s*같|에\s*따르)", quote):
        return True
    if r.kind != "증감률" or not re.search(r"전년\s*(?:대비|보다)", quote):
        return False
    label = r.label.split("(", 1)[0].strip()
    if not _has_label(quote, label) or sum(x.kind == r.kind and x.label == r.label for x, _, _ in rows) != 1:
        return False
    cell = doc.get(r.target)
    year = cells(doc, cell.table).get((cell.row, 1)) if cell else None
    years = set(re.findall(r"\b\d{4}\b", quote))
    return not years or (year is not None and years == {year.text.strip()})
