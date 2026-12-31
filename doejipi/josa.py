"""바꾼 말 뒤의 조사를 맞춘다. "윈도우를"에서 낱말만 바꾸면 "환기창를"이 된다."""

from __future__ import annotations

import re
from dataclasses import replace

from .schema import Edit

_PAIRS = [("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"), ("이었", "였")]  # (받침 있음, 없음)
_JOSA = re.compile(
    r"(?:은|는|이|가|을|를)(?![가-힣])"
    r"|(?:과|와)(?=의|는|도|[^가-힣]|$)"
    r"|(?:으로|로)(?=의|서|써|는|도|부터|[^가-힣]|$)"
    r"|(?:이었|였)(?=다|고|던|으|습|지)"
)
_DIGITS = {**dict.fromkeys("036", "받침"), **dict.fromkeys("178", "ㄹ"), **dict.fromkeys("2459", "")}


def _final(text: str) -> str | None:
    """마지막 글자의 받침: "" 없음, "ㄹ", 그 밖의 "받침". 읽는 법을 알 수 없는 글자(영문, 괄호)는 None."""
    last = text[-1:]
    if last in ("%", "％"):
        return ""  # 퍼센트
    if "가" <= last <= "힣":
        return {0: "", 8: "ㄹ"}.get((ord(last) - ord("가")) % 28, "받침")
    return _DIGITS.get(last)


def _pick(pair: tuple[str, str], final: str) -> str:
    closed = final == "받침" or final == "ㄹ" and pair[0] != "으로"  # "서울로", "0.7로"
    return pair[0] if closed else pair[1]


def quote(word: str, josa: str) -> str:
    """「낱말」에 맞는 조사를 붙인다. josa는 "을"이나 "으로"처럼 받침이 있을 때의 꼴. 영문은 글자 이름으로 읽는다."""
    last = re.sub(r"[^\w%％]+$", "", word)[-1:]
    final = {"L": "ㄹ", "R": "ㄹ", "M": "받침", "N": "받침"}.get(last.upper()) or _final(last) or ""
    return f"「{word}」{_pick(next(p for p in _PAIRS if p[0] == josa), final)}"


def fit(text: str, e: Edit) -> Edit:
    """고친 말 바로 뒤의 조사가 새 말과 맞지 않으면 조사까지 함께 고친다."""
    m = _JOSA.match(text, e.end)
    old, new = _final(e.old), _final(e.new)
    if not m or old is None or new is None:
        return e
    pair = next(p for p in _PAIRS if m[0] in p)
    want = _pick(pair, new)
    if m[0] != _pick(pair, old) or m[0] == want:  # 원래 어긋나 있었으면 조사가 아닐 수 있어 건드리지 않는다
        return e
    return replace(e, end=m.end(), old=e.old + m[0], new=e.new + want)
