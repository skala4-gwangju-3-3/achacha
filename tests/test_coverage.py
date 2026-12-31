"""긴 원고에서 읽은 범위와 수정안 검증을 따로 본다."""

from dataclasses import replace

import docx
import pytest
from samples import make
from test_agent import Fake, call, pieces
from test_flow import Critic, versions
from test_pipeline import text_of
from test_split_derived import fix

from doejipi.agent import solve
from doejipi.context import Context
from doejipi.coverage import missing, unread_notice
from doejipi.docx_read import read_docx
from doejipi.flow import FinalizeError, Flow, Team
from doejipi.schema import Opinion, parse_submission
from doejipi.server import result_view, step_view
from doejipi.verify import recheck


def long_draft(count):
    items = [
        ("heading", "Introduction"), ("para", "H1: A measures discernment and H1b; it defines the hypothesis."),
        ("heading", "Measures"), ("para", "Discernment is the DV for H1a."), ("para", "The analytic sum is the DV for H1b."),
        ("heading", "Conclusions"), ("para", "Nationally-representative Kuwaiti respondents described the service."),
        ("heading", "Discussion"), ("para", "웨이팅 시간을 분석했습니다."),
        ("para", "Sampling quality was graded X7."),
        ("heading", "Results"),
        *(("para", "중립적인 원고 문장을 길게 씁니다. 외부에서 확인한 내용과 비교한 결과를 같은 과정으로 다음 문단에도 남깁니다. " * 5) for _ in range(count)),
        ("heading", "References*"), ("para", "A citation list without relevant terms."),
        ("heading", "감사의 글"), ("para", "도와주신 분들에게 감사를 전합니다."),
    ]
    return make(items)


@pytest.mark.parametrize("count", [0, 600])
def test_범위를_못박으면_Measures와_보존할_H1만_읽고_통과한다(count):
    doc = long_draft(count)
    opinion = Opinion("o1", "H1 가설 문장에 맞춰 Measures의 DV 참조를 두 곳 바꾸세요. H1a는 H1b, H1b는 H1a입니다. 가설 문장은 그대로 두세요.")
    changes = [dict(what="DV", old="H1a", new="H1b"), dict(what="DV", old="H1b", new="H1a")]
    edits = [dict(block_id="p3", old="H1a", new="H1b"), dict(block_id="p4", old="H1b", new="H1a")]
    payload = fix("DV", "H1a", "H1b", edits, spots=[dict(spot_id=f"p1:{doc.get('p1').text.index('H1b')}-{doc.get('p1').text.index('H1b')+3}", answer="keep", reason="가설 문장 자체의 참조입니다.")])
    payload["changes"] = changes
    model = Fake(call("read", section="Measures"), call("submit", **payload), call("read", unread=True), call("submit", **payload))
    r = solve(model, doc, opinion)
    assert r.status == "fix", r.issues
    assert len(model.seen) == 4 and r.context.read == {"p1", "p2", "p3", "p4"}
    assert "Introduction" in r.steps[1]["calls"][0]["result"] and "References" not in r.steps[1]["calls"][0]["result"]


@pytest.mark.parametrize("count", [0, 600])
def test_결론_대표성_표현은_다른_본문을_읽지_않고_지운다(count):
    doc = long_draft(count)
    payload = fix("표본 대표성", "Nationally-representative", "", [dict(block_id="p6", old="Nationally-representative Kuwaiti", new="Kuwaiti")])
    r = solve(Fake(call("read", section="Conclusions"), call("submit", **payload)), doc, Opinion("o1", "편의표집이므로 결론에서 ‘전국 대표 표본’이라는 표현을 빼 주세요."))
    assert r.status == "fix" and r.attempts == 1 and len(r.steps) == 2
    assert r.context.read == {"p5", "p6"}


def test_유지할_문장의_인용을_고칠_낱말로_넓히지_않는다():
    drop = "Trainers encouraged practice, relying on the trainer’s judgment."
    doc = make([("heading", "Interventions"), ("para", "The trainer assisted. Practice relied on the trainer’s expertise. " + drop),
                ("heading", "Discussion"), ("para", "A different example used the trainer’s judgment.")])
    feedback = "Interventions에서 중복 문장을 지우고 첫 문장(끝이 “the trainer’s expertise.”)만 남기세요."
    payload = fix("중복 문장", drop, "", [dict(block_id="p1", old=" " + drop, new="")])
    r = solve(Fake(call("read", section="Interventions"), call("submit", **payload)), doc, Opinion("o1", feedback))
    assert r.status == "fix" and r.attempts == 1 and len(r.steps) == 2
    assert r.submission.edits[0].old.strip() == drop


@pytest.mark.parametrize("count", [0, 600])
def test_find로_전역을_찾은_기호는_다른_절을_읽지_않아도_된다(count):
    doc = long_draft(count)
    payload = fix("검사 기호", "X7", "Y7", [dict(block_id="p9", old="X7", new="Y7")])
    r = solve(Fake(call("find", changes=payload["changes"]), call("submit", **payload)), doc, Opinion("o1", "검사 기호 X7을 Y7로 바꾸세요."))
    assert (r.status, r.attempts, len(r.steps)) == ("fix", 1, 2)
    assert not r.context.read and r.context.searched == {"x7"}


