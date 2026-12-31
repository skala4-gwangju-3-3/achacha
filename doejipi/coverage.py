"""같은 뜻으로 쓴 곳을 확인할 범위. 글자·값의 검증과는 별도다."""

from __future__ import annotations

import re

from .context import Context
from .find import changed_numbers, find_text, numbers, values_in
from .schema import Block, Change, Submission

_BACK = re.compile(r"(?:references(?:\s+(?:and|&|with)\s+notes)?|bibliography|works cited|acknowledg(?:e)?ments?|author(?:s['’]?)?\s+contributions?|conflicts? of interest|competing interests|funding(?: information)?|data availability|참고\s*문헌|참고\s*자료|감사의\s*(?:글|말씀)|저자\s*기여|연구비\s*지원|이해\s*상충)\s*[*.:：]*", re.I)
_ALIASES = {
    "결론": ("결론", "Conclusion", "Conclusions"),
    "요약": ("요약", "Abstract", "Summary", "Executive Summary"),
    "참고문헌": ("참고문헌", "References", "Bibliography"),
    "감사의 글": ("감사의 글", "Acknowledgment", "Acknowledgments", "Acknowledgements"),
    "저자 기여": ("저자 기여", "Author contributions"),
}
_REMOVE_TITLE_NO = re.compile(r"^\s*(?:(?:\d+(?:\.\d+)*\.?|[IVX]+\.)\s+)")
_TOKEN = re.compile(r"(?=[A-Za-z0-9_.-]*[0-9])[A-Z][A-Za-z0-9_.-]{1,30}\b")
_SYMBOL = re.compile(r"[≤≥<>±=→⇒×÷−–—%†‡*αβχ]+")
_QUOTED = re.compile(r"“(?P<curly>[^”\r\n]+)”|\"(?P<double>[^\"\r\n]+)\"|‘(?P<single>[^’\r\n]+)’|「(?P<corner>[^」\r\n]+)」|『(?P<book>[^』\r\n]+)』")
_LIMIT = re.compile(r"(?<![\w.])(?<!소수 )(?<!소수점 )(?:그\s*)?(한|두|세|네|[1-9])\s*(?:곳|자리(?:에서|에|를|만))(?![가-힣]|\s*(?:이상|가운데|중))")
_ONE_WORDING = re.compile(
    r"(?:^|(?<=[.!。]))\s*그\s+한\s*곳의\s*(?:표현[을만]|문구[를만])\s*(?:으?로\s*)?"
    r"(?:(?:수정하|변경하|고치|바꾸)세요|(?:수정해|변경해|고쳐|바꿔)\s*주세요)[.!。]?\s*$"
)
_WIDER_WORDING = re.compile(r"원고\s*전체|전체\s*원고|모든\s*(?:절|문단|곳|표현)|(?:나머지|다른)\s*(?:곳|절|문단|자리)")
_LOCAL = re.compile(r"(?:이|그|같은|해당)\s*(?:줄|문장|문단)(?:의|은|는|에|만|을|로|까지|\s|$)")
_KEEP = re.compile(r"그대로\s*(?:두|둡|둘|남기)|만\s*남기|고치지\s*마|손대지\s*마|keep\b", re.I)
_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4, **{str(i): i for i in range(1, 10)}}
_KEEP_QUOTE = re.compile(r"^[\s)）\]]*(?:만|은|는|을|를)?\s*(?:그대로\s*)?(?:남기|두|둡|둘|고치지\s*마|손대지\s*마)")
_OPEN_WORDS = re.compile(r"(?<![가-힣])등(?=을|도|과|\s|[,.)]|$)|비슷한\s*(?:말|표현|용어)|유사한\s*(?:말|표현|용어)|같은\s*뜻|다른\s*표현도")
_TYPO = re.compile(r"\bOCR\b|오타|오기|잘못\s*읽", re.I)


def search_keys(changes: list[Change]) -> set[str]:
    return {search_key(x) for c in changes for x in (c.old, *c.expressions) if x.strip()}


def search_key(text: str) -> str:
    return "".join(text.split()).casefold()


def _title(text: str) -> str:
    return _REMOVE_TITLE_NO.sub("", text).strip().rstrip("*.:： ")


def _named(text: str, name: str) -> bool:
    escaped = re.escape(name)
    return bool(re.search(rf"(?<![\w]){escaped}(?=에서|의|에(?:서|만|\s)|만|을\s|를\s|\s+(?:절|항|부분)|[”’\"」』])|(?:\bin|\bwithin|\bunder)\s+(?:the\s+)?{escaped}(?![\w])", text, re.I))


def _explicit_names(ctx: Context, text: str) -> set[str]:
    names = {_title(b.title) for b in ctx.doc.blocks if b.kind == "heading"}
    found = {name.casefold() for name in names if len(name) >= 2 and _named(text, name)}
    for aliases in _ALIASES.values():
        if any(_named(text, a) for a in aliases):
            found.update(a.casefold() for a in aliases)
    return found


def section_path(b: Block) -> tuple[str, ...]:
    return (*b.section, b.title) if b.kind == "heading" and (not b.section or b.section[-1] != b.title) else b.section


def _in(b: Block, names: set[str]) -> bool:
    return any(_title(s).casefold() in names for s in section_path(b))


def protected_quotes(text: str) -> list[str]:
    return [m[m.lastgroup] for m in _QUOTED.finditer(text) if _KEEP_QUOTE.match(text[m.end():])]


