"""같은 값인지와 별도로 기존 원고의 수 표기 방식을 확인한다."""

from pathlib import Path

import pytest
from samples import make
from test_agent import Fake, call
from test_split_derived import edit, fix

from doejipi.agent import solve
from doejipi.docx_read import read_docx
from doejipi.find import find_spots
from doejipi.schema import Opinion, parse_submission
from doejipi.verify import Context, check


def test_순매출의_삼십을_스물다섯이_아닌_이십오로_고쳐_다시_낸다():
    doc = read_docx(Path(__file__).parent / "realcases" / "2" / "원고.docx")
    o = Opinion("o1", "증가율 계산을 다시 보세요. 순매출 표의 전년 대비 증감률이 기준입니다. 같은 증가율을 쓴 곳도 맞춰 주세요.")
    edits = [edit(i, "30", "25", "calc", "calc1", "25") for i in ("t1r3c3p0", "p9", "p12")]
    payload = fix("순매출 증가율", "30%", "25%", [*edits, edit("p3", "삼십", "스물다섯", "calc", "calc1", "25")])
    payload["spots"] = [dict(spot_id=s.id, answer="keep", reason="순매출이 아니라 할인율입니다.")
                        for s in find_spots(doc, parse_submission(payload).changes)[0] if s.block_id not in {e["block_id"] for e in payload["edits"]}]
    good = {**payload, "edits": [*edits, edit("p3", "삼십", "이십오", "calc", "calc1", "25")]}
    model = Fake(call("read", **{"from": "p0"}), call("calc", expression="(100-80)/80*100", inputs=[
        dict(kind="block", ref="t1r3c2p0", value="100"), dict(kind="block", ref="t1r2c2p0", value="80")]),
        call("submit", **payload), call("submit", **good))
    r = solve(model, doc, o)
    assert r.status == "fix", r.issues
    assert [(e.old, e.new) for e in r.submission.edits if e.block_id == "p3"] == [("삼십", "이십오")]
    submits = [c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit"]
    assert len(submits) == 2 and "한자어 수로" in submits[0] and "「이십오」" in submits[0] and submits[1] == "통과"


@pytest.mark.parametrize(("old", "new", "extra", "style_issue"), [
    ("삼십", "25", "", True), ("30", "이십오", "", True),
    ("서른", "이십오", "", True), ("서른", "스물다섯", "", False),
    ("삼십", "25", "숫자로 쓰세요.", False), ("30", "이십오", "한글 수로 쓰세요.", False),
    ("삼십", "25", "숫자로 쓰지 마세요.", True),
])
def test_수의_갈래는_명시적으로_표기를_바꾸라고_했을_때만_바꾼다(old, new, extra, style_issue):
    doc = make([("para", f"관람객은 {old} 명이다.")])
    ctx = Context(doc, Opinion("o1", f"관람객은 25명입니다. {extra}"), read={"p0"})
    r = check(ctx, parse_submission(fix("관람객", "30명", "25명", [dict(block_id="p0", old=old, new=new)])))
    assert {i.code for i in r.issues} == ({"numeral_style"} if style_issue else set())
