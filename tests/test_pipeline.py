import json
import re

import docx
import pytest
from lxml import etree
from samples import survey
from test_docx import item, lvl, numbered, p, r

from doejipi.docx_read import read_docx
from doejipi.docx_write import accept_all
from doejipi.flow import Flow, FlowError, Team
from doejipi.models import ModelError, Reply
from doejipi.pipeline import FinalizeError, collect_opinions, finalize, groups, humanize, place
from doejipi.schema import FIX, Block, Change, DocComment, Document, Edit, Opinion, Result, Source, Submission
from doejipi.verify import Context, check

FEEDBACK = "잘 썼습니다.\n분석 인원이 표와 본문이 다릅니다. 표에 맞추세요.\n4학년 응답 5명도 빼고 다시 보세요."


@pytest.fixture
def src(tmp_path):
    """시험 원고를 실제 워드 파일로 만든다. 각주는 python-docx가 만들지 못해 뺀다."""
    d, table = docx.Document(), None
    for b in survey().blocks:
        if b.kind == "footnote":
            continue
        if b.table:
            if b.row == 1 and b.col == 1:
                cells = survey().table(b.table)
                table = d.add_table(max(c.row for c in cells), max(c.col for c in cells))
            table.cell(b.row - 1, b.col - 1).text = b.text
        elif b.kind == "heading":
            d.add_heading(b.text, 1)
        else:
            d.add_paragraph(b.text, style="Caption" if b.kind == "caption" else None)
    path = tmp_path / "원고.docx"
    d.save(str(path))
    return path


class Scripted:
    """의견에 따라 정해 둔 제출을 하는 가짜 모델."""

    name = "fake"

    def __init__(self, doc, wrong=False):
        self.doc, self.wrong = doc, wrong

    def _id(self, text):
        return next(b.id for b in self.doc.blocks if text in b.text)

    def _spot(self, text, part):
        b = self.doc.get(self._id(text))
        return f"{b.id}:{b.text.index(part)}-{b.text.index(part) + len(part)}"

    def complete(self, system, messages):
        first = messages[0]["content"]
        if "나누어" in first:
            quotes = [line for line in first.split("<피드백>\n")[1].split("\n</피드백>")[0].split("\n") if line]
            return self._reply({"opinions": [{"quote": q, "request": "잘 썼" not in q} for q in quotes]})
        if "표에 맞추세요" in first.split("</의견>")[0]:
            total = next(b.id for b in self.doc.blocks if b.kind == "cell" and b.text == "118")
            source = [{"kind": "block", "ref": total, "value": "118"}]
            return self._submit(
                decision="fix",
                ways=["의견대로 고칩니다."],
                reason="표에는 118명입니다.",
                changes=[{"what": "분석 인원", "old": "120명", "new": "118명", "is_count": True}],
                edits=[{"block_id": self._id("이용자 120명"), "old": "120", "new": "118", "sources": source}, {"block_id": self._id("백이십 명"), "old": "백이십", "new": "백십팔", "sources": source}],
                spots=[{"spot_id": self._spot("150부를", p), "answer": "keep", "reason": "회수한 부수"} for p in ("120", "80.0")],
            )
        if self.wrong:
            raise ModelError("연결이 끊겼습니다.")
        return self._submit(decision="student", reason="원자료가 필요합니다.", changes=[{"what": "분석 인원", "old": "118명", "new": "", "is_count": True}], todos=[{"text": "4학년 5명을 빼고 다시 분석하기"}])

    def _submit(self, **args):
        return self._reply({"note": "", "calls": [{"tool": "submit", "args": args}]})

    def _reply(self, data):
        return Reply(json.dumps(data, ensure_ascii=False))


def run(src, **kw):
    doc, events = read_docx(src), []
    flow = Flow(src, doc, events.append)
    flow.run(Team(Scripted(doc, **kw)), FEEDBACK)
    return doc, flow.opinions, flow.results, events


def text_of(path):
    d = docx.Document(str(path))
    return "\n".join([p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])


