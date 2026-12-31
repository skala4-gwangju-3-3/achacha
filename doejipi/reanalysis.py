"""분석한 사람만 바꾸고 평균과 검정값은 옛값으로 두는 수정을 막는다."""

from __future__ import annotations

import ast
import re
from decimal import Decimal

from .context import Context, _sentence, _span, _spot_text, _stem, _touches, apply_text
from .find import (
    CASES,
    PERSON,
    Number,
    block_numbers,
    family,
    has_statistics,
    is_whole_share,
    numbers,
    person_counts,
    table_totals,
    total_typos,
)
from .schema import (
    PROFESSOR,
    RETURNED,
    Block,
    Change,
    Document,
    Edit,
    Issue,
    Source,
    Spot,
    Submission,
)
from .sources import _new_numbers, evaluate

# --- 분석을 다시 해야 하는 인원 변경 ---


_ITEMS = re.compile(r"\s?[건개](?:의)?\s?(?:문항|항목|질문|요인|변수|집단|기관|학교|대학)")
_NOT_ANALYSED = re.compile(r"배포|배부|회수|발송|모집|접수|신청|재학|전교생|정원|면담|인터뷰")
_SAMPLE_BEFORE = re.compile(r"(?:제외한|제외하고|제외하면|제외하여|뺀|빼고|빼면|분석\s?(?:인원|대상|자료))[^.\d]{0,12}$")
_SAMPLE_AFTER = re.compile(r"\s?[명부인건개][을를의이가]?\s?(?:(?:응답|자료)[을를]\s?(?:사용|활용)|(?:(?:응답|자료)[을를]?\s?)?(?:최종\s?)?(?:분석|대상|표본))")
_SAMPLE = re.compile(r"분석|표본|유효|최종|총|전체|응답|자료|참여자|대상자")
_DROPPING = re.compile(r"(?:명|건|사람|학년|학생|응답|자료|데이터|표본|이용자|참여자|집단)[^.\n]{0,15}(?:빼|제외[하해]|제거|걸러|추가[하해]|포함[하해]|합[치쳐])")  # 분석한 사람을 바꾸라는 의견
_EXCLUDED = re.compile(r"제외|뺀|빼고|뺐|걸러")
_SAY_SO = re.compile(r"(?:제외|뺐)[^.\n]{0,8}(?:다는|다고|음을|것을|사실)")  # 이미 한 일을 적으라는 의견


_BOUND = re.compile(r"\s?(?:명|인|부|건|개|곳)?\s?(?:미만|이하|이상|초과|내외|안팎)")


def _counts(text: str, n: Number) -> bool:
    return n.role == "value" and (family(n.unit) == PERSON or (n.unit in (*CASES, "개") and not _ITEMS.match(text, n.end)))


def analysed_places(doc: Document) -> list[tuple[Block, Number]]:
    """'분석'이라는 말에 가장 가까운 인원이 적힌 자리."""
    out = []
    for b in doc.blocks:
        for s in re.finditer(r"[^.\n]*분석[^.\n]*", b.text):
            at = s.start() + s.group().index("분석")
            near = [n for n in numbers(b.text) if _counts(b.text, n) and s.start() <= n.start < s.end()]
            if near:
                out.append((b, min(near, key=lambda n: abs(n.start - at))))
    return out


def _analysed_in_text(doc: Document) -> set[Decimal]:
    """통계표가 없는 원고에서 분석한 인원."""
    return {n.value for _, n in analysed_places(doc)}


def _recounted(ctx: Context) -> set[Decimal]:
    """학생이 분석을 다시 하고 자리마다 알려 준 새 값. 글로 적은 인원은 여기에 들지 않는다."""
    return {new for _, new in _recounts(ctx)}


def _recounts(ctx: Context) -> set[tuple[Decimal | None, Decimal]]:
    """다시 계산한 값마다 (원고의 옛값, 새 값)."""
    out: set[tuple[Decimal | None, Decimal]] = set()
    for spot, new in (v for a in ctx.answers for v in a.values):
        old = next((n.value for n in numbers(_spot_text(ctx.doc, spot))), None)
        out |= {(old, n.value) for n in numbers(new)}
    return out


def _constants(node: ast.AST) -> set[Decimal]:
    return {Decimal(str(x.value)) for x in ast.walk(node) if isinstance(x, ast.Constant)}


