"""모델이 조각을 잘못 나누거나 검토를 끝내지 못해도 이미 반영됐다고 하지 않는다."""

from pathlib import Path
from threading import Event

import docx
import pytest
from samples import make
from test_agent import Fake, call as payload_call, pieces
from test_docx import add_part, p, r
from test_flow import Critic, say, versions
from test_pipeline import text_of

from doejipi.agent import solve
from doejipi.docx_read import read_docx
from doejipi.docx_write import accept_all
from doejipi.flow import FinalizeError, Flow, FlowError, Team
from doejipi.models import ModelError
from doejipi.schema import Opinion
from doejipi.tools import Tools
from doejipi.verify import Context, check

TRIAL, TOTAL = "t1r4c2p0", "t1r5c2p0"
SET = "보강 조건 셋째 회차는 21 g입니다."
AVG = "정정한 값으로 평균도 다시 내세요."
COPY = "같은 평균을 옮긴 자리까지 확인하세요."
COPIES = ["표의 보강 조건 최대 가속도는 평균 14.0 g였다.", "표의 보강 조건 평균은 14.0 g로 집계되었다.", "표에서 보강 조건의 평균 14.0 g를 결론에 옮겼다."]


def call(tool, **args):
    return say({"calls": [{"tool": tool, "args": args}]})


def already(*quotes, **fields):
    return {"decision": "already", "reason": "표와 글을 대조했습니다.", "quotes": [{"block_id": i, "text": text} for i, text in quotes], **fields}


def edit(i, old, new, kind, ref, value):
    return {"block_id": i, "old": old, "new": new, "sources": [{"kind": kind, "ref": ref, "value": value}]}


def fix(what, old, new, edits, **rest):
    return dict(decision="fix", reason="표와 글을 맞췄습니다.", ways=["확인한 값으로 맞춥니다."], changes=[dict(what=what, old=old, new=new)], edits=edits, **rest)


@pytest.fixture
def trials(tmp_path):
    path = tmp_path / "회차.docx"
    d = docx.Document()
    for text in [*COPIES, "낙하 높이는 14.0 cm로 고정하였다.", "표 1. 보강 조건별 최대 가속도"]:
        d.add_paragraph(text)
    ref = docx.oxml.OxmlElement("w:footnoteReference")
    ref.set(docx.oxml.ns.qn("w:id"), "1")
    d.paragraphs[1].add_run()._r.append(ref)
    t = d.add_table(rows=0, cols=2)
    for line in [("회차", "최대 가속도 (g)"), ("첫째", "10"), ("둘째", "14"), ("셋째", "18"), ("산술평균", "14.0")]:
        a, b = t.add_row().cells
        a.text, b.text = line
    d.save(path)
    add_part(path, "footnotes.xml", ("footnotes", f'<w:footnote w:id="1">{p(r("기록: 보강 조건의 평균 14.0 g는 표에서 옮겼다."))}</w:footnote>'), "footnotes", "footnotes")
    return path