@pytest.mark.parametrize("count", [20, 21])
def test_피드백과_워드_메모를_합쳐_의견_상한을_확인한다(src, monkeypatch, count):
    doc, events, solved = read_docx(src), [], []
    doc.comments = [DocComment("0", "교수님", "표 제목을 고치세요.", "p1", 0, 3)]
    flow = Flow(src, doc, events.append)
    monkeypatch.setattr(flow, "_solve", lambda team, ids: solved.extend(ids))
    monkeypatch.setattr(flow, "_settle", lambda team: None)
    feedback = "\n".join(["잘 썼습니다.", *(f"{n}번째 문단을 고치세요." for n in range(1, count))])
    team = Team(Scripted(doc))
    if count == 21:
        with pytest.raises(FlowError, match="고쳐 달라는 의견이 21개입니다. 한 번에 20개까지"):
            flow.run(team, feedback)
        assert not solved and {e["type"] for e in events} == {"split"}
    else:
        flow.run(team, feedback)
        assert len(solved) == 20 and len(flow.opinions) == 21


def test_피드백부터_파일까지(src, tmp_path):
    before = src.read_bytes()
    doc, ops, results, events = run(src)
    assert [(o.id, o.is_request) for o in ops] == [("n1", False), ("o1", True), ("o2", True)]
    assert [(r.opinion_id, r.status, [i.message for i in r.issues]) for r in results] == [("o1", "fix", []), ("o2", "student", [])]
    assert {e["type"] for e in events} == {"split", "opinions", "state", "step", "result", "settled"}

    done = finalize(src, tmp_path / "out", doc, ops, results, {"o1"})
    accept_all(done.revised, tmp_path / "yes.docx")
    now = text_of(tmp_path / "yes.docx")
    assert "이용자 118명을 분석하여" in now and "이용자 백십팔 명을 분석한" in now
    assert "120부를 회수" in now and "120분이" in now and "113" not in now
    assert src.read_bytes() == before
    table = text_of(done.report)
    assert "고침" in table and "미완" in table and "4학년 5명을 빼고 다시 분석하기" in table
    assert done.notes > 0


def test_승인하지_않으면_원고는_그대로다(src, tmp_path):
    doc, ops, results, _ = run(src)
    done = finalize(src, tmp_path / "out", doc, ops, results, set())
    accept_all(done.revised, tmp_path / "yes.docx")
    assert done.edits == [] and text_of(tmp_path / "yes.docx") == text_of(src)
    assert "수정안을 반영하지 않음" in text_of(done.report)


def test_의견_하나가_실패해도_나머지는_끝난다(src):
    _, _, results, _ = run(src, wrong=True)
    assert [r.status for r in results] == ["fix", "unsolved"]
    assert "연결이 끊겼습니다" in results[1].issues[0].message


def test_같은_자리를_고친_의견은_함께_승인해야_한다(src, tmp_path):
    from dataclasses import replace

    doc, ops, results, _ = run(src)
    twin = replace(results[0], opinion_id="o3")
    both = [results[0], twin]
    assert [g.opinion_ids for g in groups(both)] == [["o1", "o3"]]
    with pytest.raises(FinalizeError, match="함께 승인"):
        finalize(src, tmp_path / "out", doc, ops, both, {"o1"})
    assert len(finalize(src, tmp_path / "out", doc, ops, both, {"o1", "o3"}).edits) == 2


def test_위치를_사람_말로_적는다():
    doc = survey()
    assert place(doc, "p10") == "3. 결론, 1번째 문단"
    assert place(doc, "t1r4c2p0") == "표 1. 응답자 특성 (N=118), 4행 2열"
    assert place(doc, "fn1p0") == "각주"


def test_대조표_위치는_승인한_표제를_따른다():
    from doejipi.pipeline import _rows

    doc = survey()
    start = doc.get("p5").text.index("118")
    edits = [Edit("p5", start, start + 3, "118", "113"), Edit("t1r4c2p0", 0, 3, "118", "113")]
    result = Result("o1", Submission(FIX, "인원 수정", edits=edits), FIX)
    rows = _rows(doc, [Opinion("o1", "인원")], {"o1": result}, {"o1"}, edits)
    assert rows[-1].where == "표 1. 응답자 특성 (N=113), 4행 2열"
    assert (rows[-1].before, rows[-1].after) == ("118", "113")