def _resamples(ctx: Context, sources: list[Source], people: set[Decimal]) -> bool:
    """분석한 사람에서 원고에 없던 사람을 빼거나 더한 계산인가. (59-5)/(118-5)처럼 식 안에 숨어 있어도 찾는다.

    118명에서 원고에 있는 여성 59명을 빼 남성을 구하는 것은 분석한 사람을 바꾸지 않는다.
    """
    calcs = [c for s in sources if s.kind == "calc" and (c := ctx.calcs.get(s.ref))]
    if not calcs:
        return False
    dropping = _DROPPING.search(ctx.stated) is not None
    known, settled = set(person_counts(ctx.seen)), _recounted(ctx)
    outside = {n.value for n in ctx.given_numbers if n.role == "value"} - known
    for c in calcs:
        if _resamples(ctx, c.inputs, people):
            return True
        for node in ast.walk(ast.parse(c.expression, mode="eval")):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, (ast.Add, ast.Sub)) or evaluate(node) in settled:
                continue
            left, right = _constants(node.left), _constants(node.right)
            if any(a & people and (b & outside or dropping) for a, b in ((left, right), (right, left))):
                return True
    return False


def _target_words(text: str) -> set[str]:
    return {_stem(w) if re.match(r"[가-힣]", w) else re.sub(r"\s", "", w) for w in re.findall(r"\d+\s?학년|\d+|[가-힣]{2,}", text)}


_SHARE_ASIDE = re.compile(r"[(（]\s*(?:전체|총|모집|인원|의|중|가운데|약|\s)*\d+(?:\.\d+)?\s?(?:%|퍼센트)\s*[)）]")  # 뺀 수에 덧붙인 비율. "(6.7%)"
_STOP = re.compile(r"(?<!\d)\.|\.(?!\d)|\n|(?<=[며고])(?:\s?\([^()]*\))?,\s")  # 앞 마디의 말은 뺀 대상이 아니다. 소수점은 문장의 끝이 아니다


def _excluded_targets(text: str) -> list[set[str]]:
    """"4학년은 제외하고"처럼 뺐다고 적은 곳마다, 무엇을 뺐는지 나타내는 바로 앞의 낱말들."""
    out, text = [], _SHARE_ASIDE.sub("", text)
    for m in _EXCLUDED.finditer(text):
        before = _STOP.split(text[: m.start()])[-1]
        for n in reversed(numbers(before)):  # "다섯 명"은 대상이 아니라 수다. "5명"과 똑같이 본다
            if not n.text[0].isdigit():
                before = f"{before[: n.start]}{n.value}{before[n.end :].lstrip()}"
        words = re.findall(r"\d+\s?학년|(?<![\d가-힣])[가-힣]{2,}", before) or re.findall(r"\d+", before)  # 무엇을 뺐는지 적혀 있으면 몇 개인지는 출처 검사가 본다
        out.append({_stem(w) if re.match(r"[가-힣]", w) else re.sub(r"\s", "", w) for w in words[-3:]})
    return out


def _new_exclusion(ctx: Context, old: str, new: str) -> bool:
    """원고에 없던 대상을 분석에서 뺐다고 새로 적었는가."""
    before = _excluded_targets(old)
    added = [t for t in _excluded_targets(new) if t not in before]
    if not added or _SAY_SO.search(ctx.stated):
        return False
    known = {w for b in ctx.seen.blocks for s in re.split(r"(?<=[가-힣])\.\s?|\n", b.text) if _EXCLUDED.search(s) for w in _target_words(s)}
    if _recounts(ctx):  # 다시 분석을 마쳤으면, 의견과 답에 적힌 대상은 뺐다고 적을 수 있다
        known |= _target_words(ctx.given)
    return any(not t <= known for t in added)


_REANALYSE = re.compile(r"(?:다시|새로)\s?(?:분석|검정)|재(?:분석|검정)|(?:분석|검정)[을를]?\s?(?:다시|새로)")
_RECOMPUTE = re.compile(r"(?:다시|새로)\s?계산|재계산")
_NEEDLESS = re.compile(r"[^.\n]{0,14}(?:필요[가는]?\s?없|않|아니|아닙)|한\s|했|하였|하니|해\s?보니")  # 할 필요가 없거나 이미 한 것


