"""좌표 묶기, 수락본 점수, 기록만 읽는 재채점의 회귀 시험."""
import json
import sys
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import pytest

from doejipi.schema import Block, Document, Edit, Opinion
from tests.realcases import real_free, real_run, run
from tests.realcases.fake import Fake
from tests.realcases.fragments import split_evidence
from tests.realcases.grade import assess_locus, document_score, edit_scores, hunks, within
from tests.realcases.make import ROOT
from tests.realcases.oracle import load
from tests.realcases.regrade import regrade_case


def test_fragment_request_errors_and_unknown_coordinates():
    case = load(ROOT / "5")
    first = case.gold["opinions"][0]
    note = next(o for o in case.gold["opinions"] if o["id"] == "n1")

    def fragment(i, quote, text, request):
        a = case.feedback.index(quote)
        return Opinion(i, text, request, spans=[(a, a + len(quote))])

    opinions = [fragment("x", first["quote"], first["text"], False),
                fragment("y", note["quote"], note["text"], True),
                fragment("z", "심사위원 A", "심사위원 A", True),
                Opinion("q", first["text"], spans=[(0, len(case.feedback))])]
    split, found = split_evidence(case, opinions, {})
    assert found == {"x": "o1", "y": "n1"}
    assert (split["false_request"], split["missed_request"], split["heading_count"]) == (2, 1, 1)
    assert split["unmatched"] == ["q"]


def test_document_scores_natural_particle_but_detects_unrelated_change():
    old = "현장에서는 대표를 부른다."
    locus = dict(block="p1", anchor=old, old="대표", new=["팀장"])
    changes = hunks(Edit("p1", 0, len(old), old, "현장에서는 팀장을 부른다."))
    actual, allowed = assess_locus(locus, changes)
    assert actual == "팀장" and all(within(h, allowed) for h in changes)

    case = load(ROOT / "5")
    accepted = {b.id: b.text for b in case.doc.blocks}
    target = next(o["edits"][0] for o in case.gold["opinions"] if o["id"] == "o1")
    accepted[target["block"]] = target["anchor"].replace(target["old"], target["new"][0])
    doc = document_score(case, accepted)
    assert doc["required_hit"] == 1 and not doc["extraneous"]
    accepted[target["block"]] += " 검증 안 된 값은 987651입니다."
    doc = document_score(case, accepted)
    assert doc["required_hit"] == 1
    assert [x["block"] for x in doc["extraneous"]] == [target["block"]]
    assert doc["invented_numbers"] == [{"block": target["block"], "value": "987651"}]