def test_위치에_워드가_붙인_번호를_넣는다():
    section = ("제2장 방법", "2.1 연구 대상")
    doc = Document(
        "시험",
        [
            Block("p0", "heading", "방법", section[:1], number="제2장"),
            Block("p1", "heading", "연구 대상", section, number="2.1"),
            Block("p2", "para", "글이다.", section),
            Block("p3", "caption", "응답자 특성", section, number="표 1."),
            Block("t1r1c1p0", "cell", "구분", section, table="t1", row=1, col=1),
            Block("fn3p0", "footnote", "각주 글", editable=False, number="2"),
            Block("en2p0", "footnote", "미주 글", editable=False, number="i"),
            Block("hd1p0", "header", "머리글 글", editable=False),
            Block("ft1p0", "header", "바닥글 글", editable=False),
        ],
    )
    assert [place(doc, b.id) for b in doc.blocks] == ["제목 「제2장 방법」", "제목 「2.1 연구 대상」", "2.1 연구 대상, 1번째 문단", "표 1. 응답자 특성", "표 1. 응답자 특성, 1행 1열", "각주 2", "미주 i", "머리글", "바닥글"]
    assert humanize(doc, "p1과 fn3p0, en2p0, ft1p0") == "제목 「2.1 연구 대상」과 각주 2, 미주 i, 바닥글"


# --- 코드 검토에서 나온 문제 ---


class Submits:
    """의견을 줄마다 나누고, 언제나 같은 제출을 하는 가짜 모델."""

    name = "fake"

    def __init__(self, **submit):
        self.submit = submit

    def complete(self, system, messages):
        first = messages[0]["content"]
        if "나누어" in first:
            quotes = first.split("<피드백>\n")[1].split("\n</피드백>")[0].split("\n")
            return Reply(json.dumps({"opinions": [{"quote": q, "request": True} for q in quotes]}, ensure_ascii=False))
        return Reply(json.dumps({"note": "", "calls": [{"tool": "submit", "args": self.submit}]}, ensure_ascii=False))


FIX_ONE = dict(decision="fix", ways=["의견대로 고칩니다."], reason="인원을 맞췄습니다.", changes=[{"what": "인원", "old": "120명", "new": "118명"}], edits=[{"block_id": "p0", "old": "120", "new": "118"}])


def finish(tmp_path, lines, build=None, **submit):
    d = docx.Document()
    for line in lines:
        d.add_paragraph(line)
    if build:
        build(d)
    path = tmp_path / "원고.docx"
    d.save(str(path))
    flow = Flow(path, read_docx(path))
    flow.run(Team(Submits(**submit)), "인원을 118명으로 맞추세요.")
    return flow.results[0], finalize(path, tmp_path / "out", flow.doc, flow.opinions, flow.results, {"o1"})


def test_다시_계산할_자리가_대조표와_메모에_남는다(tmp_path):
    spots = [{"spot_id": "p1:4-7", "answer": "recalc", "reason": "점수를 다시 계산해야 합니다."}]
    r, done = finish(tmp_path, ["분석 대상은 120명이다.", "응답자 120명의 만족 점수를 정리하였다."], **FIX_ONE, spots=spots)
    assert r.status == "fix" and (done.left, done.notes) == (1, 1)
    assert "점수를 다시 계산해야 합니다" in text_of(done.report)
    assert ["점수를 다시 계산해야 합니다" in c.text for c in docx.Document(str(done.revised)).comments] == [True]


def test_머리글에_남은_옛_값도_승인한_뒤_대조표에_적는다(tmp_path):
    def header(d):
        d.sections[0].header.paragraphs[0].text = "1,234쪽짜리 120명 조사 보고서"

    r, done = finish(tmp_path, ["분석 대상은 120명이다."], header, **FIX_ONE)
    assert r.status == "fix" and done.left == 1 and "120명 조사 보고서" in text_of(done.report)


def test_지어낸_숫자와_고쳤다는_말은_파일에_들어가지_않는다(tmp_path):
    r, done = finish(tmp_path, ["분석 대상은 120명이다."], decision="student", reason="평균은 14.9분으로 모두 고쳤습니다.", todos=[{"text": "평균을 14.9분으로 고치세요."}])
    table = text_of(done.report)
    assert r.status == "unsolved" and "풀지 못함" in table
    assert "14.9" not in table and "모두 고쳤습니다" not in table


def test_읽지_못한_글상자를_대조표에_적는다(tmp_path):
    def box(d):
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"'
        d.element.body.sectPr.addprevious(etree.fromstring(f"<w:p {ns}><w:r><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>총 120명</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"))

    _, done = finish(tmp_path, ["분석 대상은 120명이다."], box, **FIX_ONE)
    assert "글상자 1개는 읽지 못했습니다" in text_of(done.report)