def _protected(ctx: Context, text: str) -> set[str]:
    if not _KEEP.search(text):
        return set()
    # 인용한 유지 자리와 'H1 가설 문장'의 정의 문단. 찾지 못한 말은 원문에 있다고 가정하지 않는다.
    quotes = protected_quotes(text)
    labels = re.findall(r"\b(H\d+[a-z]?)\s*(?:가설|hypothesis)", text, re.I)
    return {
        b.id for b in ctx.visible.blocks if (
            any(find_text(b.text, q) for q in quotes)
            or b.kind == "para" and any(re.match(rf"^\s*{re.escape(label)}\s*[:.)]", b.text, re.I) for label in labels)
        )
    }


def _literal(c: Change, text: str, searched: set[str]) -> bool:
    old = c.old.strip()
    if not old:
        return True  # 있는 말의 변형을 찾아 바꾸는 일이 아니다
    if changed_numbers(c):
        return True  # 기존 자리 검사에서 한글 수와 자릿점까지 이미 찾는다
    if numbers(old):
        if old in c.new and old != c.new.strip():
            return True  # 옛 숫자의 다른 표기를 바꾸는 일이 아니다
        if values_in(old) == values_in(c.new) and re.sub(r"[\d.,\s]", "", old) == re.sub(r"[\d.,\s]", "", c.new):
            return True
    if search_key(old) not in searched:
        return False
    if _TOKEN.fullmatch(old) or _SYMBOL.fullmatch(old):
        return True
    if not c.new.strip() and len(old) >= 20 and old.endswith((".", "?", "!", "。")):
        return True
    quoted = {search_key(m[m.lastgroup]) for m in _QUOTED.finditer(text)}
    if search_key(old) not in quoted:
        return False
    if not c.expressions:
        return True
    # OCR 표제 경계가 깨져도, 명시한 오기나 지목한 절의 인용어를 다른 인용어로
    # 바꾸는 일은 동의어를 새로 찾는 일이 아니다. 검색한 변형은 기존 자리 검사가 따로 본다.
    marked = _TYPO.search(text) or any(_named(text, a) for aliases in _ALIASES.values() for a in aliases)
    return bool(marked and search_key(c.new) in quoted and search_keys([c]) <= searched and not _OPEN_WORDS.search(_QUOTED.sub(" ", text)))


def explicit_area(ctx: Context, sub: Submission) -> set[str] | None:
    text = ctx.opinion.text
    edits_at = {e.block_id for e in sub.edits}
    names = _explicit_names(ctx, text)
    named = {b.id for b in ctx.visible.blocks if _in(b, names)} if names else set()
    # 표제 구조가 정확히 확인된 경우만 좁힌다. OCR에서 제목 경계가 틀렸으면 아래의 위치 증거를 따른다.
    if named and edits_at <= named:
        return named
    if sub.edits and len(edits_at) == 1 and (_LOCAL.search(text) or (ctx.opinion.block_id in edits_at and re.search(r"이\s*(?:자리|부분)", text))):
        return edits_at  # 같은 줄·문단의 삽입 또는 한 문장 수정
    return None


def _one_wording(text: str) -> bool:
    # 인용문 밖에서 한 곳만 고치라고 끝맺으며, 다른 표현까지 살피라는 말은 없는 경우.
    unquoted = _QUOTED.sub(" ", text)
    return bool(_ONE_WORDING.search(unquoted) and not (_OPEN_WORDS.search(unquoted) or _WIDER_WORDING.search(unquoted)))


def missing(ctx: Context, sub: Submission, area: set[str] | None) -> list[Block]:
    text = ctx.opinion.text
    edits_at = {e.block_id for e in sub.edits}
    blocks = ctx.visible.blocks
    if area is not None:
        required = set(area)
    elif (m := _LIMIT.search(text)) and len(edits_at) == _COUNTS[m[1]]:
        required = edits_at
    elif len(edits_at) == 1 and _one_wording(text):
        required = edits_at
    elif all(_literal(c, text, ctx.searched) for c in sub.changes):
        required = set()
    else:
        # 본문과 수정한 자리만 대상으로 한다. 본문 밖이라도 의견이 지목했으면 포함한다.
        named = _explicit_names(ctx, text)
        required = {b.id for b in blocks if _in(b, named) or (b.kind not in ("header", "footnote") and not any(_BACK.fullmatch(_title(s)) for s in section_path(b)))} | edits_at
    required |= _protected(ctx, text)
    return [b for b in blocks if b.id in required and b.id not in ctx.read and b.text.strip()]


def section_names(blocks: list[Block]) -> str:
    return " / ".join(dict.fromkeys(" > ".join(section_path(b)) or "맨 앞" for b in blocks))


def unread_notice(blocks: list[Block], *, compact: bool = True) -> str:
    if not compact:
        # 예전 이어하기 파일이 달고 온 경고는 원래 범위와 정확히 같을 때만 인정한다.
        where = f"「{section_names(blocks)}」"
    else:
        roots = list(dict.fromkeys(" ".join((section_path(b) or ("맨 앞",))[0].split()) or "맨 앞" for b in blocks))
        where = ", ".join(f"「{s if len(s) <= 24 else s[:24].rstrip() + '…'}」" for s in roots[:2])
        if len(roots) > 2:
            where += f" 외 {len(roots) - 2}곳"
    return f"원고의 {where} 범위를 끝까지 읽지 못했습니다. 그곳에도 같은 표현이 있는지 확인해 주세요."