@pytest.mark.parametrize("when", ["sibling", "later", "parallel", "unresolved"])
def test_회차가_바뀌면_이미_맞던_평균을_다시_풀고_옛_평균을_쓰지_않는다(trials, tmp_path, when):
    doc = read_docx(trials)
    copied = [b for b in doc.blocks if b.text in COPIES]
    foot = next(b for b in doc.blocks if b.kind == "footnote")
    prep = Event()
    starts = []
    seen = []
    notes = [SET, AVG, COPY] if when == "sibling" else [SET, AVG]
    feedback = ("1. " + " ".join(notes)) if when in ("sibling", "later") else f"1. {SET}\n2. {AVG}"
    lagging = ("o1-2" if when in ("sibling", "later") else "o2")
    keep_trial = dict(spot_id="t1r3c2p0:0-2", answer="keep", reason="평균이 아닌 둘째 회차의 값입니다.")

    class Model:
        name = "fake"

        def complete(self, system, messages):
            head, last = messages[0]["content"], messages[-1]["content"]
            mine = head.split("</의견>")[0]
            if "<피드백>" in head:
                return say(pieces(*notes))
            if SET in mine:
                if when == "later" and "<답 번호" not in head:
                    return call("submit", decision="ask", reason="셋째 회차의 값을 확인해야 합니다.", question="보강 조건 셋째 회차에 어떤 값을 적을까요?", ways=["원고 값 그대로", "정정한 값"])
                if when in ("parallel", "unresolved"):
                    assert prep.wait(3)
                return call("submit", **fix("셋째 회차의 최대 가속도", "18", "21", [edit(TRIAL, "18", "21", "feedback", "o1", "21 g")]))
            if len(messages) == 1:
                starts.append(head)
            if "→ 「21」" not in head:
                if len(messages) == 1:
                    prep.set()
                return call("submit", **already((copied[0].id, copied[0].text)))
            if when == "unresolved":
                raise ModelError("일부 의견 모의 실패")
            if len(messages) == 1:
                return call("submit", **already((copied[0].id, copied[0].text)))
            if "입력 값으로 다시 계산한 값" in last or "옮긴 평균이" in last:
                seen.append(last)
                return call("count", of="회차 수", ids=[f"t1r{i}c1p0" for i in range(2, 5)])
            if "count1:" in last:
                return call("calc", expression="(10+14+21)/3", inputs=[
                    *[dict(kind="block", ref=f"t1r{i}c2p0", value=x) for i, x in zip(range(2, 5), ["10", "14", "21"])],
                    dict(kind="calc", ref="count1", value="3"),
                ])
            if COPY in mine:
                assert "→ 「15.0」" in head
                assert "검사에서 걸렸습니다" not in last, last
                kept = [keep_trial, dict(spot_id=f"{TOTAL}:0-4", answer="keep", reason="표의 평균은 앞 의견이 이미 고쳤습니다.")]
                return call("submit", **fix("보강 조건 평균", "14.0 g", "15.0 g", [edit(b.id, "14.0", "15.0", "block", TOTAL, "15.0") for b in copied], spots=kept, todos=[{"text": "각주에 옮긴 평균을 직접 고치기", "block_ids": [foot.id]}]))
            assert "calc1:" in last, last
            targets = [TOTAL] if when == "sibling" else [TOTAL, *(b.id for b in copied)]
            spots = []
            if when == "sibling":
                spots = [dict(spot_id=f"{b.id}:{b.text.index('14.0')}-{b.text.index('14.0') + 4}", answer="keep", reason="같은 항목의 뒤 의견에서 고칠 자리입니다.") for b in [*copied, foot]]
            return call("submit", **fix("보강 조건 평균", "14.0 g", "15.0 g", [edit(i, "14.0", "15.0", "calc", "calc1", "15.0") for i in targets], spots=[keep_trial, *spots]))

    flow, team = Flow(trials, doc), Team(Model())
    flow.run(team, feedback)
    first = "o1-1" if when in ("sibling", "later") else "o1"
    if when == "later":
        assert flow.items[lagging].result.status == "already"
        assert flow.say(team, first, "professor", SET) == [first, lagging]
    if when == "unresolved":
        assert flow.items[lagging].result.status == "unsolved" and len(starts) == 2
        with pytest.raises(FinalizeError, match="표가 맞지 않습니다"):
            flow.finish(tmp_path / "not-written", versions(flow, first))
        assert not (tmp_path / "not-written").exists()
        return
    assert all(x.result.status == "fix" for x in flow.items.values())
    assert len(starts) == 2 and ("앞에서 낸 답" in starts[1]) == (when != "sibling")
    assert len(seen) == (2 if when == "sibling" else 1) and "입력 값" in seen[0]
    assert flow.items[lagging].leans == {first: flow.items[first].version}
    with pytest.raises(FlowError, match="함께 승인"):
        flow.finish(tmp_path / "missing-source", versions(flow, lagging))
    with pytest.raises(FinalizeError, match="표가 맞지 않습니다"):
        flow.finish(tmp_path / "missing-mean", versions(flow, first))
    if when == "sibling":
        with pytest.raises(FinalizeError, match="옛값이 남아") as failed:
            flow.finish(tmp_path / "missing-copies", versions(flow, first, lagging))
        assert failed.value.block in {b.id for b in copied}
        assert failed.value.opinions == [first, lagging]
        assert "돌려보내 이 자리도 고치게" in str(failed.value) and "반영하지 않기" in str(failed.value)
        assert not (tmp_path / "missing-copies").exists()
        assert not flow.finish(tmp_path / "skip-table", {}).edits
    outcome = flow.finish(tmp_path / "out", versions(flow))
    accept_all(outcome.revised, tmp_path / "applied.docx")
    new = read_docx(tmp_path / "applied.docx")
    assert new.get(TRIAL).text == "21" and new.get(TOTAL).text == "15.0"
    assert all("15.0 g" in new.get(b.id).text for b in copied) and "14.0 cm" in new.get("p3").text
    report = text_of(outcome.report)
    assert "14.0 g" in new.get(foot.id).text and "각주" in report and "직접 고" in report


