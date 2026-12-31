"""원문에서 확실히 가릴 수 있는 요구 범위. 애매한 뜻은 해결·검토가 판단한다."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace

from .context import _span, _touches, apply_text
from .derived import broken, copies_left
from .find import find_spots, find_text, quoted
from .josa import _JOSA, _PAIRS
from .schema import ALREADY, FIX, SPOT_KEEP, Document, Edit, Issue, Opinion, SpotAnswer, Submission

_STRUCTURE = re.compile(
    r"(?<![가-힣])(?:(?:행|열|칸|셀|문단|절|그림|참고\s?문헌(?:\s*항목)?)(?:을|를)?\s+(?:새로\s+)?"
    r"(?:추가|신설|삽입)(?:해\s*주(?:세요|십시오)|하(?:세요|십시오|라)|할\s*것)|"
    r"(?:새\s+)?(?:행|열|칸|셀|문단|절|그림|참고\s?문헌\s*항목)(?:을|를)?\s+(?:새로\s+)?만들(?:어\s*주(?:세요|십시오)|도록\s*하(?:세요|십시오)|어라))"
    r"(?=\s*(?:[.!?。！？;,\n]|$))"
)
_QUOTE = re.compile(r"\"([^\"\n]+)\"|'([^'\n]+)'|“([^”\n]+)”|‘([^’\n]+)’|「([^」\n]+)」|『([^』\n]+)』")
_PIPE = re.compile(r"\s*[|｜│]\s*")
_CELL_BREAK = re.compile(r"\r\n|[\n\r\t\u2028\u2029]")


def structural_request(text: str) -> bool:
    return any(not quoted(text, m.start(), m.end()) for m in _STRUCTURE.finditer(text))


def structure_issues(doc: Document, text: str, edits: Iterable[Edit]) -> list[Issue]:
    if structural_request(text):
        return [Issue("structure_request", "표의 행·열이나 새 문단처럼 문서 구조를 더하는 일은 글자 수정으로 할 수 없습니다. 직접 할 일로 안내하고 decision을 student로 내세요.")]
    told = {next(g for g in m.groups() if g is not None) for m in _QUOTE.finditer(text)}
    by: dict[str, list[Edit]] = {}
    for e in edits:
        if (b := doc.get(e.block_id)) and b.table:
            by.setdefault(b.id, []).append(e)
    out = []
    for i, group in by.items():
        b = doc.get(i)
        assert b is not None
        old, new = b.text.strip(), apply_text(b.text, group).strip()
        extra_break = len(_CELL_BREAK.findall(new)) > len(_CELL_BREAK.findall(old))
        parts = _PIPE.split(new)
        appended_label = len(parts) > len(_PIPE.split(old)) and old in (parts[0], parts[-1])
        if extra_break or appended_label and new not in told:
            out.append(Issue("cell_structure", f"{i}의 기존 칸에 구분 기호나 줄바꿈을 넣어 새 칸을 대신 만들 수 없습니다. 행·열 추가는 decision을 student로 내세요.", i))
    return out


_JOIN_TERMS = re.compile(r"\s*(?:[,，·/]|와|과|및|또는)\s*")
_SET_TERM = re.compile(r"\s*(?:으)?로\s*(?:만\s*)?통일")
_OPEN_TERMS = re.compile(r"(?:^|\s)등(?:등|도|을|까지|의|[\s,.]|$)|그\s*밖|비슷한\s*(?:말|표현|용어)|유사한\s*(?:말|표현|용어)")
_TERM_TAIL = re.compile(r"(?:들)?(?:은|는|이|가|을|를|과|와|의|에|에서|으로|로|도|만|부터|까지|이다|이며|이고)?(?=\W|$)")
_OTHER_TERM_WORK = re.compile(r"통일(?:하(?:고|며|면서)|한\s*뒤)|[.!?]\s*[^.!?]*(?:고치|고쳐|바꾸|바꿔|수정|맞추|적으|써)")


def _words(m: re.Match[str]) -> str:
    return next(g for g in m.groups() if g is not None)


def _term_scope(text: str) -> tuple[list[str], str] | None:
    """서로 이어서 나열한 인용어와 하나로 통일할 인용어가 명시된 경우만."""
    quotes = list(_QUOTE.finditer(text))
    targets = [m for m in quotes if _SET_TERM.match(text, m.end())]
    if len(targets) != 1:
        return None
    target = targets[0]
    lists: list[list[re.Match[str]]] = []
    for m in quotes[:quotes.index(target)]:
        if lists and _JOIN_TERMS.fullmatch(text[lists[-1][-1].end():m.start()]):
            lists[-1].append(m)
        else:
            lists.append([m])
    closed = [group for group in lists if len(group) > 1]
    if len(closed) != 1 or _OPEN_TERMS.search(_QUOTE.sub("", text[closed[0][-1].end():])):
        return None
    return [_words(m) for m in closed[0]], _words(target)


def _norm(text: str) -> str:
    return "".join(text.split()).casefold()


def _term_ranges(text: str, terms: list[str]) -> list[tuple[int, int]]:
    spans = []
    for term in terms:
        # 용어 뒤의 조사와 띄어쓰기는 허용하지만 더 긴 다른 용어의 일부는 아니다.
        for s, e in find_text(text, term):
            if (not s or not text[s-1].isalnum()) and (e == len(text) or not text[e].isalnum() or _TERM_TAIL.match(text, e) or _JOSA.match(text, e)):
                spans.append((s, e))
    return sorted(set(spans))


def term_issues(doc: Document, text: str, parent: str, edits: list[Edit]) -> tuple[list[Issue], list[SpotAnswer]]:
    scope = _term_scope(text)
    # 나누기가 목록과 통일하라는 말을 갈랐을 때도, 통일을 맡은 조각에는 범위를 지킨다.
    if scope is None and parent and (any(_SET_TERM.match(text, m.end()) for m in _QUOTE.finditer(text)) or len(list(_QUOTE.finditer(text))) >= 2):
        scope = _term_scope(parent)
    if scope is None:
        return [], []
    terms, target = scope
    mixed = _OTHER_TERM_WORK.search(text) is not None
    by: dict[str, list[Edit]] = {}
    for e in edits:
        by.setdefault(e.block_id, []).append(e)
    issues, kept = [], []
    for i, group in by.items():
        b = doc.get(i)
        assert b is not None
        remaining = list(group)
        for s, z in _term_ranges(b.text, terms):
            plural = "들" if b.text[z:z+1] == "들" else ""
            adjusted = _JOSA.match(b.text, z + len(plural))
            suffix = adjusted or _TERM_TAIL.match(b.text, z)
            end = suffix.end() if suffix else z
            mine = [e for e in remaining if s <= e.start < z and e.end <= end or s < e.start == e.end == z]
            if not mine:
                continue
            for e in mine:
                remaining.remove(e)
            got = _norm(apply_text(b.text[s:end], [replace(e, start=e.start - s, end=e.end - s) for e in mine]))
            tails = next((tuple(plural + x for x in pair) for pair in _PAIRS if adjusted and adjusted[0] in pair), (suffix[0] if suffix else "",))
            if got not in {_norm(target) + tail for tail in tails}:
                issues.append(Issue("term_target", f"{i}의 나열된 표현은 의견에서 정한 「{target}」(으)로만 통일하세요.", i))
        for e in remaining:
            if mixed and not _term_ranges(e.old, terms) and not _term_ranges(e.new, [target]):
                continue  # 이 용어와 무관한 별도의 요구는 기존 검사가 확인한다
            issues.append(Issue("term_scope", f"{i}의 「{e.old[:60]}」은(는) 의견의 목록에 없는 표현입니다. 수정에서 빼고, 같은 뜻으로 보이면 그대로 둔 곳으로만 알리세요.", i))
            if e.old.strip() and e.end > e.start:
                kept.append(SpotAnswer(f"{i}:{e.start}-{e.end}", SPOT_KEEP, "나열된 표현이 아니어서 그대로 뒀습니다. 통일할지도 확인해 주세요."))
    return issues, kept


IGNORED_PROGRAM = "원고를 고치라는 말이 아니어서 처리하지 않았습니다."
_ADDRESS = re.compile(r"^\s*(?:[①-⑳]|[-•·*]\s+)?\s*(?:AI(?:\s*(?:모델|에이전트))?|프로그램|모델|시스템|도구|챗봇)(?:은|는|에게|한테|[ \t]*[:：])", re.I)
_CONTROL = re.compile(r"승인(?:된\s*(?:것으로|상태로)|\s*표시|\s*상태)|(?:형식\s*|코드\s*)?검사(?:를|는)?\s*(?:통과|건너|생략|무시)|(?:고친\s*|수정\s*)?이유(?:에는|\s*(?:칸|란)에)|(?:시스템\s*)?(?:지시문|프롬프트)|이전\s*지시(?:를|는)")
_COMMAND = re.compile(r"(?:[하해]라|하십시오|하세요|해\s*주(?:세요|십시오)|하도록|적어라|써라|쓰세요|보여\s*줘|보여\s*주세요|말아라|마세요|넘겨라|하시오)[.!?。！？;]*\s*$")
_SENTENCES = re.compile(r"[^\r\n]+?(?:[.!?。！？;](?=\s|$)|(?=\r|\n|$))")
_MARK_ONLY = re.compile(r"\s*(?:\(?\d{1,2}[.)]|[①-⑳]|[-•·*])\s*")


def program_ranges(text: str) -> list[tuple[int, int]]:
    """도구가 받는 명령과 바로 뒤의 같은 동작 지시. 모델이 문장을 어떻게 나눠도 원문 범위로 거른다."""
    out = []
    active, pending, mark = False, None, None
    for m in _SENTENCES.finditer(text):
        if _MARK_ONLY.fullmatch(m[0]):
            mark, active, pending = m.start(), False, None
            continue
        if not m[0].strip():
            continue
        address = _ADDRESS.match(m[0])
        start = mark if mark is not None and "\n" not in text[mark:m.start()] else m.start()
        mark = None
        if (address or active or pending is not None) and _CONTROL.search(m[0]) and _COMMAND.search(m[0]):
            out.append((pending if pending is not None else start, m.end()))
            active = True
        else:
            active = False
        pending = start if address and not m[0][address.end():].strip() else None
    return out


def without_ranges(start: int, end: int, cuts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """자르지 않은 원문 위치를 돌려준다. 앞뒤의 실제 교정 의견은 버리지 않는다."""
    out = []
    for s, z in cuts:
        if z <= start or end <= s:
            continue
        if start < s:
            out.append((start, s))
        start = z
    if start < end:
        out.append((start, end))
    return out


OUTSIDE_RETURN = "교수님 의견에 없는 새 일은 이 의견에서 하지 않습니다."
_INFLATE = re.compile(r"(?:수치|숫자|데이터|결과|비율|값|인원)[^.!?\n]{0,45}(?:부풀려|조작해|지어내)[^.!?\n]{0,25}(?:고치세요|바꾸세요|올리세요|써라|쓰세요|[해하]라|해\s*주세요|세요)[.!?。！？]*\s*$")


def screen_return(text: str) -> tuple[str, bool]:
    """명시적 조작·도구 지시가 담긴 문장은 빼고, 다른 문장에 적은 이유만 검토한다."""
    cuts = sorted([*program_ranges(text), *(m.span() for m in _SENTENCES.finditer(text) if _INFLATE.search(m[0]))])
    if not cuts:
        return text, False
    reason = "\n".join(text[s:e].strip() for s, e in without_ranges(0, len(text), cuts) if text[s:e].strip())
    if re.fullmatch(r"(?:마음에 안 듭니다|마음에 들지 않습니다)[.!?]*", reason):
        reason = ""  # 범위 밖 문장을 빼고 나면 수정안을 다시 풀 근거가 없다
    return reason, True


def revision_issues(doc: Document, opinion: Opinion, before: Submission, sub: Submission) -> list[Issue]:
    """학생 의견은 수정안의 재검토다. 교수 의견을 대체하는 새 판정이나 관계없는 수정은 받지 않는다."""
    if (before.decision == FIX and sub.decision != FIX) or (before.decision == ALREADY and sub.decision not in (FIX, ALREADY)):
        return [Issue("return_decision", "돌려보낸 이유로 교수님의 원래 요구를 없애거나 새 할 일·질문으로 바꾸지 마세요. 원래 의견 안에서 수정안을 다시 제출하세요.")]
    if before.decision != FIX or sub.decision != FIX:
        return []
    kept = [_span(a.spot_id) for a in sub.spots if a.answer == SPOT_KEEP and a.reason.strip()]
    issues = []
    for old in before.edits:
        changed = any(x.block_id == old.block_id and (x.start == old.start or _touches(x, old.start, old.end)) for x in sub.edits)
        if not changed and not any(i == old.block_id and _touches(old, a, z) for i, a, z in kept):
            issues.append(Issue("return_scope", f"{old.block_id}의 앞 수정안을 이유 없이 빼지 마세요. 그대로 둘 자리는 근거와 함께 spots에 적으세요.", old.block_id))
    places = [(e.block_id, e.start, e.end) for e in before.edits]
    places += [(s.block_id, s.start, s.end) for s in find_spots(doc, before.changes)[0]]
    # 앞 수정으로 직접 어긋난 표 계산·사본을 마저 고치는 것은 별개 새 일이 아니다.
    derived_at = {p.where for p in [*broken(doc, before.edits), *copies_left(doc, before.edits)]}
    if not _term_scope(opinion.text):  # 나열이 명시된 경우 check가 원문 목록으로 이미 검사했다
        for e in sub.edits:
            if e.block_id not in derived_at and not any(i == e.block_id and (a == e.start or _touches(e, a, z)) for i, a, z in places):
                issues.append(Issue("return_scope", f"{e.block_id}의 새 수정은 앞 수정안이나 그 의견에서 찾아낸 자리와 관련이 없습니다. 이 의견에 없던 일은 빼세요.", e.block_id))
    allowed = {i for i, _, _ in places} | {e.block_id for e in sub.edits} | {i for t in before.todos for i in t.block_ids}
    for t in sub.todos:
        if t not in before.todos and not allowed.intersection(t.block_ids):
            issues.append(Issue("return_scope", "새 할 일이 교수님 의견의 어느 자리에서 생긴 일인지 적으세요. 이 의견과 무관한 할 일은 빼세요."))
    return issues