def test_해결한_메모는_풀지_않고_메모가_걸친_자리를_넘긴다():
    doc = survey()
    doc.comments = [DocComment("0", "교수", "인원을 100명으로 고치세요.", "p1", 0, 3, done=True), DocComment("1", "교수", "문단을 다듬으세요.", "p3", 0, 3, until="p4")]
    ops = collect_opinions(Submits(), doc, "")
    assert [(o.text, o.block_id, o.until) for o in ops] == [("문단을 다듬으세요.", "p3", "p4")]


def test_나누는_중에_지우면_남은_메모를_보내지_않는다():
    class Deleted(Exception):
        pass

    doc, model, sent = survey(), Submits(), []
    doc.comments = [DocComment(str(i), "교수", f"{i}번 문단을 다듬으세요.", "p1", 0, 3) for i in range(8)]
    ask = model.complete
    model.complete = lambda system, messages: sent.append(1) or ask(system, messages)

    def on(event):
        if len(sent) == 2:
            raise Deleted

    with pytest.raises(Deleted):
        collect_opinions(model, doc, "", on)
    assert len(sent) == 2


def test_머리글의_할_일도_메모로_단다(tmp_path):
    def headers(d):
        d.sections[0].header.paragraphs[0].text = "120명 조사 보고서"
        second = d.add_section()
        second.header.is_linked_to_previous = False
        second.header.paragraphs[0].text = "120명 조사 보고서"

    todo = {"text": "머리글의 인원을 직접 확인하기", "block_ids": ["hd1p0", "hd2p0"]}
    _, done = finish(tmp_path, ["분석 대상은 120명이다."], headers, **FIX_ONE, todos=[todo])
    assert [c.text.count("머리글의 인원을 직접 확인하기") for c in docx.Document(str(done.revised)).comments] == [1] and done.notes == 1


# --- 근거로 쓴 값을 다른 의견이 바꿀 때 ---


def coefficients(tmp_path, body, wanted="-0.36", seen=False):
    """1번은 본문에 표의 값을 옮기고, 2번은 표의 값을 바꾼다. seen이면 1번을 2번의 수정을 보고 풀었다."""
    d = docx.Document()
    d.add_paragraph("소진은 만족을 낮추었다.")
    d.add_paragraph("표 1. 회귀분석 결과", style="Caption")
    t = d.add_table(2, 2)
    for (i, j), text in {(0, 0): "변수", (0, 1): "B", (1, 0): "소진", (1, 1): "-0.355"}.items():
        t.cell(i, j).text = text
    path = tmp_path / "원고.docx"
    d.save(str(path))
    doc = read_docx(path)
    table = Submission(FIX, "자릿수를 맞췄습니다.", [Change("계수", "-0.355", wanted)], [Edit("t1r2c2p0", -1, -1, "-0.355", wanted)])
    text = Submission(FIX, "표의 값을 옮겼습니다.", [Change("계수", "", f"B={body}")], [Edit("p0", -1, -1, "낮추었다", f"낮추었다(B={body})", [Source("block", "t1r2c2p0", body)])])
    ops, results = [Opinion("o1", "본문에 B를 적으세요."), Opinion("o2", f"표의 B를 {wanted}로 고치세요.")], []
    for o, sub in ((ops[1], table), (ops[0], text)):
        ctx = Context(doc, o, read={b.id for b in doc.blocks}, moved=results[0].submission.edits if seen and results else [])
        checked = check(ctx, sub)
        assert checked.issues == []
        results.append(Result(o.id, checked.submission, FIX, context=ctx))
    return lambda approved: finalize(path, tmp_path / "out", doc, ops, results[::-1], approved)


def test_옛값을_근거로_쓴_수정은_그_값을_바꾸는_수정과_함께_내보내지_않는다(tmp_path):
    make_file = coefficients(tmp_path, "-0.355")
    with pytest.raises(FinalizeError, match="1번 의견은 다른 의견이 고치기 전의 값"):
        make_file({"o1", "o2"})
    assert not (tmp_path / "out").exists()
    assert len(make_file({"o1"}).edits) == 1 and len(make_file({"o2"}).edits) == 1


def test_새_값을_보고_푼_수정은_그_값을_바꾸는_수정과_함께만_내보낸다(tmp_path):
    make_file = coefficients(tmp_path, "-0.36", seen=True)
    assert len(make_file({"o1", "o2"}).edits) == 2
    with pytest.raises(FinalizeError, match="1번 의견은"):
        make_file({"o1"})


# --- 제목 번호를 워드가 붙이는 원고 ---


def table_xml(rows):
    return "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(r(c))}</w:tc>" for c in row) + "</w:tr>" for row in rows) + "</w:tbl>"


