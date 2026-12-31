"""문서에서 숫자, 표현, 통계값이 나오는 자리를 찾는다. 모델을 쓰지 않는다."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache

from .schema import Block, Change, Document, Spot

PERSON = "명"
_PERSON_UNITS = {"명", "부", "인", "사람"}
_PERCENT_UNITS = {"%", "퍼센트", "프로"}

# 단위 뒤에 다른 낱말이 이어지면 단위가 아니다: "세 부분", "두 개발자", "5 분석"
_UNIT = (
    r"(?:여\s?)?(?P<unit>"
    r"주차(?![이장])|회차|일차(?![원함])|차시|명(?![확시칭목제사단예])|부(?![분문족록산터여서모류담품속위호]|정(?!도))|인(?![구식터과상용원물간자지격권체성])|사람|"
    r"개월|개교|개(?![발선인념요별체방편최관혁설]|정(?!도))|건(?![강물축전설조])|회(?![귀사수원의복계담화장상피전])|"
    r"분(?![석류야포산기량명위리노담할화배])|초(?![록기반등중고과])|시간|점(?![검차수심유])|년|월(?![급요])|일(?![반상치정관괄본종련]|부(?!터))|주(?![제요장체민목변거관])|세(?![부계대트션상])|"
    r"사례(?![연관])|케이스|살(?![펴피리려림렸아았균충])|차례|단계|집단|그룹|종류|장(?![기점단애소비학면치르려벽내])|"
    r"해(?=[를가의에는로인째]|동안|마다|[^가-힣]|$)|"
    r"문항|가지|번(?![호역])|학년(?!도)|팀|곳|편(?![리향차견집]|의[점성시])|%p|%|퍼센트|원(?![인고자칙리형래문본천])|배(?![포경치열분려우송])|쪽|"
    r"(?:[kMGT]?bps|[kKMGT]?B|[kMG]?Hz|[mkM]?[WVJΩ]|[mµμ]?A|[mkcnµμ]?m|[mkµμ]?g|[mµμ]?L|ms|sec|dB|fps|rpm|[kM]?Pa|lx|lux|px|[°º]\s?[CF]|℃|℉)(?![A-Za-z\d/]))"
)
_ARABIC = re.compile(r"(?:(?<![^\s=<>≤≥(\[,~:/|])[-−](?=[\d.]))?(?<![\d.,A-Za-z])(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?![\d])")
_MIXED = re.compile(r"(?<![\d.,])\d[\d,]*(?:\.\d+)?\s?[만천백](?:\s?\d[\d,]*\s?[천백]?)*(?=\s?(?:여\s?)?(?:명|부|개|건|회|원|점|곳))")
_DATE = re.compile(r"\d{4}\s?[.\-/]\s?\d{1,2}\s?[.\-/]\s?\d{1,2}\.?")
_SINO = re.compile(r"(?<![가-힣])[일이삼사오육칠팔구십백천만](?:\s?[일이삼사오육칠팔구십백천만])*(?=\s?" + _UNIT.replace("?P<unit>", "?:") + ")")
_WORDS = re.compile(r"(?<![가-힣])(?:한편|한번|한일|한인|한부모|만점|만일|만인|만세|만회|만년필|만장|백분[율위]|백인|천장|천주교|천일염|세부|세분|십분(?=\s?(?:활용|발휘|이해|고려|반영)))")  # 숫자처럼 보이는 낱말
_NATIVE_ONES = {"하나": 1, "한": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "네": 4, "넷": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9}
_NATIVE_TENS = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90}
_NATIVE = re.compile(
    r"(?<![가-힣])(?P<t>" + "|".join(_NATIVE_TENS) + r")?(?P<o>" + "|".join(sorted(_NATIVE_ONES, key=len, reverse=True)) + r")?(?=\s?" + _UNIT.replace("?P<unit>", "?:") + r")(?!\s?[일월년인원초세])"  # "한 일", "두 원칙"은 센 것이 아니다
)
_DIGIT = {**{c: i for i, c in enumerate("영일이삼사오육칠팔구")}, "공": 0}
_SCALE = {"십": 10, "백": 100, "천": 1000}
_HANJA = str.maketrans("零一二三四五六七八九十百千萬", "영일이삼사오육칠팔구십백천만")

# 숫자를 말로 푼 것. 비율은 모두 %로 바꾸어 "66.7%"나 계산한 값과 견준다
_ENDS = r"(?=[^가-힣]|$|[은는이가을를의에로와과도였]|입니|퍼센트|점)"  # 숫자 뒤에 낱말이 아니라 조사가 온다
_POINT = re.compile(r"(?<![가-힣])([영일이삼사오육칠팔구십백]+)\s?점\s?([영공일이삼사오육칠팔구]+)" + _ENDS)  # 삼 점 구일
_FRACTION = re.compile(r"(?<![가-힣\d.,])(\d+|[일이삼사오육칠팔구십백]+)\s?분의\s?(\d+|[일이삼사오육칠팔구십]+)" + _ENDS)  # 3분의 2
_TENTHS = re.compile(r"(?<![가-힣\d.,])(\d|[이삼사오육칠팔구])\s?할(?:\s?(\d|[일이삼사오육칠팔구])\s?푼)?(?=[^가-힣]|$|[은이을의에로가]|정도)")  # 7할 5푼
_VULGAR = {"¼": (1, 4), "½": (1, 2), "¾": (3, 4), "⅓": (1, 3), "⅔": (2, 3), "⅕": (1, 5), "⅖": (2, 5), "⅗": (3, 5), "⅘": (4, 5)}
_HALF = re.compile(r"절반|과반수?|(?<![가-힣])반수|(?<=의 )반(?=[이은을]\s)|(?<![가-힣\d])반(?=\s?(?:이상|이하|미만|가까이|정도))")
_DOUBLE = re.compile(r"곱절|갑절")
_ENGLISH = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_ENGLISH |= {w: i * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)} | {"hundred": 100, "thousand": 1000}
_ENGLISH_NUMBER = re.compile(r"(?<![A-Za-z\-])(?:W)(?:[\s\-](?:and\s)?(?:W))*(?![A-Za-z]|-[A-Za-z])".replace("W", "|".join(sorted(_ENGLISH, key=len, reverse=True))), re.I)
_MONTHS = {m: i for i, m in enumerate("January February March April May June July August September October November December".split(), 1)}
_MONTH = "|".join(_MONTHS)
_ENGLISH_DATE = re.compile(rf"(?<![A-Za-z\d])(?:(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s)?(?P<m>{_MONTH})(?:\s(?P<d2>\d{{1,2}})(?!\d)(?:st|nd|rd|th)?)?(?:,?\s(?P<y>(?:19|20)\d{{2}})(?!\d))?")  # March 9, 2026
_ROUGH = re.compile(
    r"(?<![가-힣])(?:(?:수|몇)\s?[십백천만]+|두세|두서너|서너|너댓|네댓|너덧|대여섯|예닐곱|일고여덟|이삼|삼사|사오|오륙|육칠|칠팔|팔구)(?=\s?" + _UNIT.replace("?P<unit>", "?:") + ")"
)  # 정해진 값이 없는 어림수

# 통계값의 이름. 이름이 다른 값은 서로의 출처가 되지 못한다
_KOREAN_NAMES = {"평균": "평균", "표준편차": "표준편차", "표준오차": "표준오차", "유의확률": "p", "상관계수": "r", "신뢰도": "α", "중앙값": "중앙값", "정확도": "정확도", "정밀도": "정밀도", "재현율": "재현율"}
_LATIN_NAMES = {"M": "평균", "SD": "표준편차", "SE": "표준오차", **{x: x for x in ("t", "F", "z", "p", "r", "B", "β", "α", "χ²", "R²", "d", "VIF")}}
_KOREAN_NAME = "|".join(x if len(x) < 4 else x[:2] + r"\s?" + x[2:] for x in _KOREAN_NAMES)
_LATIN_NAME = "|".join(sorted(_LATIN_NAMES, key=len, reverse=True))
_NAMED = re.compile(rf"(?P<k>{_KOREAN_NAME})(?:\s?값|\s?점수)?(?:은|는|이|가)?\s?(?:약|각각|모두)?\s*[=:<>≤≥]?\s*$|(?<![A-Za-z가-힣])(?P<l>{_LATIN_NAME})\s*(?:\([\d.,\s]+\))?\s*[=<>≤≥]\s*$")
_HEAD_NAME = re.compile(rf"{_KOREAN_NAME}|(?<![A-Za-z])(?:{_LATIN_NAME})(?![A-Za-z])")
_SCALE_AFTER = re.compile(r"\s?점?\s?(?:리커트\s?)?(?:척도|만점)")
TESTS = {"t", "F", "z", "p", "r", "B", "β", "χ²", "R²", "d", "VIF"}  # 사람이나 시간을 센 값이 될 수 없는 것


@dataclass(frozen=True)
class Number:
    value: Decimal
    unit: str | None
    start: int
    end: int
    text: str
    role: str = "value"  # value | ref(표 3, 2장) | list(1. 1)) | date | cite(2023)
    op: str = ""  # < ≤ > ≥. "p<.05"와 "3점 이상"의 방향
    name: str = ""  # 평균 | 표준편차 | t | p | 척도 ... 무엇의 값인지 바로 옆에 적혀 있을 때만
    spoken: bool = False  # "절반", "3분의 2"처럼 말로 푼 비율. 값이 조금 달라도 같은 것으로 본다


def family(unit: str | None) -> str | None:
    if unit in _PERSON_UNITS:
        return PERSON
    if unit in _PERCENT_UNITS:
        return "%"
    return {"살": "세", "해": "년", "sec": "초"}.get(unit or "", unit)


CASES = {"건", "사례", "케이스"}  # 응답 하나를 세는 말
_LABELS = {"학년", "번째", "쪽", "주차", "회차", "일차", "차시"}  # 차례를 나타낼 뿐 값이 아니다
_NOT_MEASURED = {PERSON, *CASES, "집단", "그룹", "종류", "문항", "가지", "곳", "팀", "편", "단계", "장", "개교", "차례"}  # 평균이 될 수 없는 단위


def compatible(a: str | None, b: str | None) -> bool:
    a, b = family(a), family(b)
    if a == b:
        return True
    if {a, b} & _LABELS:
        return False
    if a is None or b is None:
        return True
    if "통계" in (a, b):  # 평균 칸의 3.84와 본문의 "3.84점"은 같은 값이다
        return not {a, b} & _NOT_MEASURED
    if "개" in (a, b) and {a, b} & {"가지", "문항", "집단", "그룹", "종류", "단계"}:  # "20개 문항"과 "20문항"
        return True
    return {a, b} <= {PERSON, *CASES} or {a, b} <= {"회", "번", "차례"}


def rounds_to(result: Decimal, shown: Decimal) -> bool:
    """result를 shown의 자릿수로 반올림하면 shown인가."""
    places = max(0, -int(shown.as_tuple().exponent))
    try:
        return result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) == shown
    except InvalidOperation:  # 자릿수가 너무 많다
        return False


def _sino(text: str) -> int | None:
    total = section = digit = 0
    text = text.replace(" ", "")
    if len(text) > 2 and all(c in _DIGIT for c in text):  # "일일팔"처럼 한 자씩 읽은 것
        return int("".join(str(_DIGIT[c]) for c in text))
    for c in text:
        if c in _DIGIT:
            if digit:
                return None  # "이삼 명"은 어림수다
            digit = _DIGIT[c]
        elif c in _SCALE:
            section += (digit or 1) * _SCALE[c]
            digit = 0
        elif c == "만":
            total += (section + digit or 1) * 10000
            section = digit = 0
    return total + section + digit


def _mixed(text: str) -> Decimal | None:
    total = Decimal(0)
    for num, scale in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s?([만천백]?)", text):
        total += Decimal(num.replace(",", "")) * {"만": 10000, "천": 1000, "백": 100, "": 1}[scale]
    return total


def _english(text: str) -> int | None:
    total = part = 0
    words = [w for w in re.split(r"[\s\-]+", text.lower()) if w != "and"]
    if words == ["one"]:  # 대명사로 쓴 것과 섞인다
        return None
    for w in words:
        v = _ENGLISH[w]
        if v == 1000:
            total, part = total + (part or 1) * v, 0
        else:
            part = (part or 1) * v if v == 100 else part + v
    return total + part


def rough_counts(text: str) -> list[str]:
    """"수십 명", "두세 번"처럼 정해진 값이 없는 어림수."""
    return [re.sub(r"\s", "", m.group()) for m in _ROUGH.finditer(text)]


_SHEET = r"(?:이미지|사진|슬라이드|카드|종이|도면|용지|데이터)"
_SHEETS = re.compile(_SHEET + r"(?:는|은|를|을|가|이)?\s*(?:총|약|모두|각각?)?\s*$")
_ADDED_SHEETS = re.compile(r"(?<!본문)(?<!논문)(?<!원고)(?<!보고서)[가-힣A-Za-z]*[가-힣A-Za-z](?<![은는이가을를의에로와과도서및])\s(?:총|약|모두)?\s?$")  # "포스터 10장을"
_SHEET_USE = re.compile(r"\s?장(?:씩|짜리|(?:을|이)(?!\s?(?:참고|참조|보|읽|고치|수정|확인|다시)))")
_OPS = {"미만": "<", "이하": "≤", "초과": ">", "이상": "≥"}


def _role(before: str, after: str, digits: str, value: Decimal, unit: str | None, heading: bool, at_start: bool) -> str:
    if re.search(r"(?:(?<![가-힣])(?:별?표|그림|[수산]?식|부록|별첨|붙임)|Table|Figure|Fig\.|Appendix|(?<![A-Za-z])(?:[Cc]hapter|CHAPTER|[Ss]ection|SECTION)(?=\s))\s*[<\[(〈【]?\s*(?:[\dⅠ-Ⅻ]+\s?[-–.]\s?)?$", before) and not re.match(_UNIT, after):
        return "ref"
    if re.match(r"(?:\.\d+)*\s?[장절항](?![기목차])", after):
        sheets = re.match(r"\s?장", after) and (
            "," in digits or value > 20 or _SHEETS.search(before) or re.match(r"\s?장의\s?" + _SHEET, after) or (_SHEET_USE.match(after) and _ADDED_SHEETS.search(before))
        )
        return "value" if sheets else "ref"
    if at_start and (heading or re.match(r"[.)]\s", after)):
        counted = unit and (not after[:1].isspace() or family(unit) in (PERSON, "%", "점", "건", "회")) or value >= 100
        return "value" if counted and not re.match(r"[.)]\s", after) else "list"
    if after.startswith("년"):
        return "value"
    if unit is None and value == value.to_integral_value() and 1900 <= value <= 2099 and "," not in digits:
        if re.match(r"[a-z]?\s*[),;]", after) or re.search(r"[(,]\s*$|[가-힣A-Za-z.]{2}\s?$", before):
            return "cite"
    return "value"


def numbers(text: str, heading: bool = False) -> list[Number]:
    """글에서 숫자를 찾는다. 한글로 쓴 숫자는 단위가 붙은 것만 본다."""
    return list(_numbers(text, heading))


def _name(before: str, after: str) -> str:
    if _SCALE_AFTER.match(after):
        return "척도"
    m = _NAMED.search(before[-40:])
    return "" if m is None else _LATIN_NAMES[m["l"]] if m["l"] else _KOREAN_NAMES[re.sub(r"\s", "", m["k"])]


@lru_cache(maxsize=20000)
def _numbers(raw: str, heading: bool) -> tuple[Number, ...]:
    text = raw.translate(_HANJA)
    found: list[Number] = []
    taken = bytearray(len(text))
    first = len(text) - len(text.lstrip(" <[(제"))

    def free(s: int, e: int) -> bool:
        return taken.find(b"\x01", s, e) == -1

    def mark(s: int, e: int) -> None:
        taken[s:e] = b"\x01" * (e - s)

    def add(s: int, e: int, value: Decimal | int | None, role: str | None = None) -> None:
        if value is None or not free(s, e):
            return
        # 단위와 역할은 숫자 바로 앞뒤에서 찾는다. 문단 전체를 숫자마다 다시 읽지 않는다.
        before, after = text[max(0, s - 80) : s], text[e : e + 80]
        m = re.match(r"\s?" + _UNIT, after)
        unit = m.group("unit") if m else None
        if unit == "번" and re.match(r"\s?번(?:째|\s?(?:의견|문항|질문|항목|피드백))", after):
            unit = "번째"
        name = _name(before, after)
        if unit is None and re.search(r"(?<![A-Za-z])[Nn]\s*=\s*$", before):
            unit = PERSON
        elif unit is None and name and role is None:
            unit = "통계"
        v = Decimal(value)
        sign = re.search(r"([<>≤≥])\s*$", before)
        word = re.match(r"\s?(?:을|를|이|의)?\s?(이상|이하|미만|초과)", after[m.end() if m else 0 :])
        op = sign[1] if sign else _OPS[word[1]] if word else ""
        mark(s, e)
        found.append(Number(v, unit, s, e, raw[s:e], role or _role(before, after, text[s:e], v, unit, heading, s <= first), op, name))

    def share(m: re.Match[str], part: int | None, whole: int | None, unit: str = "%", op: str = "") -> None:
        if part and whole and free(*m.span()):
            word = re.match(r"\s?(이상|이하|미만|초과|넘)", text[m.end() : m.end() + 4])
            mark(*m.span())
            found.append(Number(Decimal(part) * (100 if unit == "%" else 1) / whole, unit, *m.span(), raw[m.start() : m.end()], op=op or (_OPS.get(word[1], ">") if word else ""), spoken=True))

    def count(x: str) -> int | None:
        return int(x) if x.isdigit() else _sino(x)

    for m in _WORDS.finditer(text):
        mark(*m.span())

    for m in _FRACTION.finditer(text):
        whole, part = count(m[1]), count(m[2]) or count(m[2].removesuffix("이") or "영")  # "사분의 일이"의 끝 글자는 조사다
        if whole and part and part < whole:
            share(m, part, whole)
    for m in _TENTHS.finditer(text):
        share(m, (count(m[1]) or 0) * 10 + (count(m[2] or "영") or 0), 100)
    for m in _HALF.finditer(text):
        share(m, 1, 2, op=">" if m.group().startswith("과반") else "")
    for m in _DOUBLE.finditer(text):
        share(m, 2, 1, "배")
    for m in re.finditer("[" + "".join(_VULGAR) + "]", text):
        share(m, *_VULGAR[m.group()])
    for m in _POINT.finditer(text):
        if m[2] != "이":  # "오 점이 만점이다"
            add(*m.span(), Decimal(f"{_sino(m[1]) or 0}.{''.join(str(_DIGIT[c]) for c in m[2])}"))

    for m in _DATE.finditer(text):
        mark(*m.span())
        found.append(Number(Decimal(0), None, *m.span(), m.group(), "date"))
    for m in _ENGLISH_DATE.finditer(text):
        parts = [(m.span(k), int(m[k]), unit) for k, unit in (("d", "일"), ("d2", "일"), ("y", "년")) if m[k]]
        if parts and free(*m.span()):  # "May"나 "March"만으로는 달인지 알 수 없다
            mark(*m.span())
            found += [Number(Decimal(v), unit, *at, raw[slice(*at)]) for at, v, unit in [(m.span("m"), _MONTHS[m["m"]], "월"), *parts]]
    for m in _MIXED.finditer(text):
        add(*m.span(), _mixed(m.group()))
    for m in _ARABIC.finditer(text):
        s, e = m.span()
        if text[s] in "-−" and (s == 0 or text[s - 1] == "\n") and "." not in m.group():
            newline = text.find("\n", e)
            if text[e : len(text) if newline < 0 else newline].strip():
                s += 1  # 줄 맨 앞의 "-5명"은 음수가 아니라 줄표다
        try:
            add(s, e, Decimal(text[s:e].replace(",", "").replace("−", "-")))
        except InvalidOperation:
            continue
    for m in _SINO.finditer(text):
        word = m.group()
        if len(word) == 1 and word not in "십백천만" and not (word in "삼오육칠팔" and text[m.end() : m.end() + 1] == " "):
            continue  # "이 부", "사 회"처럼 보통 낱말과 섞인다
        add(*m.span(), _sino(word))
    for m in _NATIVE.finditer(text):
        if m.group():
            add(*m.span(), _NATIVE_TENS.get(m.group("t"), 0) + _NATIVE_ONES.get(m.group("o"), 0))
    for m in _ENGLISH_NUMBER.finditer(text):
        add(*m.span(), _english(m.group()))
    return tuple(sorted(found, key=lambda n: n.start))


_HEAD_PERSON = re.compile(r"인원|빈도|응답자\s?수|사례\s?수|표본\s?수|^\s*[Nn]\s*(?:\(|$)")
_HEAD_PERCENT = re.compile(r"비율|백분율|구성비|^\s*%\s*$")
_HEAD_STAT = re.compile(r"평균|표준\s?편차|유의\s?확률|표준\s?오차|신뢰도|정확도|정밀도|재현율|F1|^\s*(?:M|SD|SE|t|F|p|r|B|β|α|χ²|R²|VIF)\s*(?:값)?\s*(?:\(|$)")
_HEAD_AGE = re.compile(r"나이|연령")
_PAREN_UNIT = re.compile(r"\(\s*(명|부|인|%|점|회|분|초|시간|원|건|개|세|년|ms)\s*\)")


def _memo(doc: Document) -> dict:
    """같은 문서를 되풀이해 읽지 않도록 한 번 구한 것을 문서에 붙여 둔다. 문서는 읽은 뒤에 바뀌지 않는다."""
    return doc.__dict__.setdefault("_memo", {})


def cells(doc: Document, table: str | None) -> dict[tuple[int | None, int | None], Block]:
    """표의 칸마다 첫 문단. (행, 열)로 찾는다."""
    tables = _memo(doc).get("cells")
    if tables is None:
        tables = _memo(doc)["cells"] = {}
        for b in doc.blocks:
            if b.table:
                tables.setdefault(b.table, {}).setdefault((b.row, b.col), b)
    return tables.get(table, {})


def block_numbers(doc: Document, b: Block) -> list[Number]:
    """표 칸은 머리행을 보고 단위와 이름을 채운다."""
    known, key = _memo(doc).setdefault("numbers", {}), (b.id, b.text)
    if key not in known:
        known[key] = _cell_numbers(doc, b) if b.kind == "cell" and b.row != 1 else numbers(b.text, b.kind == "heading")
    return list(known[key])


def _cell_numbers(doc: Document, b: Block) -> list[Number]:
    around = cells(doc, b.table)
    head = around[1, b.col].text if (1, b.col) in around else ""
    row_head = around[b.row, 1].text if (b.row, 1) in around and b.col != 1 else ""
    names = {_LATIN_NAMES.get(x) or _KOREAN_NAMES[re.sub(r"\s", "", x)] for x in _HEAD_NAME.findall(head)}
    out = []
    for n in numbers(b.text):
        unit = n.unit
        if unit is None and n.role == "value":
            inside = b.text[: n.start].rstrip().endswith("(")
            m = _PAREN_UNIT.search(head) or _PAREN_UNIT.search(row_head)
            if _HEAD_PERSON.search(head) and m and m.group(1) == "%":  # "빈도(%)" 아래의 "60(50.0)"
                unit = "%" if inside else PERSON
            elif m:
                unit = m.group(1)
            elif _HEAD_PERSON.search(head):
                unit = PERSON
            elif _HEAD_PERCENT.search(head):
                unit = "%"
            elif _HEAD_STAT.search(head):
                unit = "통계"
            elif _HEAD_AGE.search(head) and b.text.strip() == n.text:
                unit = "세"
        name = n.name or (next(iter(names)) if len(names) == 1 else "")
        out.append(n if (unit, name) == (n.unit, n.name) else replace(n, unit=unit, name=name))
    return out


def _loose(text: str) -> re.Pattern[str]:
    chars = re.sub(r"\s+", "", text)
    left, right = (r"(?<!\d)(?<!\d\.)" if chars[0].isdigit() else ""), (r"(?![.\-–]?\d)" if chars[-1].isdigit() else "")  # "표 1"로 "표 12"나 "표 1-1"을 찾지 않는다
    return re.compile(left + r"\s*".join(re.escape(c) for c in chars) + right, re.I)


def find_text(text: str, needle: str) -> list[tuple[int, int]]:
    """띄어쓰기와 영문 대소문자를 가리지 않고 찾는다."""
    bare = re.sub(r"\s+", "", needle)
    if len(bare) == 1 and re.match(r"[가-힣]", bare):  # "창"은 "창문"이나 "창의"가 아니라 낱말로 쓰인 것만 찾는다
        return [m.span() for m in re.finditer(rf"(?<![가-힣]){bare}(?=[^가-힣]|$|(?:은|는|이|가|의|을|를|과|와|도|만|에|에서|으로|로|까지|부터|이다|이며|이고)(?![가-힣]))", text)]
    if len(bare) < 2:
        return []
    return [m.span() for m in _loose(needle).finditer(text)]


_ENTRY = re.compile(r"^\s*(?:\[\d+\]\s*)?[^\s\d][^\n]{0,80}?[(\s](?:19|20)\d{2}[a-z]?\)?\.\s.*\d")


def is_entry(b: Block) -> bool:
    """참고문헌 목록의 한 줄. 권, 호, 쪽은 연구의 값이 아니다."""
    return b.kind == "para" and (any(re.search(r"참고\s?(?:문헌|자료)|References", s, re.I) for s in b.section) or bool(_ENTRY.match(b.text)))


def quoted(text: str, start: int, end: int) -> bool:
    """참여자의 말처럼 큰따옴표로 옮긴 글 안인가. 낱말 하나에 붙인 따옴표는 빼고 본다."""
    return any(m.start() < end and start < m.end() for m in re.finditer(r"“[^”\n]{10,}”|\"[^\"\n]{10,}\"", text))


@dataclass(frozen=True)
class Excluded:
    block_id: str
    text: str
    why: str


def _around(text: str, s: int, e: int, width: int = 24) -> str:
    left, right = max(0, s - width), min(len(text), e + width)
    return ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")


def values_in(text: str) -> set[Decimal]:
    """글에 있는 값. 날짜는 연, 월, 일로 나눈다."""
    found = numbers(text)
    return {n.value for n in found if n.role != "date"} | {Decimal(x) for n in found if n.role == "date" for x in re.findall(r"\d+", n.text)}


def changed_numbers(change: Change) -> list[Number]:
    """선언에서 실제로 바뀌는 숫자만 고른다."""
    new = values_in(change.new)
    return [n for n in numbers(change.old) if n.role == "value" and n.value not in new]


def find_spots(doc: Document, changes: list[Change]) -> tuple[list[Spot], list[Excluded]]:
    """선언한 변경이 닿을 수 있는 자리를 모두 찾는다."""
    hits: dict[str, list[tuple[int, int, str]]] = {}
    excluded: list[Excluded] = []
    for change in changes:
        targets = changed_numbers(change)
        extra = [n for x in change.expressions for n in numbers(x) if n.role == "value"]
        targets += [n for n in extra if any(n.value == t.value for t in targets)]
        moving = {t.value for t in targets}
        words = [x for x in (change.old, *change.expressions) if x.strip() and not any(n.value in moving for n in numbers(x))]
        for b in doc.blocks:
            for n in block_numbers(doc, b):
                same = [t for t in targets if t.value == n.value]
                if not same:
                    continue
                if n.role != "value":
                    excluded.append(Excluded(b.id, _around(b.text, n.start, n.end), "표, 장, 목록 번호나 연도"))
                elif n.unit is None and is_entry(b):
                    excluded.append(Excluded(b.id, _around(b.text, n.start, n.end), "참고문헌의 권, 호, 쪽"))
                elif any(compatible(t.unit, n.unit) for t in same):
                    hits.setdefault(b.id, []).append((n.start, n.end, "value"))
                else:
                    excluded.append(Excluded(b.id, _around(b.text, n.start, n.end), f"단위가 다름({n.unit})"))
            done = find_text(b.text, change.new) if change.new.strip() else []
            for w in words:
                for s, e in find_text(b.text, w):
                    spacing = _loose(w).fullmatch(change.new.strip())  # 띄어쓰기만 바꾸면 글자까지 같아야 바뀐 것이다
                    if b.text[s:e] == change.new.strip() if spacing else any(a <= s and e <= z for a, z in done):
                        excluded.append(Excluded(b.id, _around(b.text, s, e), "이미 바뀐 표현"))
                    else:
                        hits.setdefault(b.id, []).append((s, e, "expression"))
        for t in targets:
            if family(t.unit) in (PERSON, None):
                for block_id, s, e in _ratios(doc, t.value):
                    hits.setdefault(block_id, []).append((s, e, "ratio"))
    spots = []
    for b in doc.blocks:
        merged: list[list] = []
        for s, e, why in sorted(hits.get(b.id, [])):
            if merged and s < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e, why])
        spots += [Spot(f"{b.id}:{s}-{e}", b.id, s, e, b.text[s:e], why) for s, e, why in merged]
    return spots, excluded


def _ratios(doc: Document, old: Decimal) -> list[tuple[str, int, int]]:
    """옛값을 분자나 분모로 쓰는 비율. 같은 문단이나 같은 표의 행 안에서만 본다."""
    out = []
    if old == 0:
        return out
    groups: dict[str, list[Block]] = {}
    for b in doc.blocks:
        groups.setdefault(f"{b.table}r{b.row}" if b.table else b.id, []).append(b)
    totals = {t: table_totals(doc, t) for t in {b.table for b in doc.blocks if b.table}}
    for blocks in groups.values():
        found = [(b, n) for b in blocks for n in block_numbers(doc, b) if n.role == "value"]
        counts = {n.value for _, n in found if family(n.unit) == PERSON and n.value > 0}
        if blocks[0].table and old in totals[blocks[0].table]:
            counts.add(old)
        if old not in counts:
            continue
        for b, n in found:
            if family(n.unit) != "%":
                continue
            for x in counts:
                pairs = [(old, x), (x, old)] if x != old else ([(old, old)] if n.value == 100 else [])
                if any(rounds_to(a / z * 100, n.value) for a, z in pairs):
                    out.append((b.id, n.start, n.end))
                    break
    return out


def ratio_fits(doc: Document, b: Block, shown: Number) -> bool:
    """비율이 같은 문단이나 같은 표의 행에 있는 인원과 맞는가."""
    near = [x for x in doc.table(b.table) if x.row == b.row] if b.table else [b]
    counts = {n.value for x in near for n in block_numbers(doc, x) if n.role == "value" and family(n.unit) == PERSON and n.value > 0}
    if b.table:
        counts |= table_totals(doc, b.table)
    if shown.value == 100:
        return len(counts) == 1
    return any(a != z and rounds_to(a / z * 100, shown.value) for a in counts for z in counts if z)


_STAT_TEXT = re.compile(
    r"(?<![A-Za-z])(?:M|SD|SE|t|F|p|r|B|β|α|χ²|R²)\s*(?:\([\d.,\s]+\))?\s*[=<>≤≥]\s*[-−]?\.?\d|(?:평균|표준\s?편차)[^.\n]{0,20}?\d+\.\d|평균\s?\d"
    r"|(?:계수|정확도|정밀도|재현율|F1)[^.\n]{0,12}?\d*\.\d"
)
_TOTAL = re.compile(r"^\s*(?:합\s*계|총\s*계|계|전\s*체|총|Total)\s*(?:\(.*\))?\s*$", re.I)


def is_whole_share(doc: Document, b: Block, n: Number) -> bool:
    """표의 합계 줄에 적은 100%인가. 인원이 바뀌어도 그대로다."""
    if not b.table or n.value != 100 or family(n.unit) not in ("%", None):
        return False
    side = cells(doc, b.table).get((b.row, 1))
    return side is not None and _TOTAL.match(side.text) is not None


def caption_of(doc: Document, table_id: str) -> Block | None:
    """표 바로 앞이나 바로 뒤의 표 제목."""
    idx = [i for i, b in enumerate(doc.blocks) if b.table == table_id]
    if not idx:
        return None
    for i in (idx[0] - 1, idx[-1] + 1):
        if 0 <= i < len(doc.blocks) and doc.blocks[i].kind == "caption":
            return doc.blocks[i]
    return None


def _table_counts(doc: Document, table_id: str) -> tuple[set[Decimal], list[tuple[list[Decimal], list[Decimal]]]]:
    """표 제목의 N=과, 인원 열마다 (합계 칸의 값, 나머지 칸의 값)."""
    cap = caption_of(doc, table_id)
    named = {n.value for n in numbers(cap.text) if n.role == "value" and family(n.unit) == PERSON} if cap else set()
    cells = doc.table(table_id)
    total_rows = {c.row for c in cells if c.col == 1 and _TOTAL.match(c.text)}
    columns: dict[int, list[tuple[int, Decimal]]] = {}
    for c in cells:
        if c.row == 1:
            continue
        for n in block_numbers(doc, c):
            if n.role == "value" and family(n.unit) == PERSON:
                columns.setdefault(c.col or 0, []).append((c.row or 0, n.value))
                break
    return named, [([v for r, v in col if r in total_rows], [v for r, v in col if r not in total_rows]) for col in columns.values()]


def table_totals(doc: Document, table_id: str) -> set[Decimal]:
    """표가 몇 명을 분석한 것인지 나타내는 값: 표 제목의 N=, 합계 칸, N 열의 합."""
    out, columns = _table_counts(doc, table_id)
    for totals, parts in columns:
        out |= set(totals)
        if not totals and len(parts) > 1:
            out.add(sum(parts, Decimal(0)))
    return out


def total_typos(doc: Document) -> set[tuple[Decimal, Decimal]]:
    """합계 칸이나 표 제목의 N이 칸을 더한 값과 다른 곳: (적힌 값, 더한 값)."""
    out = set()
    for t in {b.table for b in doc.blocks if b.table}:
        named, columns = _table_counts(doc, t)
        for totals, parts in columns:
            if len(parts) > 1:
                out |= {(v, sum(parts, Decimal(0))) for v in named | set(totals) if v != sum(parts)}
    return out


_CRITERION = re.compile(r"\s*(?:점|%|회|분)?\s*(?:이상|이하|미만|초과)")


def _stat_match(text: str) -> re.Match[str] | None:
    """통계값이 적힌 곳. '평균이 4.0점 이상이면'처럼 기준을 말한 것은 뺀다."""
    for m in _STAT_TEXT.finditer(text):
        end = re.compile(r"[\d.]*").match(text, m.end()).end()  # type: ignore[union-attr]
        if not _CRITERION.match(text, end):
            return m
    return None


def statistic_places(doc: Document) -> list[tuple[str, str]]:
    """분석을 다시 하면 바뀌는 값이 있는 곳: (첫 Block.id, 설명). 표는 하나로 묶는다."""
    out = []
    tables: list[str] = []
    for b in doc.blocks:
        if b.table:
            if b.table not in tables:
                tables.append(b.table)
                heads = [c.text for c in doc.table(b.table) if c.row == 1]
                if any(_HEAD_STAT.search(h) or _HEAD_PERCENT.search(h) or "%" in h for h in heads):
                    cap = caption_of(doc, b.table)
                    out.append((b.id, cap.text if cap else f"표 {b.table[1:]}"))
        elif b.kind != "header":
            m = _stat_match(b.text)
            shares = [n for n in numbers(b.text) if family(n.unit) == "%" and not n.op and not re.match(r"[%\s]*신뢰", b.text[n.end :]) and not re.search(r"(?:회수|응답)[율률][^.]{0,6}$", b.text[: n.start])]
            if m:
                out.append((b.id, _around(b.text, *m.span())))
            elif shares:
                out.append((b.id, _around(b.text, shares[0].start, shares[0].end)))
    return out


def has_statistics(doc: Document) -> bool:
    """평균이나 검정값처럼 원자료 없이는 다시 구할 수 없는 값이 있는가."""
    for b in doc.blocks:
        if b.kind == "cell" and b.row == 1 and _HEAD_STAT.search(b.text):
            return True
        if b.kind not in ("cell", "header") and _stat_match(b.text):
            return True
    return False


def person_counts(doc: Document) -> dict[Decimal, list[str]]:
    """원고에 인원으로 적힌 값과 그 자리."""
    out: dict[Decimal, list[str]] = {}
    for b in doc.blocks:
        for n in block_numbers(doc, b):
            if n.role == "value" and family(n.unit) == PERSON:
                out.setdefault(n.value, []).append(b.id)
    return out