def _asked_again(pattern: re.Pattern[str], text: str) -> bool:
    return any(not _NEEDLESS.match(text, m.end()) for m in pattern.finditer(text))


def says_again(text: str) -> bool:
    """다시 분석하거나 계산하라는 말이 있는가. "다시 분석할 필요는 없습니다"는 아니다."""
    return _asked_again(_REANALYSE, text) or _asked_again(_RECOMPUTE, text)


def _not_done(ctx: Context, edits: list[Edit]) -> bool:
    """다시 분석하라는 의견인데 새 값을 받지 않고 글만 고쳤는가. 원고의 값으로 계산해 고친 것은 괜찮다."""
    if any(a.values or a.by == PROFESSOR or a.by != RETURNED and numbers(a.text) for a in ctx.answers):
        return False
    computed = any(s.kind in ("calc", "block") for e in edits for s in e.sources)
    return _asked_again(_REANALYSE, ctx.opinion.text) or not computed and _asked_again(_RECOMPUTE, ctx.opinion.text)


_HELPERS = re.compile(r"의견|자문|검토|감수|도움|조언|점검|진행|보조")  # 분석한 사람이 아니라 연구를 도운 사람을 말하는 문장


def _apart_from_analysis(text: str, old: Number, people: set[Decimal]) -> bool:
    """그 인원이 분석과 상관없는 사람 수인가. 표에 있거나 분석한 자료를 말하는 문장이면 아니다."""
    around = _sentence(text, old.start)
    return old.value not in people and _HELPERS.search(around) is not None and not _SAMPLE.search(around)


def reanalysis_issue(ctx: Context, edits: list[Edit]) -> Issue | None:
    """인원만 바꾸고 평균과 검정값은 옛 인원 그대로 남는 문서를 막는다."""
    doc = ctx.doc
    if not has_statistics(doc):
        return None
    if _not_done(ctx, edits):
        return _reanalysis("다시 분석하라는 의견인데 다시 분석한 값을 받지 않았습니다", edits[0].block_id if edits else "")
    recounts = _recounts(ctx)
    known = person_counts(ctx.seen)
    analysed: set[Decimal] = set()
    for t in {b.table for b in doc.blocks if b.table}:
        analysed |= table_totals(doc, t)
    # 다른 의견에서 이미 다시 분석해 표의 인원이 바뀌었으면, 그 인원으로 맞추는 것은 막지 않는다
    moved = {n for t in {b.table for b in doc.blocks if b.table} for n in table_totals(ctx.seen, t)} - analysed if ctx.moved else set()
    top = max(analysed, default=Decimal(0))
    base = analysed or _analysed_in_text(doc)
    people = base | {n.value for b in doc.blocks if b.table for n in block_numbers(doc, b) if family(n.unit) == PERSON}
    typos = total_typos(doc)
    given = {n.value for n in ctx.given_numbers}
    dropping = _DROPPING.search(ctx.stated) is not None
    by: dict[str, list[Edit]] = {}
    for e in edits:
        by.setdefault(e.block_id, []).append(e)
    for block_id, group in by.items():
        b = doc.get(block_id)
        assert b is not None
        new_text = apply_text(b.text, group)
        if _new_exclusion(ctx, b.text, new_text):
            return _reanalysis("원고에 없던 대상을 분석에서 뺐다고 적었습니다", block_id)
        # 표 칸의 "5명 미만"은 센 인원이 아니라 가려 둔 자리다. 합계에서 빼어 채워도 분석한 사람은 그대로다
        olds = [n for n in block_numbers(doc, b) if _counts(b.text, n) and not (b.table and _BOUND.match(b.text, n.end)) and any(_touches(e, n.start, n.end) for e in group)]
        for n, e in _new_numbers(b, doc, group):
            old = next((o for o in olds if _touches(e, o.start, o.end)), None)
            if any(new == n.value for _, new in recounts):
                # 받은 새 값은 그 값이 있던 인원에만 쓴다. 표에 없는 틀린 인원을 함께 바로잡는 것은 막지 않는다
                if _counts(new_text, n) and old and old.value in analysed and (old.value, n.value) not in recounts:
                    return _reanalysis(f"받은 새 값 {n.text}은(는) {old.text}이 아니라 다른 자리의 값입니다", block_id)
                continue
            if n.value in given and old and any(was == old.value and any(x.value == new for x in numbers(e.new)) for was, new in recounts):
                continue  # 분석 인원은 같은 수정에서 받은 새 값으로 바뀌었고, 이 수는 의견에 적힌 뺀 인원이다
            if n.value in moved and _counts(new_text, n):
                continue
            if _resamples(ctx, e.sources, people):
                return _reanalysis(f"{n.text}은(는) 분석한 사람을 바꾸어 계산한 값입니다", block_id)
            if not _counts(new_text, n):
                continue
            used = {m.value for s in e.sources if s.kind == "calc" and s.ref in ctx.calcs for m in numbers(ctx.calcs[s.ref].expression)}
            made = {ctx.calcs[s.ref].result for s in e.sources if s.kind == "calc" and s.ref in ctx.calcs}
            why = ""
            if old is None:  # 옛 인원은 두고 "이 가운데 5명을 뺀 113명"을 끼워 넣은 경우
                if n.value in known or recounts and n.value in given:  # 다시 분석을 마쳤으면 의견과 답에 적힌 인원도 아는 인원이다
                    continue
                around = _sentence(new_text, n.start)
                if n.value in made and used & base and (_SAMPLE_BEFORE.search(new_text[: n.start]) or _SAMPLE_AFTER.match(new_text, n.end)):
                    why = f"{n.text}은(는) 분석한 인원에서 새로 계산한 인원입니다"
                elif n.value in given and n.value not in made and not _NOT_ANALYSED.search(around) and (dropping or _SAMPLE.search(around)):
                    why = f"{n.text}은(는) 원고에 인원으로 적힌 적이 없는 값입니다"
            elif (old.value, n.value) in typos or (family(old.unit) != PERSON and old.value not in analysed):
                continue  # 합계를 잘못 더한 것이거나, 사람 수가 아니다
            elif old.value in analysed and not (family(old.unit) != PERSON and n.value in analysed):
                why = f"{old.text}은(는) 통계표를 계산한 인원입니다"
            elif not used and n.value in given and (recounts or _apart_from_analysis(b.text, old, people)):
                continue
            elif n.value not in known and (used or b.table or old.value * 2 >= top):
                around = b.text[max(0, old.start - 12) : old.end + 12]
                if not used and n.value in given and _NOT_ANALYSED.search(around) and "분석" not in around:
                    continue  # 교수님이 바로잡아 준 배포 부수나 전체 학생 수
                why = f"{n.text}은(는) 원고에 인원으로 적힌 적이 없는 값입니다"
            if why:
                return _reanalysis(why, block_id)
    return None


