"""값을 바꿀 때 원문이 쓰던 숫자 표기를 지킨다."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal

from .context import Context, _touches, apply_text
from .find import _NATIVE_ONES, _NATIVE_TENS, Number, block_numbers, compatible, numbers
from .schema import Block, Edit, Issue

_ARABIC = re.compile(r"[-−]?(?:[\d,]+(?:\.\d+)?|\.\d+)")
_SINO = re.compile(r"[영공일이삼사오육칠팔구십백천만]+(?:점[영공일이삼사오육칠팔구]+)?")
_NATIVE = re.compile(rf"(?:{'|'.join(_NATIVE_TENS)})?(?:{'|'.join(_NATIVE_ONES)})?")
_REQUEST = re.compile(r"(?:(?P<arabic>아라비아\s*숫자|숫자)|(?P<sino>한자어(?:\s*수)?|한자어식)|(?P<native>고유어(?:\s*수)?|고유어식)|(?P<hangul>한글(?:\s*수)?))\s*(?:으)?로\s*(?:써|쓰(?!지)|적(?!지)|표기(?!하지\s*마)|통일|바꾸|바꿔|변경|고치(?!지)|고쳐(?!서는)|표시(?!하지|해서는)|나타내(?!지|서는))")
_NAMES = {"arabic": "아라비아 숫자", "sino": "한자어 수", "native": "고유어 수"}
_REFORMAT = re.compile(r"표기(?:법|\s*방식)?(?:를|을)?\s*(?:고치|고쳐|바꾸|바꿔|수정|변경|통일)")
_DIGITS = "영일이삼사오육칠팔구"


def _style(n: Number) -> str:
    if n.role != "value" or n.spoken:
        return ""
    text = "".join(n.text.split())
    if _ARABIC.fullmatch(text):
        return "arabic"
    if _SINO.fullmatch(text):
        return "sino"
    return "native" if text and _NATIVE.fullmatch(text) else ""


def _render(old: Number, value: Decimal, style: str) -> str:
    if style == "arabic":
        return format(value, ",f" if "," in old.text else "f")
    if not 0 <= value < 100_000_000:
        return ""
    whole = int(value)
    if style == "native":
        if whole != value or not 0 < whole < 100:
            return ""  # 고유어로 셀 수 없는 값에는 이 갈래를 강제하지 않는다
        tens, one = divmod(whole, 10)
        head = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")[tens]
        if old.unit:
            return ("스무" if whole == 20 else head) + ("", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")[one]
        return head + ("", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉")[one]

    def group(v: int) -> str:
        return "".join((_DIGITS[digit] if digit != 1 or not scale else "") + scale for c, scale in zip(f"{v:04d}", ("천", "백", "십", "")) if (digit := int(c)))

    big, small = divmod(whole, 10000)
    head = (((group(big) if big != 1 else "") + "만" if big else "") + group(small)) or "영"
    _, _, fraction = format(value, "f").partition(".")
    fraction = fraction.rstrip("0")
    return head + (" 점 " + "".join(_DIGITS[int(c)] for c in fraction) if fraction else "")


def keep_written_number(old: Number, digits: str, following: str, opinion: str) -> str:
    """코드가 옮기는 다시 분석한 값에도 같은 갈래를 쓴다."""
    style = _style(old)
    if style not in ("sino", "native") or any(m.lastgroup == "arabic" for m in _REQUEST.finditer(opinion)):
        return digits
    value = Decimal(digits.replace(",", "").replace("−", "-"))
    text = _render(old, value, style)
    if text and any(n.start == 0 and n.end == len(text) and n.value == value for n in numbers(text + following[:80])):
        return text
    return digits


def numeral_issues(ctx: Context, block: Block, edits: list[Edit], new_text: str) -> list[Issue]:
    before = block_numbers(ctx.doc, block)
    if not before:
        return []
    allowed = {m.lastgroup for m in _REQUEST.finditer(ctx.opinion.text)}
    reformat = _REFORMAT.search(ctx.opinion.text) is not None
    if "hangul" in allowed:
        allowed |= {"sino", "native"}
    after = block_numbers(ctx.doc, replace(block, text=new_text))
    shift, out = 0, []
    for e in sorted(edits, key=lambda x: (x.start, x.end)):
        s, z = e.start + shift, e.start + shift + len(e.new)
        shift += len(e.new) - len(e.old)
        old = [n for n in before if _touches(e, n.start, n.end)]
        new = [n for n in after if n.start < z and s < n.end]
        if len(old) != len(new):
            continue  # 대응하는 수가 어느 것인지 분명할 때만 지적한다
        for a, b in zip(old, new):
            one, two = _style(a), _style(b)
            if not one or not two or one == two or two in allowed or not compatible(a.unit, b.unit):
                continue
            if reformat and a.value == b.value:
                continue
            text = _render(a, b.value, one)
            if text and any(n.value == b.value and _style(n) == one for n in numbers(text + (" " + a.unit if a.unit else ""))):
                out.append(Issue("numeral_style", f"{block.id}의 원문은 「{a.text}」처럼 {_NAMES[one]}로 썼습니다. 새 값도 같은 방식(「{text}」)으로 써 주세요.", block.id))
    return out