def test_표의_셈과_본문의_사본은_파일을_만들기_전에_제출에서_돌려보낸다(trials):
    doc = read_docx(trials)
    copied = [b for b in doc.blocks if b.text in COPIES]
    foot = next(b for b in doc.blocks if b.kind == "footnote")
    feedback = f"{SET} 평균과 옮겨 쓴 곳을 모두 고치세요."
    raw = edit(TRIAL, "18", "21", "feedback", "o1", "21 g")
    first = fix("셋째 회차의 최대 가속도", "18", "21", [raw])
    keep = [dict(spot_id="t1r3c2p0:0-2", answer="keep", reason="평균이 아닌 둘째 회차의 값입니다.")]
    skipped = [dict(spot_id=f"{b.id}:{b.text.index('14.0')}-{b.text.index('14.0')+4}", answer="keep", reason="지금 표의 값을 옮겨 둔 곳입니다.") for b in copied]
    table = edit(TOTAL, "14.0", "15.0", "calc", "calc1", "15.0")
    mean_only = fix("보강 조건 평균", "14.0 g", "15.0 g", [raw, table], spots=[*keep, *skipped])
    both = fix("보강 조건 평균", "14.0 g", "15.0 g", [raw, table, *(edit(b.id, "14.0", "15.0", "calc", "calc1", "15.0") for b in copied)], spots=keep,
               todos=[dict(text="각주에 옮긴 평균은 직접 고치세요.", block_ids=[foot.id])])
    # calc는 아직 원문에 없는 21을 교수 피드백에서 가져오며, 나눌 회차 수 역시 코드가 센다.
    m = Fake(
        call("submit", **first).text,
        call("count", of="회차 수", ids=[f"t1r{i}c1p0" for i in range(2, 5)]).text,
        call("calc", expression="(10+14+21)/3", inputs=[dict(kind="block", ref="t1r2c2p0", value="10"), dict(kind="block", ref="t1r3c2p0", value="14"), dict(kind="feedback", ref="o1", value="21 g"), dict(kind="calc", ref="count1", value="3")]).text,
        call("submit", **mean_only).text, call("submit", **both).text,
    )
    r = solve(m, doc, Opinion("o1", feedback))
    submits = [x["result"] for s in r.steps for x in s["calls"] if x["tool"] == "submit"]
    assert r.status == "fix" and len(submits) == 3, (submits, r.issues)
    assert "입력 값으로 다시 계산한 값" in submits[0]
    assert all(b.id in submits[1] for b in copied) and "옛값이 남아 있습니다" in submits[1]
    assert submits[2] == "통과"