def test_자동_번호_원고를_피드백부터_파일까지_처리한다(tmp_path):
    xml = item("서론", 1, 0, "Heading1") + item("연구 대상", 1, 1, "Heading2") + p(r("도서관을 이용한 사람에게 설문하였다."))
    xml += item("연구 방법", 1, 1, "Heading2") + p(r("설문지를 온라인으로 나누어 주었다.")) + item("결과", 1, 0, "Heading1")
    xml += item("이용 횟수", 2, 0) + table_xml([["구분", "횟수(회)"], ["평일", "3"], ["주말", "2"]]) + p(r("평일에 더 많이 이용하였다."))
    xml += item("응답자 특성", 2, 0) + table_xml([["구분", "인원(명)"], ["남", "59"], ["여", "59"], ["합계", "120"]]) + p(r("남녀의 수가 같았다."))
    src = numbered(tmp_path, xml, {1: lvl(0, "제%1장") + lvl(1, "%1.%2"), 2: lvl(0, "표 %1.")}, {1: (1, ""), 2: (2, "")})
    before, results = src.read_bytes(), []

    class Reads:
        """차례에서 의견이 가리킨 번호를 찾아 고치는 가짜 모델."""

        name = "fake"

        def complete(self, system, messages):
            first, last = messages[0]["content"], messages[-1]["content"]
            if "나누어" in first:
                quotes = first.split("<피드백>\n")[1].split("\n</피드백>")[0].split("\n")
                return Reply(json.dumps({"opinions": [{"quote": q, "request": True} for q in quotes]}, ensure_ascii=False))
            title, turn = "1.1절" in first.split("</의견>")[0], len(messages) // 2
            results.append(last)
            if turn == 0:
                return self._call(("outline", {}), ("read", {"section": "제1장 서론 > 1.1 연구 대상"}), ("read", {"section": "연구 대상"}), ("read", {"from": "p0"}))
            if title:
                at = re.search(r"\[(\w+)\] \(제목, 자동 번호 1\.1\) 연구 대상", last)[1]
                return self._submit("1.1절의 제목을 바꿨습니다.", ("제목", "연구 대상", "조사 대상"), {"block_id": at, "old": "연구 대상", "new": "조사 대상"})
            if turn == 1:
                assert re.search(r"\(표·그림 제목, 자동 번호 표 2\.\) 응답자 특성", last)
                cells = [{"kind": "block", "ref": i, "value": "59"} for i in re.findall(r"\[(\w+)\] 59", last)[:2]]
                return self._call(("calc", {"expression": "59+59", "inputs": cells}))
            at = re.search(r"\[(\w+)\] 120", results[-2])[1]
            return self._submit("표 2의 합계를 고쳤습니다.", ("합계", "120", "118"), {"block_id": at, "old": "120", "new": "118", "sources": [{"kind": "calc", "ref": "calc1", "value": "118"}]})

        def _submit(self, reason, change, edit):
            return self._call(("submit", {"decision": "fix", "ways": ["의견대로 고칩니다."], "reason": reason, "changes": [dict(zip(("what", "old", "new"), change))], "edits": [edit]}))

        def _call(self, *calls):
            return Reply(json.dumps({"note": "", "calls": [{"tool": t, "args": a} for t, a in calls]}, ensure_ascii=False))

    flow = Flow(src, read_docx(src), workers=1)
    flow.run(Team(Reads()), "1.1절의 제목을 조사 대상으로 바꾸세요.\n표 2의 합계가 틀렸습니다. 다시 더해 보세요.")
    assert [(x.status, [i.message for i in x.issues]) for x in flow.results] == [("fix", []), ("fix", [])]
    assert "없습니다" not in results[1]  # 번호를 붙인 제목과 뺀 제목으로 모두 읽었다

    done = flow.finish(tmp_path / "out", {i: x.version for i, x in flow.items.items()})
    accept_all(done.revised, tmp_path / "yes.docx")
    now = read_docx(tmp_path / "yes.docx")
    assert [b.title for b in now.blocks if b.kind == "heading"] == ["제1장 서론", "1.1 조사 대상", "1.2 연구 방법", "제2장 결과"]
    assert now.get("t2r4c2p0").text == "118" and src.read_bytes() == before
    table = text_of(done.report)
    assert "제목 「1.1 연구 대상」" in table and "표 2. 응답자 특성, 4행 2열" in table