def test_OCR_요약의_두_자리는_제목_계층이_어긋나도_읽은_두_자리로_확인한다():
    doc = make([("heading", "요약"), ("heading", "I. 서 론"), ("para", "명목소득대처율은 43%다."),
                ("para", "명목소득대체융 인하를 중단한다."), ("heading", "본문"), ("para", "명목소득대체융 인상 효과를 분석하였다.")])
    feedback = "워드 변환본의 요약에서 “명목소득대처율”과 “명목소득대체융 인하”는 OCR이 잘못 읽은 것입니다. 두 자리에 “명목소득대체율”을 넣고 40%와 43%는 그대로 두세요."
    payload = fix("오기", "명목소득대처율", "명목소득대체율", [dict(block_id="p2", old="명목소득대처율", new="명목소득대체율"), dict(block_id="p3", old="명목소득대체융", new="명목소득대체율")],
                  spots=[dict(spot_id="p5:0-7", answer="keep", reason="요약의 두 자리 밖에 있습니다.")])
    payload["changes"][0]["expressions"] = ["명목소득대체융"]
    r = solve(Fake(call("read", ids=["p2", "p3"]), call("submit", **payload)), doc, Opinion("o1", feedback))
    assert r.status == "fix" and r.attempts == 1 and not r.issues
    assert r.context.read == {"p2", "p3"}


@pytest.mark.parametrize(("full", "open_scope"), [(True, False), (False, False), (True, True)])
def test_같은_요약의_오기와_검색한_변형은_전역_읽기를_요구하지_않는다(full, open_scope):
    doc = make([("heading", "요약"), ("heading", "I. 서 론"), ("para", "술산크레딧 산입기간 확대"), ("para", "군복무크레딧은 별도 제도다."),
                ("heading", "본문"), ("para", "술산크레딧은 요약 밖의 오기다.")])
    feedback = "같은 요약의 “술산크레딧 산입기간 확대”를 “출산크레딧 산입기간 확대”로 정리해 주세요. 군복무크레딧은 별도 제도입니다."
    if open_scope:
        feedback = feedback.replace("확대”를", "확대” 등 비슷한 표현을")
    payload = fix("오기", "술산크레딧 산입기간 확대", "출산크레딧 산입기간 확대", [dict(block_id="p2", old="술산크레딧", new="출산크레딧")],
                  spots=[dict(spot_id="p3:0-6", answer="keep", reason="별도 제도입니다."), dict(spot_id="p5:0-5", answer="keep", reason="요약 밖의 다른 표현입니다.")])
    payload["changes"][0]["expressions"] = ["술산크레딧", "군복무크레딧"]
    search = payload["changes"] if full else [{**payload["changes"][0], "expressions": []}]
    r = solve(Fake(call("find", changes=search), call("submit", **payload)), doc, Opinion("o2", feedback))
    first = r.steps[1]["calls"][0]["result"]
    assert (first == "통과") == (full and not open_scope)
    if not (full and not open_scope):
        assert "아래 범위가 남았습니다" in first


@pytest.mark.parametrize(("feedback", "required"), [
    ('그 한 곳의 표현을 “지원 집단”으로 수정하세요.', {"p1"}),
    ('그 한 곳의 표현을 “지원 집단”으로 수정하세요. 비슷한 표현도 살피세요.', {"p0", "p1", "p2"}),
    ('원고 전체의 표현을 살피세요. 그 한 곳의 표현을 “지원 집단”으로 수정하세요.', {"p0", "p1", "p2"}),
    ('여러 사례를 검토하고 그 한 곳의 표현을 “지원 집단”으로 수정하세요.', {"p0", "p1", "p2"}),
    ('“그 한 곳의 표현을”이라는 인용의 범위를 확인하고 원고의 용어를 수정하세요.', {"p0", "p1", "p2"}),
])
def test_그_한_곳의_표현은_지목한_한_문단만_읽는다(feedback, required):
    doc = make([("heading", "결과"), ("para", "모든 교육 집단에서 비슷했습니다."),
                ("para", "집단마다 경향이 비슷했습니다.")])
    sub = parse_submission(fix("비교 대상", "교육 집단", "지원 집단", [
        dict(block_id="p1", old="교육 집단", new="지원 집단")]))
    assert {b.id for b in missing(Context(doc, Opinion("o1", feedback)), sub, None)} == required


