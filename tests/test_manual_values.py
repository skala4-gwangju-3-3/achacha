"""손으로 고쳐야 하는 자리도 확인된 값만 한 줄로 알려 준다."""

from pathlib import Path

import pytest
from samples import make
from test_agent import Fake, call, pieces
from test_flow import versions
from test_pipeline import text_of
from test_split_derived import TOTAL, TRIAL, edit, fix

from doejipi.docx_read import read_docx
from doejipi.flow import Flow, Team
from doejipi.schema import Opinion, parse_submission
from doejipi.server import result_view
from doejipi.verify import Context, check, recheck


@pytest.mark.parametrize("footnote_todo", [
    "계산 기록 각주의 보강 조건 평균을 정정한 표의 산술평균과 같게 고칩니다.",
    "계산 기록 각주의 보강 조건 평균을 정정된 평균으로 고칩니다.",
    "계산 기록 각주의 보강 조건 평균을 정정된 표의 평균 15.0 g로 고칩니다.",
    None,
], ids=["실측2", "실측3", "실측4", "할일-누락"])
def test_각주_할_일에_검증된_옛값과_새값을_한_줄로_보인다(footnote_todo, tmp_path):
    src = Path(__file__).parent / "realcases" / "1" / "원고.docx"
    doc = read_docx(src)
    feedback = "보강 조건 셋째 회차는 21 g입니다. 정정한 값으로 평균도 다시 내고, 표와 같은 평균을 옮긴 자리까지 확인하세요."
    targets = [TOTAL, "p3", "p14", "p16"]
    payload = fix("보강 조건 최대 가속도의 산술평균", "14.0 g", "15.0 g",
                  [edit(TRIAL, "18", "21", "feedback", "1번", "21 g"), *(edit(i, "14.0", "15.0", "calc", "calc1", "15") for i in targets)],
                  spots=[dict(spot_id="p9:7-11", answer="keep", reason="낙하 높이이므로 평균과 다릅니다."),
                         dict(spot_id="t1r3c2p0:0-2", answer="keep", reason="둘째 회차의 값입니다.")],
                  todos=[dict(text=footnote_todo, block_ids=["fn1p0"])] if footnote_todo else [])
    payload["changes"][0]["expressions"] = ["14.0g", "14.0"]
    payload["changes"].append(dict(what="셋째 회차 최대 가속도", old="18 g", new="21 g", expressions=["18"]))
    payload["spots"].append(dict(spot_id="fn1p0:18-22", answer="keep", reason="보강 평균을 옮긴 곳이지만 각주는 직접 못 고칩니다."))
    model = Fake(pieces(feedback), call("read", **{"from": "p0"}),
                 call("count", of="보강 조건 측정 회차", ids=[f"t1r{i}c1p0" for i in range(2, 5)]),
                 call("calc", expression="(10+14+21)/3", inputs=[dict(kind="block", ref="t1r2c2p0", value="10"), dict(kind="block", ref="t1r3c2p0", value="14"), dict(kind="feedback", ref="1번", value="21"), dict(kind="calc", ref="count1", value="3")]),
                 call("submit", **payload))
    flow = Flow(src, doc, workers=1)
    flow.run(Team(model), feedback)
    item, r = flow.ready("o1")
    assert r.status == "fix" and len(r.submission.edits) == 5, r.issues
    todo, = r.submission.todos
    text = todo.text
    assert text.count("14.0 g") == text.count("15.0 g") == 1
    assert todo.block_ids == ["fn1p0"]
    assert result_view(doc, r, item)["todos"][0]["text"] == text
    assert recheck(r.context, r).submission.todos == [todo]
    report = flow.finish(tmp_path / "out", versions(flow)).report
    assert text in text_of(report)


def test_각주에_남은_값의_원자료가_없으면_할_일에_새_값을_넣지_않는다():
    doc = make([("para", "결과를 확인하였다."), ("footnote", "평균은 14.0 g이었다.")])
    ctx = Context(doc, Opinion("o1", "빠진 원자료로 각주의 평균을 다시 계산하세요."))
    original = "원자료를 확인해 각주에 옮긴 평균을 고쳐 주세요."
    sub = parse_submission(dict(decision="student", reanalysis=True, reason="빠진 원자료가 필요합니다.",
                                changes=[dict(what="평균", old="14.0 g", new="15.0 g")],
                                todos=[dict(text=original, block_ids=["fn1p0"])]))
    checked = check(ctx, sub)
    assert not checked.issues
    assert [t.text for t in checked.submission.todos if not t.auto] == [original]
    assert not any("15.0" in t.text for t in checked.submission.todos)


def test_각주에_쓰라고_선언만_한_출처_없는_새_값은_붙이지_않는다():
    doc = make([("para", "기존 시험 최대 가속도 값은 14.0 g이다."), ("footnote", "최대 가속도는 14.0 g이다.")])
    ctx = Context(doc, Opinion("o1", "각주의 값을 확인하세요."))
    original = "각주의 값을 확인해 주세요."
    sub = parse_submission(dict(decision="student", reanalysis=False, reason="측정 기록이 필요합니다.",
                                changes=[dict(what="최대 가속도", old="14.0 g", new="15.0 g")],
                                todos=[dict(text=original, block_ids=["fn1p0"])]))
    checked = check(ctx, sub)
    assert not checked.issues and [t.text for t in checked.submission.todos] == [original]