@pytest.mark.parametrize("record", ["1차", "5차", "5차-평균만"])
def test_각주_때문에_계산한_값을_모두_학생에게_넘기면_수정안을_다시_받는다(record):
    doc = read_docx(Path(__file__).parent / "realcases" / "1" / "원고.docx")
    opinion = Opinion("o1", f"{SET} 정정한 값으로 평균도 다시 내고, 표와 같은 평균을 옮긴 자리까지 확인하세요.")
    targets = {TRIAL: "0-2", TOTAL: "0-4", "p3": "57-61", "p14": "13-17", "p16": "12-16", "fn1p0": "18-22"}
    changes = [dict(what="보강 조건 셋째 회차 최대 가속도", old="18 g", new="21 g", expressions=["18"], is_count=False),
               dict(what="보강 조건 최대 가속도의 산술평균", old="14.0 g", new="15.0 g", expressions=["14.0g", "14.0"], is_count=False)]
    keep = [dict(spot_id="p9:7-11", answer="keep", reason="보강 조건 가속도가 아닌 낙하 높이입니다."),
            dict(spot_id="t1r3c2p0:0-2", answer="keep", reason="셋째가 아닌 둘째 회차의 측정값입니다.")]
    reasons = ["의견에서 정정한 셋째 회차 값으로 바꿔야 합니다.", "정정된 회차 값으로 산술평균을 다시 계산해야 합니다.",
               "보강 조건 평균을 정정된 표의 평균으로 바꿔야 합니다.", "표의 보강 조건 평균을 옮긴 자리입니다.",
               "표의 보강 조건 평균을 옮긴 자리입니다.", "표의 보강 조건 평균을 옮긴 각주이며 직접 수정할 수 없습니다."]
    recalc = [dict(spot_id=f"{i}:{span}", answer="recalc", reason=reason) for (i, span), reason in zip(targets.items(), reasons, strict=True)]
    recorded = dict(decision="student", reason="표와 본문의 평균뿐 아니라 같은 평균을 옮긴 각주도 고쳐야 합니다. 각주는 직접 수정할 수 없어 학생이 반영해야 합니다.",
                    changes=changes, spots=[*recalc, *keep], reanalysis=True,
                    todos=[dict(text="표 1의 셋째 회차를 의견에서 정정한 21 g으로 바꾸고, 회차별 값으로 다시 계산한 평균 15.0 g을 표와 초록, 결과, 결론 및 각주에 반영합니다.", block_ids=list(targets))])
    if record != "1차":
        recorded["changes"] = []
        recorded["reason"] = "표의 정정값과 새 평균을 옮길 곳을 확인했지만, 각주는 직접 고칠 수 없습니다. 새 평균은 표의 나머지 회차 값과 교수님이 주신 정정값으로 계산했습니다."
        recorded["reanalysis"] = False
        recorded["todos"][0]["text"] = "표 1의 셋째 회차를 교수님이 주신 21 g으로 정정하고, 표의 나머지 회차 값과 함께 계산한 산술평균 15.0 g을 표에 반영합니다. 같은 평균을 옮긴 초록, 결과와 해석, 결론과 각주도 15.0 g으로 바꿉니다."
    if record == "5차-평균만":
        # 알려 준 회차의 recalc를 빼도 계산의 수치와 평균 사본을 연결해야 한다.
        recorded["spots"] = [a for a in recorded["spots"] if a["spot_id"] not in (f"{TRIAL}:0-2", f"{TOTAL}:0-4")]
    done = dict(decision="fix", reason="셋째 회차와 산술평균을 정정했습니다.", changes=changes, ways=["표와 옮겨 적은 평균을 함께 맞춥니다."], spots=keep,
                edits=[edit(TRIAL, "18", "21", "feedback", "1번", "21 g"), *(edit(i, "14.0", "15.0", "calc", "calc1", "15.0 g") for i in [TOTAL, "p3", "p14", "p16"])],
                todos=[dict(text="각주에 적힌 평균도 15.0 g으로 고쳐 주세요.", block_ids=["fn1p0"])])
    model = Fake(payload_call("read", ids=list(targets)),
                 payload_call("count", of="보강 조건 측정 회차", ids=[f"t1r{i}c1p0" for i in range(2, 5)]),
                 payload_call("calc", expression="(10+14+21)/3", inputs=[dict(kind="block", ref="t1r2c2p0", value="10"), dict(kind="block", ref="t1r3c2p0", value="14"), dict(kind="feedback", ref="1번", value="21"), dict(kind="calc", ref="count1", value="3")]),
                 payload_call("submit", **recorded), payload_call("submit", **done))
    r = solve(model, doc, opinion)
    assert r.status == "fix", r.issues
    submits = [c["result"] for s in r.steps for c in s["calls"] if c["tool"] == "submit"]
    assert len(submits) == 2 and "새 값을 이미 구했습니다" in submits[0] and submits[1] == "통과"
    assert {e.block_id for e in r.submission.edits} == set(targets) - {"fn1p0"}
    assert any(t.block_ids == ["fn1p0"] for t in r.submission.todos)