@pytest.mark.parametrize("count", [0, 600])
def test_열린_용어는_본문을_요구하고_남은_자리부터만_읽는다(count):
    doc = long_draft(count)
    payload = fix("용어", "웨이팅 시간", "대기 시간", [dict(block_id="p8", old="웨이팅 시간", new="대기 시간")])
    model = Fake(call("find", changes=payload["changes"]), call("submit", **payload), call("read", unread=True), call("read", unread=True), call("submit", **payload))
    r = solve(model, doc, Opinion("o1", "웨이팅 시간 등 비슷한 말을 대기 시간으로 통일하세요."))
    why = r.steps[1]["calls"][0]["result"]
    assert "아래 범위가 남았습니다" in why and "Results" in why and "References" not in why and "감사의 글" not in why
    assert len(model.seen) <= 12 and r.status == "fix"
    if count:
        assert any(i.code == "unread_kept" for i in r.issues)
        assert "p10" in r.context.read and "p8" in r.context.read
        for name in ("References*", "감사의 글"):
            assert next(b.id for b in doc.blocks if b.text == name) not in r.context.read
        assert r.steps[2]["calls"][0]["result"] != r.steps[3]["calls"][0]["result"]
    else:
        assert not r.issues and "남은 곳은 없습니다" in r.steps[3]["calls"][0]["result"]


@pytest.mark.parametrize("count", [1, 600])
def test_읽기_차례가_끝나면_검증한_수정과_절_이름을_보고와_이어하기에_남긴다(tmp_path, count):
    src = tmp_path / "보고서.docx"
    d = docx.Document()
    d.add_heading("Measures", level=1)
    d.add_paragraph("웨이팅 시간을 분석했습니다.")
    d.add_heading("Discussion", level=1)
    d.add_heading("아주 긴 하위 절 이름은 이 경고에 그대로 노출하지 않는다", level=2)
    for _ in range(count):
        d.add_paragraph("상관없는 본문입니다. " * 30)
    d.add_heading("기관 이름을 포함한 아주 긴 연구 자료 설명과 그 밖의 상세 항목", level=1)
    d.add_paragraph("읽지 않은 자료입니다.")
    d.add_heading("Appendix", level=1)
    d.add_paragraph("용어를 더 읽을 자리입니다.")
    d.add_heading("References", level=1)
    d.add_paragraph("인용 목록입니다.")
    d.save(src)
    doc = read_docx(src)
    near = next(b for b in doc.blocks if "웨이팅" in b.text)
    feedback = "웨이팅 시간 등 비슷한 말을 대기 시간으로 통일하세요."
    good = fix("용어", "웨이팅 시간", "대기 시간", [dict(block_id=near.id, old="웨이팅 시간", new="대기 시간")])
    model = Fake(pieces(feedback), call("read", section="Measures"), call("submit", **good), call("outline"))
    flow = Flow(src, doc, workers=1)
    flow.run(Team(model, Critic()), feedback)
    item, r = flow.ready("o1")
    assert r.status == "fix" and r.reviewed and len(model.seen) - 1 <= 12
    message = next(t.text for t in r.submission.todos if "끝까지 읽지 못했습니다" in t.text)
    if count >= 600:
        assert "Discussion" in message and "…」 외 1곳" in message and len(message) <= 105
    assert "References" not in message and "긴 하위 절 이름" not in message
    view = result_view(doc, r, item)
    assert any(t["text"] == message for t in view["todos"])
    step = next(s for s in r.steps if any(c["tool"] == "submit" for c in s["calls"]))
    assert step_view(doc, step)["calls"][0]["detail"] == [message]
    resume = tmp_path / "이어하기.zip"
    flow.save(resume)
    loaded = Flow.load(resume, tmp_path / "열린 원고.docx")
    # 화면에 보이는 상위 절 이름이 같아도 실제 미확인 자리 목록이 바뀌면 다시 검사한다.
    restored = loaded.items["o1"].result
    unread = next(i for i in restored.issues if i.code == "unread_kept")
    changed = replace(restored.context, read={*restored.context.read, unread.related[1]})
    verify = recheck(changed, restored)
    assert verify.unread.text == message and any(i.code == "unread" for i in verify.issues)
    legacy_message = unread_notice([doc.get(i) for i in unread.related], compact=False)
    legacy = replace(restored, issues=[replace(unread, message=legacy_message, related=[])],
                     submission=replace(restored.submission, todos=[replace(t, text=legacy_message) if t.text == message else t for t in restored.submission.todos]))
    assert not recheck(restored.context, legacy).issues
    out = loaded.finish(tmp_path / "approved", versions(loaded))
    assert len(out.edits) == 1 and message in text_of(out.report)
    assert not loaded.finish(tmp_path / "not-approved", {}).edits
    # 안내를 잃었거나 출처 없는 수로 바뀐 저장 답을 마무리에서 받지 않는다.
    loaded.items["o1"].result.submission.todos.clear()
    with pytest.raises(FinalizeError, match="범위가 남았습니다"):
        loaded.finish(tmp_path / "missing-warning", versions(loaded))
    assert not (tmp_path / "missing-warning").exists()
    loaded.items["o1"].result.submission.todos = list(r.submission.todos)
    e = loaded.items["o1"].result.submission.edits[0]
    loaded.items["o1"].result.submission.edits = [replace(e, new="대기 98765분")]
    with pytest.raises(FinalizeError):
        loaded.finish(tmp_path / "bad-source", versions(loaded))
    assert not (tmp_path / "bad-source").exists()