def _reanalysis(why: str, block_id: str) -> Issue:
    return Issue(
        "reanalysis",
        f"{why}. 분석한 인원이나 기준이 바뀌면 평균과 검정값도 다시 계산해야 하는데 원자료가 없습니다. "
        "글만 바꾸지 말고 decision을 student로 내고, 무엇을 다시 분석해야 하는지 todos에 적으세요.",
        block_id,
    )


def _unsettled(ctx: Context, sub: Submission) -> list[Spot]:
    """분석한 인원을 새 값으로 바꾸면서, 함께 바뀌는데 고치지도 남기지도 않은 통계값의 자리."""
    from .links import analysis  # links가 이 모듈을 쓰므로 여기서 부른다

    new = _recounted(ctx)
    changes = [Change("분석 인원", f"{n.value}명", f"{x.value}명", is_count=True) for e in sub.edits if (b := ctx.doc.get(e.block_id)) for n in block_numbers(ctx.doc, b) if _counts(b.text, n) and _touches(e, n.start, n.end) for x in numbers(e.new) if x.value in new]
    if not changes or not has_statistics(ctx.doc):
        return []
    settled = [_span(i) for i in (*(a.spot_id for a in sub.spots), *(k for a in ctx.answers for k in a.kept))]
    out = []
    for b, n in analysis(ctx.doc, changes):
        if is_whole_share(ctx.doc, b, n):
            continue
        done = any(e.block_id == b.id and _touches(e, n.start, n.end) for e in (*sub.edits, *ctx.moved))
        if b.editable and not done and not any(i == b.id and s < n.end and n.start < e for i, s, e in settled):
            out.append(Spot(f"{b.id}:{n.start}-{n.end}", b.id, n.start, n.end, n.text, "statistic"))
    return out
