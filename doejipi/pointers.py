"""표와 절의 번호, 저자와 연도처럼 다른 것을 가리키는 말이 실제로 있는 것을 가리키는지 확인한다."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache

from .context import Context, after
from .find import Number, numbers
from .schema import Block, Document, Edit, Issue

# --- 표, 그림, 장, 절을 가리키는 말 ---

_NUMBERED = r"(?:\d+|[Ⅰ-Ⅻ]|[IVX]+(?![A-Za-z]))(?:\s?[-–.]\s?\d+)*"
_LETTER = r"[A-Z](?:[-.]?\d+)?(?![A-Za-z\d=])"  # 부록 B, 표 A1
_HANGUL_LETTER = r"[가나다라마바사아자차카타파하](?=[^가-힣]|$|[에를의와는은과])"
_KINDS = {"table": "표", "figure": "그림", "fig": "그림", "appendix": "부록", "수식": "식", "산식": "식"}
_KIND = r"(?P<kind>별?표|그림|[수산]?식|(?i:Table|Figure|Fig\.?))"
_APPENDIX = r"(?P<appendix>부록|별첨|붙임|(?i:Appendix))"
CHAPTER = r"(?:[Cc]hapter|CHAPTER|[Ss]ection|SECTION)"
_POINTED = rf"(?:{_KIND}\s*[<\[(〈【]?\s*(?P<label>{_NUMBERED}|{_LETTER})|{_APPENDIX}\s*[<\[(〈【]?\s*(?P<letter>{_NUMBERED}|{_LETTER}|{_HANGUL_LETTER}))"
_REFERENCE = re.compile(rf"(?<![가-힣A-Za-z]){_POINTED}|(?<![\d.,A-Za-z])(?P<part>{_NUMBERED})\s?[장절항]|(?<![A-Za-z]){CHAPTER}\s(?P<chapter>\d+(?:[-.]\d+)*)")
_CAPTION = re.compile(rf"^\s*[<\[(〈【]?\s*{_POINTED}")
_HEADING = re.compile(rf"^\s*(?:제|{CHAPTER}(?=\s))?\s*(?P<part>{_NUMBERED})")
_ROMAN = {**{chr(0x2160 + i): str(i + 1) for i in range(12)}, "I": "1", "II": "2", "III": "3", "IV": "4", "V": "5", "VI": "6", "VII": "7", "VIII": "8", "IX": "9", "X": "10"}


@dataclass(frozen=True)
class Pointer:
    """본문이 번호로 가리킨 것."""

    kind: str  # 표 | 그림 | 부록 | 식 | 장
    label: str
    start: int
    end: int


def _pointer(m: re.Match[str]) -> Pointer:
    d = m.groupdict()
    kind, raw = d.get("kind") or d.get("appendix"), d.get("label") or d.get("letter") or d.get("chapter") or d["part"]
    label = ".".join(_ROMAN.get(p, p) for p in re.split(r"\s?[-–.]\s?", raw.upper()))
    name = (kind or "장").lower().rstrip(".")
    return Pointer(_KINDS.get(name, name), label, *m.span())


@lru_cache(maxsize=20000)
def _pointers(text: str, heading: bool = False) -> tuple[Pointer, ...]:
    """"표 4", "3장", "부록 나"처럼 번호로 가리킨 것. "포스터 12장"처럼 센 것은 뺀다."""
    values = [n for n in numbers(text, heading) if n.role not in ("ref", "list")]
    return tuple(p for m in _REFERENCE.finditer(text) for p in [_pointer(m)] if not any(p.start <= n.start < p.end for n in values))


def _targets(doc: Document) -> set[tuple[str, str]]:
    """문서에 실제로 있는 표, 그림, 부록, 장과 절의 번호. 제목 번호는 워드가 자동으로 붙인 것도 본다."""
    out = set()
    for b in doc.blocks:
        if number := getattr(b, "number", ""):
            b = replace(b, text=f"{number} {b.text}")
        if b.kind in ("caption", "heading") or len(b.text) <= 80 and b.kind == "para":
            m = _CAPTION.match(b.text)
            if m and (b.kind != "para" or m["appendix"]):  # 부록의 제목은 글 모양만으로 알기 어렵다
                p = _pointer(m)
                out.add((p.kind, p.label))
        if b.kind == "heading" and (m := _HEADING.match(b.text)):
            out.add(("장", _pointer(m).label))
        if m := re.search(r"[(〈<]\s*(\d+(?:[-.]\d+)*)\s*[)〉>]\s*$", b.text):  # 줄 끝에 단 식 번호
            out.add(("식", re.sub("-", ".", m[1])))
    return out


def reference_issues(doc: Document, edits: list[Edit]) -> list[Issue]:
    """고친 뒤의 문서에서, 본문이 가리키던 표, 그림, 장, 절이 사라지지 않았는가. 원래 없던 것은 탓하지 않는다.

    승인한 수정을 모두 모은 뒤에도 부른다. 의견 하나씩은 맞아도 모으면 어긋날 수 있다.
    """
    final = after(doc, edits)
    gone, out = _targets(doc) - _targets(final), []
    for b in final.blocks if gone else ():
        if not b.editable or b.kind == "caption":
            continue
        for p in _pointers(b.text, b.kind == "heading"):
            if (p.kind, p.label) in gone:
                out.append(Issue("no_reference", f"{b.id}의 「{b.text[p.start : p.end]}」가 가리키던 것이 고친 뒤에는 원고에 없습니다. 번호를 바꾸면 그 번호를 가리키는 글도 함께 고치세요.", b.id))
    return out


_THIS = re.compile(r"(?:아래|다음|위|앞|뒤|옆|상기|하기)(?:의)?\s?(?P<kind>표|그림|그래프|도표|수식|부록)(?![가-힣]{2})")


def _shown_nearby(doc: Document, b: Block, kind: str) -> bool:
    """"아래 그림"이라고 쓴 절에 정말 그림이 있는가."""
    near = [x for x in doc.blocks if x.section[:1] == b.section[:1]]
    ids = {x.id for x in near}
    images = any(u.kind in ("image", "textbox", "other") and u.near in ids for u in doc.unread)
    named = {_pointer(m).kind for x in near if x.kind == "caption" and (m := _CAPTION.match(x.text))}
    if kind == "표":
        return "표" in named or any(x.table for x in near)
    if kind == "수식":
        return any(u.kind == "equation" and u.near in ids for u in doc.unread)
    if kind == "부록":
        return any(k == "부록" for k, _ in _targets(doc))
    return "그림" in named or images


def _new_pointers(ctx: Context, have: set[tuple[str, str]], b: Block, new_text: str) -> list[Issue]:
    """고친 글이 새로 가리킨 것이 have(고친 뒤의 문서에 있는 것)에 있는가."""
    out = []
    old = {(p.kind, p.label) for p in _pointers(b.text, b.kind == "heading")}
    for p in _pointers(new_text, b.kind == "heading") if b.kind != "caption" else ():
        if (p.kind, p.label) not in old | have:
            out.append(Issue("no_reference", f"{b.id}에 쓴 「{new_text[p.start : p.end]}」가 가리키는 표나 장이 원고에 없습니다.", b.id))
    for m in _THIS.finditer(new_text):
        if m.group() not in b.text and not _shown_nearby(ctx.doc, b, m["kind"]):
            out.append(Issue("no_reference", f"{b.id}에 「{m.group()}」이라고 썼지만 이 절에는 {m['kind']}이(가) 없습니다.", b.id))
    return out


# --- 참고문헌 ---

_ET_AL = re.compile(r"\s*(?:외(?:\s?\d+\s?인)?|등|et al\.?)$")
_WORK = re.compile(r"(?:의|에 따른)?\s*(?:선행\s?)?(?:연구|논문|보고서|조사|저서)(?:결과)?$")
_NAME = r"(?:[가-힣]+|(?:(?![가-힣])[^\W\d_]|['’\-])+)"
_SURNAMES = set("김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용")
_JOSA = "은는이가과와의도을를"
_NOT_NAMES = {"전문가", "연구자", "조사자", "이용자", "사용자", "선행연구", "지도교수", "교수님"}
_SPOKEN = re.compile(r"[가-힣]*(?:[라다자시]고|[라다]며)$")  # "하시고", "이라고"처럼 이름처럼 보이는 말
_BODY = re.compile(r"[가-힣]*(?:청|연구원|연구소|진흥원|개발원|협회|학회|은행|위원회|재단|공단|기구|교육부|복지부|WHO|OECD|UNESCO)$")


def _cited_names(before: str) -> list[str]:
    """연도 바로 앞에 적힌 저자. 조사가 붙었을 수 있어 뗀 것도 함께 준다."""
    text = re.sub(r"[\s(,.\[]+$", "", before)
    text = _ET_AL.sub("", _WORK.sub("", text)).rstrip(" ,.")
    m = re.search(_NAME + "$", text)
    if not m:
        return []
    name = m.group()
    return [name, name[:-1]] if re.fullmatch(rf"[가-힣]{{2,}}[{_JOSA}]", name) else [name]


def _mentions(text: str, name: str) -> bool:
    """이름이 온전한 낱말로 나오는가. "김가람"은 "김가온"이 아니다. 성만 쓴 것은 성으로 찾는다."""
    if not re.match(r"[가-힣]", name):
        return re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text, re.I) is not None
    tail = "" if len(name) == 1 else rf"(?=[^가-힣]|$|[{_JOSA}에외등])"
    return re.search(r"(?<![가-힣])" + re.escape(name) + tail, text) is not None


def _citations(text: str) -> list[tuple[Decimal, str]]:
    """인용마다 (연도, 그 앞의 저자). "김가온(2019, 2021)"의 두 해는 저자가 같다."""
    return [(n.value, authors) for n, authors in _cited(text)]


def _cited(text: str) -> list[tuple[Number, str]]:
    out: list[tuple[Number, str]] = []
    end, authors = 0, ""
    for n in numbers(text):
        if n.role == "cite":
            between = text[end : n.start]
            authors = between if re.search(r"[^\W\d_]{2}", between) or not out else authors
            out.append((n, authors))
            end = n.end
    return out


def _is_word(ctx: Context, word: str) -> bool:
    """원고나 받은 글에 나온 낱말인가."""
    texts = [ctx.given, ctx.heard, *(b.text for b in ctx.seen.blocks)]
    return any(_mentions(t, x) for t in texts for x in ([word, word[:-1]] if len(word) > 2 and word[-1] in _JOSA else [word]))


def _person(word: str) -> str:
    """사람이나 기관의 이름처럼 보이면 조사를 뗀 이름. 아니면 빈 글."""
    if _SPOKEN.match(word) or any((ord(c) - 0xAC00) % 28 == 20 for c in word if "가" <= c <= "힣"):  # 쌍시옷 받침은 이름에 쓰이지 않는다. "하셨고"
        return ""
    if word[-1] in _JOSA and _BODY.fullmatch(word[:-1]):
        word = word[:-1]
    if re.fullmatch(r"[A-Z][a-z][\w'’\-]*", word) or _BODY.fullmatch(word):
        return word
    if len(word) == 4 and word[-1] in _JOSA:
        word = word[:-1]
    named = len(word) == 3 and word[0] in _SURNAMES or len(word) == 4 and word[:2] in ("남궁", "황보", "제갈", "선우", "독고", "사공")
    return word if named and word not in _NOT_NAMES and word[-1] not in "자들적" else ""


def _co_authors(before: str) -> list[str]:
    """맨 끝의 저자와 가운뎃점, 쉼표, "와"로 이어진 앞의 이름들."""
    text = _ET_AL.sub("", _WORK.sub("", re.sub(r"[\s(,.\[]+$", "", before))).rstrip(" ,.")
    text = re.sub(_NAME + "$", "", text)
    out = []
    while m := re.search(rf"({_NAME})(?:\s?[·ㆍ・,&/]\s?|(?:와|과)\s|\s(?:및|and|그리고)\s)$", text):
        out.append(m[1])
        text = text[: m.start()]
    return out


def _known_citation(ctx: Context, b: Block | None, before: str, year: Number) -> bool:
    """저자가 모두 원고나 의견에 있고, 그 연도와 함께 인용된 적이 있거나 교수님이 준 연도인가."""
    if any((who := _person(x)) and not _is_word(ctx, who) for x in _co_authors(before)):
        return False
    names = _cited_names(before)
    said = ctx.stated
    if any(m.value == year.value for m in numbers(said)) and any(_mentions(said, x) or (b is not None and _mentions(b.text, x)) for x in names):
        return True
    return any(y == year.value and any(_mentions(authors, x) for x in names) for t in ctx.seen.blocks for y, authors in _citations(t.text))


# 연도 없이 누구의 말이라고 적는 꼴
_SAID = r"보고(?!서|는|도|만)|주장|밝[히혔힌]|지적|제안|강조|발표"
_ATTRIBUTED = re.compile(
    rf"(?<![가-힣A-Za-z])(?P<who>[가-힣]{{3,}}|[A-Z][a-z][\w'’\-]*|WHO|OECD|UNESCO)(?:\s?et al\b|\s외(?:\s?\d+\s?인)?(?![가-힣])|\s등[은의이도]|(?:의)?\s?(?:연구|논문|조사|통계|자료|보고서|이론|모형|모델|주장|견해|저서|결과)"
    rf"|\s?[(,]\s?(?:(?:인쇄|출판|심사|게재|발간)\s?(?:중|예정|확정|[),;])|미간행|in press|n\.d|forthcoming)|(?:은|는|이|가|도|역시)?\s(?:[^.\n]{{0,40}}?)(?:{_SAID}))"
)
_ACCORDING = re.compile(r"(?P<who>[가-힣A-Za-z]{2,})에\s?(?:따르면|의하면)")
_IN_PRESS = re.compile(r"인쇄\s?중|출판\s?중|게재\s?(?:예정|확정)|심사\s?중|발간\s?예정|미간행|in press|n\.d\.|forthcoming", re.I)
_LINK = re.compile(r"https?://\S+|doi:\s?\S+|www\.\S+", re.I)


def _unknown_authority(ctx: Context, text: str, old: str = "") -> str | None:
    """원고와 받은 글에 없는 사람, 기관, 출처를 근거로 든 말. 없으면 None."""
    for m in _ATTRIBUTED.finditer(text):
        who = _person(m["who"])
        if who and not _is_word(ctx, who):
            return m.group()[:40]
    for m in _ACCORDING.finditer(text) if old else ():  # 원고에 새로 쓴 글에서는 이름처럼 보이지 않아도 묻는다
        if not _is_word(ctx, m["who"]):
            return m.group()
    loose = [*_IN_PRESS.finditer(text), *_LINK.finditer(text)]
    everything = "\n".join([ctx.given, ctx.heard, old, *(b.text for b in ctx.seen.blocks)]) if loose else ""
    for m in loose:
        if m.group().rstrip(").,") not in everything:
            return text[max(0, m.start() - 12) : m.end()].strip()
    return None