def test_수치가_있어도_표본을_빼고_다시_분석할_때는_학생에게_맡긴다():
    from samples import survey
    from doejipi.schema import parse_submission

    doc = survey()
    ctx = Context(doc, Opinion("o1", "시범 운영 학생을 빼고 113명으로 다시 분석하세요."))
    sub = parse_submission(dict(decision="student", reason="원자료가 필요합니다.", reanalysis=True,
                                changes=[dict(what="분석 인원", old="118명", new="113명", is_count=True)],
                                todos=[dict(text="학생을 뺀 뒤 다시 분석해 주세요.")]))
    assert not check(ctx, sub).issues


def test_값도_계산도_없는_재계산은_학생에게_맡긴다(trials):
    from doejipi.schema import parse_submission

    doc = read_docx(trials)
    ctx = Context(doc, Opinion("o1", "원자료에서 빠진 회차 값을 확인해 보강 조건의 평균을 다시 계산하세요."))
    sub = parse_submission(dict(decision="student", reason="빠진 측정 기록이 필요합니다.", reanalysis=True,
                                spots=[dict(spot_id=f"{TOTAL}:0-4", answer="recalc", reason="빠진 회차 값이 필요합니다.")],
                                todos=[dict(text="빠진 기록을 원자료에서 확인하세요.", block_ids=[TOTAL])]))
    assert not check(ctx, sub).issues


def test_변경_목록_없이도_피드백이_지목한_회차의_값을_확인한다(trials):
    from doejipi.schema import parse_submission

    doc = read_docx(trials)
    ctx = Context(doc, Opinion("o1", SET))
    sub = parse_submission(dict(decision="student", reason="정정할 자리를 확인했습니다.", reanalysis=False,
                                spots=[dict(spot_id=f"{TRIAL}:0-2", answer="recalc", reason="교수님이 정정한 회차 값입니다.")],
                                todos=[dict(text="셋째 회차 값을 정정합니다.", block_ids=[TRIAL])]))
    assert [(i.code, i.where) for i in check(ctx, sub).issues] == [("known_recalc", TRIAL)]


def test_같은_수라도_다른_자리의_계산과_낡은_입력은_근거가_아니다(trials):
    from doejipi.schema import Edit, parse_submission

    doc = read_docx(trials)
    ctx = Context(doc, Opinion("o1", f"{SET} 평균과 옮긴 자리를 확인하세요."))
    tools = Tools(ctx)
    assert tools.run("count", dict(of="회차 수", ids=[f"t1r{i}c1p0" for i in (2, 3, 4)])).startswith("count1:")
    sub = parse_submission(dict(decision="student", reason="측정 기록을 확인합니다.", reanalysis=False,
                                spots=[dict(spot_id=f"{TOTAL}:0-4", answer="recalc", reason="정정한 평균을 적어야 합니다.")],
                                todos=[dict(text="회차별 기록을 확인합니다.", block_ids=[TOTAL])]))
    # 우연히 같은 답을 낸 다른 셈은 둘째 회차 값을 입력하지 않았다.
    assert tools.run("calc", dict(expression="21+21+21-18-10-10-10", inputs=[
        dict(kind="feedback", ref="o1", value="21 g"), dict(kind="block", ref="t1r2c2p0", value="10"),
        dict(kind="block", ref=TRIAL, value="18"),
    ])).endswith(" = 15")
    assert not check(ctx, sub).issues
    assert tools.run("calc", dict(expression="(10+14+21)/3", inputs=[
        dict(kind="feedback", ref="o1", value="21 g"), dict(kind="block", ref="t1r2c2p0", value="10"),
        dict(kind="block", ref="t1r3c2p0", value="14"), dict(kind="calc", ref="count1", value="3")
    ])).endswith(" = 15")
    assert [(i.code, i.where) for i in check(ctx, sub).issues] == [("known_recalc", TOTAL)]
    ctx.moved = [Edit("t1r2c2p0", 0, 2, "10", "11")]
    assert not check(ctx, sub).issues


