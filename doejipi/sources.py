"""새로 쓴 숫자의 출처를 확인한다. 값만이 아니라 단위, 통계의 이름, 계산이 잰 것까지 맞아야 한다."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from .context import Calculation, Context, _stem, _touches, apply_text
from .find import (
    CASES,
    PERSON,
    TESTS,
    Number,
    _memo,
    block_numbers,
    caption_of,
    cells,
    compatible,
    family,
    is_entry,
    numbers,
    rounds_to,
)
from .schema import Block, Document, Edit, Source

# --- 숫자의 출처 ---


def _reach(text: str, n: Number) -> tuple[int, int]:
    """숫자의 뜻을 정하는 부등호와 단위까지 넓힌 자리."""
    left = re.search(r"[<>≤≥=]\s*$", text[: n.start])
    end = n.end
    if n.unit and (m := re.match(r"\s?(?:여\s?)?" + re.escape(n.unit), text[end:])):
        end += m.end()
    if n.op and (m := re.match(r"\s?(?:을|를|이|의)?\s?(?:이상|이하|미만|초과)", text[end:])):
        end += m.end()
    return (left.start() if left else n.start), end


def _new_numbers(old_block: Block, doc: Document, edits: list[Edit]) -> list[tuple[Number, Edit]]:
    """고친 뒤 새로 생긴 숫자. 표기만 바뀐 것(두 명 → 2명, 3.845 → 3.85)은 빼고, 부등호나 단위가 바뀐 것은 넣는다."""
    known, key = _memo(doc).setdefault("new", {}), (old_block.id, *((e.start, e.end, e.new) for e in edits))
    if key not in known:  # 검사마다 다시 묻는다
        known[key] = [(n, edits.index(e)) for n, e in _find_new(old_block, doc, edits)]
    return [(n, edits[i]) for n, i in known[key]]


def _find_new(old_block: Block, doc: Document, edits: list[Edit]) -> list[tuple[Number, Edit]]:
    new_block = replace(old_block, text=apply_text(old_block.text, edits))
    before = [(n, *_reach(old_block.text, n)) for n in block_numbers(doc, old_block)]
    shifted, delta = [], 0
    for e in sorted(edits, key=lambda e: e.start):
        shifted.append((e.start + delta, e.start + delta + len(e.new), e))
        delta += len(e.new) - (e.end - e.start)
    out = []
    for n in block_numbers(doc, new_block):
        a, b = _reach(new_block.text, n)
        owner = next((e for s, z, e in shifted if (a < z and s < b) or (s == z and a < s < b)), None)
        if owner is None:
            continue
        kept = all(n.end <= s or z <= n.start for s, z, _ in shifted)
        if kept and not n.text[0].isdigit() and not any(m.text == n.text and _touches(owner, s, z) for m, s, z in before):
            continue  # 있던 낱말이 뒤에 단위가 붙어 숫자로 읽힌 것. "두 불편"과 "두 가지 불편"
        if n.role != "date" and any(m.value == n.value and m.role == n.role and m.op == n.op and compatible(m.unit, n.unit) for m, s, z in before if s <= owner.end and owner.start <= z):
            continue
        if n.value % 1 and any(m.role == n.role and m.op == n.op and compatible(m.unit, n.unit) and rounds_to(m.value, n.value) for m, s, z in before if _touches(owner, s, z)):
            continue  # 소수 자릿수만 줄인 것
        out.append((n, owner))
    return out


_SHARES = {"", "정확도", "정밀도", "재현율"}  # 퍼센트로도 소수로도 적는 값. 평균이나 표준편차는 아니다


def _is_share(n: Number) -> bool:
    return n.unit in (None, "통계") and n.name in _SHARES and 0 < n.value < 1 and not n.spoken


def _same_share(m: Number, n: Number) -> bool:
    """87.5%와 0.875처럼 백분율과 소수로 적은 같은 값인가."""
    if family(m.unit) == "%" and _is_share(n):
        same = rounds_to(m.value / 100, n.value)
    else:
        same = _is_share(m) and family(n.unit) == "%" and rounds_to(m.value * 100, n.value)
    return same and m.role == n.role == "value" and m.op == n.op


def _backs(m: Number, n: Number) -> bool:
    """출처의 숫자 m이 새로 쓴 숫자 n을 뒷받침하는가. 값, 단위, 부등호의 방향, 통계의 이름이 모두 맞아야 한다."""
    if m.role != n.role and not (n.unit == m.unit == "장" and {m.role, n.role} == {"ref", "value"}):  # "12장"은 장 번호로도 장수로도 읽힌다
        return False
    if _same_share(m, n):
        return True
    if not compatible(m.unit, n.unit) or (m.name and n.name and m.name != n.name) or (n.name in TESTS and m.unit not in (None, "통계")):
        return False
    if m.spoken or n.spoken:
        near = n.op in (">", "≥") and n.value <= m.value or n.op in ("<", "≤") and n.value >= m.value
        return near or abs(m.value - n.value) <= Decimal("0.5")
    way = {"<": -1, "≤": -1, ">": 1, "≥": 1}
    if m.op and not n.op and n.name == "p":  # p<.05를 p=.05로 적은 것
        return False
    return m.value == n.value and way.get(m.op, 0) * way.get(n.op, 0) >= 0


_RESPONSE = re.compile(r"(?:응답|설문|표본|참여자|응답자|대상자)(?!\s?(?:시간|속도|지연))")  # 한 사람이 하나씩 내는 것이라 "118명"을 "118건"으로도 적는다
_PARTICLE = re.compile(r"(?:은|는|이|가|을|를|의|에|로|와|과|도|만|이다|이며|이고|였|이었)(?![가-힣])|(?:이었|였|입니|이[며고다])")
_COUNT_HEAD = re.compile(r"수\s*(?:\(|$)|빈도|횟수|인원|합계|^\s*[Nn]\s*$")


def _near(text: str, n: Number) -> str:
    return text[max(0, n.start - 16) : n.end + 10]


def same_kind(m: Number, there: str, n: Number, here: str) -> bool:
    """같은 것을 센 수인가. there와 here는 두 숫자가 적힌 글이고, 모르면 비워 둔다."""
    kinds = {family(m.unit), family(n.unit)}
    if kinds == {PERSON, "건"}:  # 기록 40건은 40명이 아니다
        case, text = (m, there) if m.unit == "건" else (n, here)
        return not text or _RESPONSE.search(_near(text, case)) is not None
    if m.unit is None and n.unit in {PERSON, *_COUNTED} and there:
        after = there[m.end :]
        return not re.match(r"[가-힣]", after) or _PARTICLE.match(after) is not None  # "18대"의 18은 18명이 아니다
    return True


def cell_counts(doc: Document, b: Block, m: Number, n: Number, here: str) -> bool:
    """단위가 없는 표 칸의 값이 새로 쓴 "31개"의 출처가 될 수 있는가. 머리글이 수를 세는 열이거나 글이 그 줄이나 열을 말해야 한다."""
    if not b.table or m.unit is not None or n.unit not in _COUNTED - set(CASES) or not here:
        return True
    around, cap = cells(doc, b.table), caption_of(doc, b.table)
    head, side = (around[at].text if at in around else "" for at in ((1, b.col), (b.row, 1)))
    if not head.strip() or _COUNT_HEAD.search(head):
        return True
    words = {_stem(w) for t in (head, side, cap.text if cap else "") for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}", t)}
    return any(_stem(w) in words for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}", here[max(0, n.start - 40) : n.end + 20]))


def _block_backs(doc: Document, b: Block, m: Number, n: Number, here: str = "") -> bool:
    if not same_kind(m, "" if b.table else b.text, n, here) or not cell_counts(doc, b, m, n, here):
        return False
    return _backs(m, n) and not (family(n.unit) == PERSON and m.unit is None and not b.table)  # 사람 수의 출처는 사람 수여야 한다


def source_problem(ctx: Context, n: Number, sources: list[Source], at: Block | None = None, any_unit: bool = False, text: str = "") -> str | None:
    """숫자 하나의 출처가 맞으면 None, 아니면 이유. at은 그 숫자를 쓴 자리, any_unit은 계산식처럼 단위 없이 쓴 숫자, text는 그 숫자가 적힌 새 글이다."""
    doc, listed = ctx.seen, at is not None and is_entry(at)
    # 표 밖에 단위 없이 쓴 정수는 "4학년"의 4나 "15쪽"의 15를 옮긴 것일 수 있다
    bare = not any_unit and n.unit in (None, "통계") and n.value % 1 == 0 and not (at and (at.table or at.kind == "heading"))
    same = {None} if n.unit is None else {None, "통계", "점"}  # "평균은 4"의 출처는 "4점"일 수 있다

    def fits(m: Number) -> bool:
        return any_unit and m.value == n.value and m.role == n.role or _backs(m, n) and not (bare and m.unit not in same)

    if any(fits(m) and (any_unit or same_kind(m, ctx.stated, n, text)) for m in ctx.given_numbers):
        return None
    tried = []
    for s in sources:
        if s.kind == "calc":
            c = ctx.calcs.get(s.ref)
            stale = c is not None and _stale(ctx, c)
            if c and not stale and _calc_backs(ctx, c, n, any_unit, text):
                return None
            tried.append(f"{s.ref}은(는) 다른 의견에서 이미 바뀐 옛값으로 계산함. 새 값으로 다시 계산하세요" if stale else f"{s.ref}의 결과와 다름" if c else f"{s.ref}라는 계산이 없음")
        elif s.kind == "block":
            b = doc.get(s.ref)
            backing = [m for m in block_numbers(doc, b) if fits(m) and (any_unit or _block_backs(doc, b, m, n, text))] if b else []
            if b is None:
                tried.append(f"{s.ref}라는 자리가 없음")
            elif is_entry(b) and not listed:
                tried.append(f"{s.ref}은(는) 참고문헌이라 값의 출처가 아님")
            elif backing:
                return None
            elif ctx.moved and any(fits(m) for m in block_numbers(ctx.visible, ctx.visible.get(b.id) or b)):
                tried.append(f"{s.ref}의 {n.text}은(는) 다른 의견에서 이미 바뀐 옛값임. 바뀐 뒤의 글: 「{b.text[:120]}」")
            else:
                tried.append(f"{s.ref}에 {n.text}이(가) 없음")
        else:
            tried.append("받은 답에 그 값이 없음" if s.kind == "answer" else "피드백에 그 값이 없음")
    where = [b.id for b in doc.blocks if (listed or not is_entry(b)) and any(_block_backs(doc, b, m, n, text) for m in block_numbers(doc, b))]
    hint = f" 원고에서 이 값이 나오는 자리: {', '.join(where[:6])}." if where else " 원고, 피드백, 계산 어디에도 없는 값입니다."
    return ("; ".join(tried) + "." if tried else "출처를 적지 않았습니다.") + hint


def _stale(ctx: Context, c: Calculation) -> bool:
    """계산에 넣은 값이 다른 의견의 수정으로 원고에서 사라졌는가."""
    if not ctx.moved:
        return False
    for s in c.inputs:
        if s.kind == "calc" and s.ref in ctx.calcs and _stale(ctx, ctx.calcs[s.ref]):
            return True
        old, new = ctx.visible.get(s.ref), ctx.seen.get(s.ref)
        if s.kind == "block" and old and new and old.text != new.text:
            left = {abs(m.value) for m in block_numbers(ctx.seen, new)}
            if any(abs(m.value) not in left for m in numbers(s.value)):
                return True
    return False


_PAIR = re.compile(r"(?<![\d.:])(\d+(?:\.\d+)?)\s?(?::|대)\s?(\d+(?:\.\d+)?)(?![\d:])")


def ratio_backed(ctx: Context, text: str, n: Number, sources: list[Source]) -> bool:
    """"8:2"가 출처로 든 두 값(80.0과 20.0)의 비와 같은가."""
    pair = next((m for m in _PAIR.finditer(text) if m.start() <= n.start < m.end()), None)
    if pair is None or not Decimal(pair[2]):
        return False
    given = [m for s in sources if s.kind == "block" and (b := ctx.seen.get(s.ref)) and not is_entry(b) for m in block_numbers(ctx.seen, b) if m.role == "value" and any(m.value == x.value for x in numbers(s.value))]
    return any(y.value and family(x.unit) == family(y.unit) and x.value * Decimal(pair[2]) == y.value * Decimal(pair[1]) for x in given for y in given if x is not y)


# --- 계산 ---


def evaluate(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -evaluate(node.operand)
    if isinstance(node, ast.BinOp):
        a, b = evaluate(node.left), evaluate(node.right)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.Div):
            return a / b
    raise ValueError("허용하지 않는 식")


class CalcProblem(ValueError):
    """값은 나오지만 뜻이 없는 식."""


@dataclass(frozen=True)
class Measure:
    """계산 결과가 무엇을 잰 값인가. 퍼센트는 비율에 100을 곱한 것(hundreds=1)으로 본다."""

    unit: str | None  # "명", "분", "통계" ... | "비율" | "?"(출처에 단위가 없음) | None(곱하거나 나누어 알 수 없음)
    hundreds: int = 0
    plain: Decimal | None = None  # 출처 없이 쓴 1, 100, 60


_RATIO = "비율"
_COUNT = "센 수"  # count로 원고의 자리를 센 것. 평균이나 비율, 시간의 출처가 되지 못한다
_COUNTED = {*CASES, "개", "가지", "문항", "집단", "그룹", "종류", "단계", "편", "곳", "팀", "개교", "번", "회", "차례"}
_BIGGER = {("ms", 1000): "초", ("초", 60): "분", ("초", 3600): "시간", ("분", 60): "시간", ("시간", 24): "일", ("일", 7): "주", ("개월", 12): "년", ("cm", 100): "m", ("mm", 10): "cm", **{(m + u, 1000): u for m, u in ("mA", "mV", "mW", "mg", "mL", "mm")}, ("Hz", 1000): "kHz", ("W", 1000): "kW", ("g", 1000): "kg", ("m", 1000): "km", ("MB", 1000): "GB", ("MB", 1024): "GB"}
_SMALLER = {(big, by): small for (small, by), big in _BIGGER.items()}
_FREEDOM = "자유도"
CONSTANTS = {Decimal(1), Decimal(2), Decimal(100), *(Decimal(by) for _, by in _BIGGER)}
_MEANINGLESS = "출처 없이 쓸 수 있는 수는 비율을 퍼센트로 바꾸는 100, 전체에서 빼는 1과 100, 자유도의 1과 2(n-1, n1+n2-2), 단위를 바꾸는 60이나 1000뿐입니다. 원고, 의견, 답에 있는 값으로 계산하세요."


def _inputs_for(ctx: Context, inputs: list[Source], v: Decimal) -> set[Measure]:
    """식에 쓴 숫자 하나가 출처에서 무엇을 잰 값이었나."""
    out = set()
    for s in inputs:
        if not any(abs(m.value) == abs(v) for m in numbers(s.value)):
            continue
        b, c = ctx.seen.get(s.ref), ctx.calcs.get(s.ref)
        if s.kind == "calc" and c:
            out.add(_measured(ctx, c))
            continue
        found = (block_numbers(ctx.seen, b) if b else []) if s.kind == "block" else ctx.given_numbers
        for m in found:
            if abs(m.value) == abs(v) and m.role in ("value", "ref"):
                out.add(Measure(_RATIO, 1) if family(m.unit) == "%" else Measure(_RATIO) if _is_share(m) else Measure(family(m.unit) or "?"))
    return out


def measure(ctx: Context, expression: str, inputs: list[Source]) -> Measure:
    """식의 결과가 무엇을 잰 값인지 구한다. 뜻이 없는 식이면 CalcProblem."""
    tree = ast.parse(expression, mode="eval").body
    free: list[Decimal] = []

    def look(node: ast.AST) -> Measure:
        if isinstance(node, ast.UnaryOp):
            return look(node.operand)
        if isinstance(node, ast.BinOp):
            a, b = look(node.left), look(node.right)
            if isinstance(node.op, ast.Sub) and a.unit == PERSON and b.plain in (1, 2):
                both = isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Add)  # n1+n2
                if b.plain == 1 or both:
                    free.remove(b.plain)
                    return Measure(_FREEDOM)
            return _combine(node.op, a, b)
        v = evaluate(node)
        known = _inputs_for(ctx, inputs, v)
        if not known and v in CONSTANTS:
            free.append(v)
            return Measure(_RATIO, plain=v)
        return next(iter(known)) if len(known) == 1 else Measure("?")

    out = look(tree)
    if out.plain is not None or free.count(Decimal(1)) > 1 or free.count(Decimal(100)) > 2:
        raise CalcProblem(_MEANINGLESS)
    if out.unit is not None and out.hundreds not in ((0, 1) if out.unit == _RATIO else (0,)):
        raise CalcProblem(_MEANINGLESS)
    return out


def _alike(a: str | None, b: str | None) -> bool:
    if a is None or b is None or "?" in (a, b):
        return True
    if _COUNT in (a, b):
        return {a, b} <= {_COUNT, PERSON, *_COUNTED}
    return a == b if a in (_RATIO, _FREEDOM) or b in (_RATIO, _FREEDOM) else compatible(a, b)


def _combine(op: ast.operator, a: Measure, b: Measure) -> Measure:
    if a.plain is not None and b.plain is not None:
        raise CalcProblem(_MEANINGLESS)
    if a.plain is not None or b.plain is not None:
        x, by = (b, a.plain) if a.plain is not None else (a, b.plain)
        assert by is not None
        if isinstance(op, ast.Mult):
            if (x.unit, by) in _SMALLER:
                return Measure(_SMALLER[x.unit, by])  # type: ignore[index]
            if by == 100:
                return Measure(x.unit, x.hundreds + 1)
        elif isinstance(op, ast.Div) and b.plain is not None:
            if (x.unit, by) in _BIGGER:
                return Measure(_BIGGER[x.unit, by])  # type: ignore[index]
            if by == 100:
                return Measure(x.unit, x.hundreds - 1)
        elif isinstance(op, ast.Sub) and x.unit in (_RATIO, None) and by == (100 if x.hundreds else 1):  # 1 - 비율, 비율 - 1, 100 - 퍼센트
            return x
        raise CalcProblem(_MEANINGLESS)
    if isinstance(op, (ast.Add, ast.Sub)):
        if not _alike(a.unit, b.unit) or (a.hundreds != b.hundreds and None not in (a.unit, b.unit) and "?" not in (a.unit, b.unit)):
            raise CalcProblem("단위가 다른 값을 더하거나 뺐습니다. 같은 것을 센 값끼리만 더하고 빼세요.")
        return b if a.unit in (None, "?") else a
    if isinstance(op, ast.Mult):
        if _RATIO in (a.unit, b.unit):
            return Measure(b.unit if a.unit == _RATIO else a.unit, a.hundreds + b.hundreds)
        return Measure(None)
    if b.unit == _RATIO:
        return Measure(a.unit, a.hundreds - b.hundreds)
    if None in (a.unit, b.unit) or "?" in (a.unit, b.unit) or not _alike(a.unit, b.unit):
        return Measure(None)
    return Measure(_RATIO, a.hundreds - b.hundreds)


def _measured(ctx: Context, c: Calculation) -> Measure:
    if c.id.startswith("count"):  # 원고의 자리를 센 것
        return Measure(_COUNT)
    try:
        return measure(ctx, c.expression, c.inputs)
    except (CalcProblem, SyntaxError):
        return Measure(None)


def _calc_backs(ctx: Context, c: Calculation, n: Number, any_unit: bool = False, text: str = "") -> bool:
    """계산의 결과와 그 결과가 잰 것이 새로 쓴 숫자와 맞는가."""
    got = _measured(ctx, c)
    result = c.result * 100 if n.spoken and got.unit == _RATIO and not got.hundreds else c.result
    if not (abs(result - n.value) <= Decimal("0.5") if n.spoken else rounds_to(result, n.value)):
        return False
    if any_unit or got.unit in (None, "?"):
        return True
    if got.unit == _FREEDOM:
        return n.unit in (None, "통계") and n.name not in TESTS
    if got.unit == _COUNT:
        return n.unit is None or family(n.unit) == PERSON or n.unit in _COUNTED
    if got.unit == _RATIO:
        return n.unit in (None, "통계", "%p") or family(n.unit) == ("%" if got.hundreds or n.spoken else "배")
    if text and {family(got.unit), family(n.unit)} == {PERSON, "건"} and not _RESPONSE.search(_near(text, n)):
        return False
    return compatible(got.unit, n.unit)