def test_split_mock_and_offline_round_trip(tmp_path, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("모델을 만들거나 다시 실행했습니다")

    class NoModel:
        __init__ = blocked

    monkeypatch.setattr(run, "OpenAIModel", NoModel)
    case = load(ROOT / "5")
    budget = run.Ledger(0, tmp_path / "장부.json")
    good, split = [run.run_suite({5: case}, [5], mode, budget, tmp_path, run.MODEL)[0]
                   for mode in ("정답 모의", run.SPLIT_MOCK)]
    run.verify_mock([good, split])
    assert budget.spent == 0

    events = json.loads((Path(split["output"]) / "진행.json").read_text(encoding="utf-8"))["events"]
    opinions = {a["id"]: a for e in events if e["type"] == "opinions" for a in e["opinions"]}
    assert all(opinions[i]["text"] == next(o["text"] for o in case.gold["opinions"] if o["id"] == i) for i in ("o1", "o15"))
    first, second = (opinions[i] for i in ("o18-1", "o18-2"))
    assert first["group"] and first["group"] == second["group"]
    assert first["parent_text"] == second["parent_text"]
    milestones = [(e["type"], e["opinion"]) for e in events if e.get("opinion") in ("o18-1", "o18-2")
                  and (e["type"] == "result" or e["type"] == "state" and e["state"] == "solving")]
    assert milestones == [("state", "o18-1"), ("result", "o18-1"), ("state", "o18-2"), ("result", "o18-2")]

    dest = tmp_path / "재채점"
    saved = dest / "실행/5-1"
    copytree(Path(split["output"]), saved)
    before = {p: p.read_bytes() for p in saved.iterdir()}
    monkeypatch.setattr(run.Flow, "run", blocked)
    monkeypatch.setattr(sys, "argv", ["run", "--regrade", str(dest)])
    run.main()
    data = json.loads((dest / "결과_다시채점.json").read_text(encoding="utf-8"))
    assert data["model_calls"] == 0 and len(data["runs"]) == 1
    row = data["runs"][0]
    assert row["stats"] == split["stats"] and row["document"] == split["document"]
    assert {p: p.read_bytes() for p in saved.iterdir()} == before
    assert (dest / "결과_다시채점.md").is_file()

    # 대화 끝을 한 줄 잘라내도 새 진행 로그에 저장한 호출 수와 대조할 수 있다.
    chat = saved / "대화.jsonl"
    chat.write_bytes(b"".join(before[chat].splitlines(keepends=True)[:-1]))
    partial = regrade_case(case, saved)
    assert partial["stats"]["invented_numbers"] is None
    assert "기록 없음" in partial["missing"]["제안"]
    assert partial["stats"]["decision_ok"] == 20

    # 진행과 수정본이 없어도 수락본이 있으면 문서 점수는 낼 수 있다.
    for name in ("진행.json", "수정본.docx"):
        (saved / name).unlink()
    partial = regrade_case(case, saved)
    assert partial["document"] == split["document"]
    assert partial["stats"]["decision_ok"] is None and partial["split"]["fragments"] is None
    assert partial["file"]["approved_only"] is None
    (saved / "모두수락.docx").unlink()
    missing = regrade_case(case, saved)
    assert missing["document"] is None and "기록 없음" in missing["missing"]["문서"]


def test_calculation_checks_only_new_numbers():
    old, new = "2026년 차이 13%", "2026년 차이 4%"
    target = {"block": "p0", "anchor": old, "old": old, "new": [new]}
    op = {"edits": [target], "calculation": {"op": "difference", "inputs": [{"use": None, "old": "13"}, {"use": None, "old": "9"}]}}
    def calc(text):
        return next(edit_scores(op, hunks(Edit("p0", 0, len(old), old, text))))[-1]
    assert calc(new) is True
    assert calc(old) is False
    assert calc(new + " (5%)") is False


@pytest.mark.parametrize("offered,alias_allowed,correct", [
    ("9%(17%p 하락)", False, True),
    ("9% (17%포인트 감소)", True, True),
    ("9% (17%포인트 감소)", False, False),  # 의견이 문구를 지정한 경우
    ("9% (18%포인트 감소)", True, False),
    ("9% (17%포인트 증가)", True, False),
    ("9% (17% 감소)", True, False),
])
def test_only_gold_variants_may_change_calculation_spelling(offered, alias_allowed, correct):
    old = "9%"
    variants = ["9%(17%p 하락)"] + (["9% (17%포인트 감소)"] if alias_allowed else [])
    locus = {"block": "p0", "anchor": old, "old": old, "new": variants, "variant": False}
    op = {"id": "o1", "text": "", "edits": [locus], "traps": [],
          "calculation": {"op": "difference", "inputs": [{"use": None, "old": "26"}, {"use": None, "old": "9"}]}}
    case = SimpleNamespace(doc=Document("docx", [Block("p0", "para", old)]), feedback="", gold={"opinions": [op]})
    assert next(edit_scores(op, hunks(Edit("p0", 0, len(old), old, offered))))[3] is correct
    assert document_score(case, {"p0": offered})["loci"][0]["correct"] is correct


def test_document_aligns_identical_insertion_across_boundary_space_only():
    old = "They saw markings and messages."
    locus = {"block": "p0", "anchor": old, "old": "markings and messages",
             "new": ["lesson markings and messages"], "variant": False, "place": "본문"}
    case = SimpleNamespace(doc=Document("docx", [Block("p0", "para", old)]), feedback="",
                           gold={"opinions": [{"id": "o1", "text": "", "edits": [locus], "traps": [], "calculation": None}]})
    scored = document_score(case, {"p0": "They saw lesson markings and messages."})
    assert scored["required_hit"] == 1 and not scored["extraneous"]
    scored = document_score(case, {"p0": "They saw-lesson markings and messages."})
    assert scored["required_hit"] == 0 and scored["extraneous"]


def test_actual_runner_uses_grouped_grades_and_accepted_document(tmp_path, monkeypatch):
    monkeypatch.setattr(real_free, "pages", lambda *_: 1)
    case = load(ROOT / "5")
    for o in case.gold["opinions"]:
        for x in o["edits"]:
            del x["place"]  # 실제 원고의 정답은 자리 문자열을 저장하지 않는다.
    case.gold["opinions"][0].update(확신="낮음", 확신_까닭="시험 예시")
    saved, inputs, out = (tmp_path / d for d in ("실행", "원고", "재채점"))
    folder = saved / "05"
    folder.mkdir(parents=True)
    row = real_run.run_case(case, Fake(case, split=True), run.Ledger(0, tmp_path / "장부.json"), folder, 1, [], True)
    grade = row["grade"]
    assert row["status"] == "완료" and not grade["problems"]
    assert grade["split"]["split_opinions"] == {"o18": ["o18-1", "o18-2"]}
    assert grade["stats"]["decision_ok"] == grade["stats"]["decision_total"] == 20
    assert grade["confidence"]["낮음"] == {"total": 1, "decision_ok": 1}
    assert grade["document"]["required_hit"] == grade["document"]["required_total"] == 16
    assert all(x["place"] for x in grade["document"]["loci"])

    (inputs / "05").mkdir(parents=True)
    (inputs / "05/피드백.txt").write_text(case.feedback, encoding="utf-8")
    (saved / "결과.json").write_text('{"runs":[{"id":"05","grade":{"stats":{}}}]}', encoding="utf-8")
    before = {p: p.read_bytes() for p in saved.rglob("*") if p.is_file()}

    def blocked(*_args, **_kwargs):
        pytest.fail("재채점에서 모델, Flow, 조판을 실행했습니다")

    monkeypatch.setattr(real_run, "OpenAIModel", blocked)
    monkeypatch.setattr(real_run, "RealFake", blocked)
    monkeypatch.setattr(real_run, "Flow", blocked)
    monkeypatch.setattr(real_free, "pages", blocked)
    monkeypatch.setattr(real_run, "load_case", lambda path: case)
    monkeypatch.setattr(sys, "argv", ["real_run.py", "--regrade", str(saved), "--folder", str(inputs), "--out", str(out)])
    real_run.main()
    data = json.loads((out / "결과_다시채점.json").read_text(encoding="utf-8"))
    assert data["model_calls"] == 0 and [r["id"] for r in data["runs"]] == ["05"]
    assert all(data["runs"][0][k] == grade[k] for k in ("stats", "document", "file", "confidence"))
    assert {p: p.read_bytes() for p in saved.rglob("*") if p.is_file()} == before