def test_표의_문항을_모두_센_결과만_빈_변경_목록을_보완한다():
    from doejipi.schema import parse_submission

    doc = make([("table", [["문항", "기록"], ["가", "응답"], ["나", "응답"], ["다", "응답"], ["문항 수", "2"]])])
    ctx = Context(doc, Opinion("o1", "표의 문항 수를 모두 세어 바로잡으세요."))
    sub = parse_submission(dict(decision="student", reason="문항을 확인합니다.", reanalysis=False,
                                spots=[dict(spot_id="t1r5c2p0:0-1", answer="recalc", reason="문항 수를 맞춰야 합니다.")],
                                todos=[dict(text="문항 수를 확인합니다.", block_ids=["t1r5c2p0"])]))
    tools = Tools(ctx)
    assert tools.run("count", dict(of="일부 문항", ids=["t1r2c1p0"])).startswith("count1:")
    assert not check(ctx, sub).issues
    assert tools.run("count", dict(of="전체 문항", ids=[f"t1r{i}c1p0" for i in (2, 3, 4)])).startswith("count2:")
    assert [(i.code, i.where) for i in check(ctx, sub).issues] == [("known_recalc", "t1r5c2p0")]


def test_일부_고침만_내고_이미_아는_본문_값을_재계산으로_넘기지_않는다():
    from doejipi.schema import parse_submission

    doc = make([("para", "결과 기록은 40건입니다."), ("para", "결론에도 40건이라고 적었습니다.")])
    ctx = Context(doc, Opinion("o1", "결과에 적은 40건을 41건으로 바로잡고 결론도 맞추세요."))
    sub = fix("기록 건수", "40건", "41건", [edit("p0", "40", "41", "feedback", "o1", "41건")],
              spots=[dict(spot_id="p1:5-7", answer="recalc", reason="결론에 옮긴 기록 건수입니다.")])
    assert "known_recalc" in {p.code for p in check(ctx, parse_submission(sub)).issues}


@pytest.mark.parametrize("structured", [False, True])
def test_표의_증감률이_매출액과_어긋나면_이미_반영됐다고_하지_않는다(structured):
    text = "순매출은 전년 대비 30% 늘었다."
    doc = make([("para", text), ("table", [["회계연도", "순매출 (백만원)", "증감률 (%)"], ["2023", "80", "—"], ["2024", "100", "30"]])])
    checks = {"todos": [{"text": "순매출액과 증감률을 대조합니다.", "block_ids": ["t1"]}]} if structured else {}

    class Model:
        def complete(self, system, messages):
            return call("submit", **already(("p0", text), **checks))

    result = solve(Model(), doc, Opinion("o1", "증가율 계산을 다시 보세요. 순매출 표의 전년 대비 증감률이 기준입니다."))
    assert result.status == "unsolved" and "derived_mismatch" in {i.code for i in result.issues}
    assert ("already_unfinished" in {i.code for i in result.issues}) == structured
    assert "25.00" in next(i.message for i in result.issues if i.code == "derived_mismatch")


def test_근거_있는_검토_지적이_남으면_이미_반영됨으로_되돌아가지_않는다():
    doc = make([("para", "원고에는 시범 운영만 적었다.")])
    note = dict(kind="missed", block_id="p0", quote="시범 운영만", why="전면 시행일은 아직 없습니다.", should="")

    class Model:
        def complete(self, system, messages):
            return call("submit", **already(("p0", doc.blocks[0].text)))

    result = solve(Model(), doc, Opinion("o1", "전면 시행일을 밝히세요."), reviewer=Critic([note], [note]))
    assert result.status == "unsolved" and result.issues[0].code == "already_disputed"
