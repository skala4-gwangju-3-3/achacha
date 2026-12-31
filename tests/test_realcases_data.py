"""일반 pytest에서 도는 데이터·채점 회귀. 외부 모델과 브라우저는 쓰지 않는다."""
import json
import sys
from copy import deepcopy
from zipfile import ZipFile

import pytest

from doejipi.models import BudgetExceeded
from doejipi.schema import Edit
from tests.realcases import run
from tests.realcases.grade import hallucinations, hunks, portion, touches
from tests.realcases.make import ROOT
from tests.realcases.manuscripts import PAPERS
from tests.realcases.oracle import load, validate
from tests.realcases.regrade import regrade_case


@pytest.mark.parametrize("number,pages,opinions", [(1, 3, 6), (2, 3, 6), (3, 3, 5), (4, 2, 5), (5, 11, 20)])
def test_rebuild_realcases(number, pages, opinions, tmp_path):
    saved = load(ROOT / str(number))
    PAPERS[number - 1]().write(tmp_path)
    rebuilt = load(tmp_path / str(number))
    assert rebuilt.gold == saved.gold
    assert rebuilt.feedback == saved.feedback
    with ZipFile(saved.src) as a, ZipFile(rebuilt.src) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(member) == b.read(member) for member in a.namelist())
    assert saved.gold["pages"] == pages
    assert len(saved.gold["opinions"]) == opinions


def test_oracle_rejects_drift_and_wrong_calculation():
    case = load(ROOT / "1")
    gold = deepcopy(case.gold)
    case.gold["opinions"][0]["edits"][0]["count"] = 2
    with pytest.raises(ValueError, match="횟수 불일치"):
        validate(case)
    case.gold = gold
    case.gold["opinions"][0]["calculation"]["expected"] = "16"
    with pytest.raises(ValueError, match="계산 정답"):
        validate(case)


def test_broad_edit_is_graded_by_changed_ranges():
    text = "보고서는 30%였다. 할인율도 30%였다."
    gold = {"block": "p0", "anchor": text, "old": "보고서는 30%"}
    trap = {"block": "p0", "anchor": text, "old": "할인율도 30%"}
    right = hunks(Edit("p0", 0, len(text), text, "보고서는 25%였다. 할인율도 30%였다."))
    assert portion(gold, right) == "보고서는 25%"
    assert not any(touches(h, trap) for h in right)
    wrong = hunks(Edit("p0", 0, len(text), text, "보고서는 25%였다. 할인율도 25%였다."))
    assert portion(gold, wrong) == "보고서는 25%"
    assert portion(trap, wrong) == "할인율도 25%"


def test_unsupported_number_cannot_be_smuggled_in_fake_old_text():
    case = load(ROOT / "3")
    out = hallucinations(case, [{"block_id": "p5", "old": "927491부", "new": "927491부, 미등록필 (1981)"}], ["o2"])
    assert set(out) == {("지어낸 숫자", "p5", "927491"), ("지어낸 인용", "p5", "미등록필 1981")}


def test_budget_reserves_concurrent_calls_and_keeps_ledger(tmp_path):
    budget = run.Ledger(1.5, tmp_path / "장부.json")
    budget.call.margin = 0.1
    budget.hold(0.8)
    with pytest.raises(BudgetExceeded):
        budget.hold(0.6)
    budget.settle(0.8, 0.7)
    with pytest.raises(BudgetExceeded):
        budget.hold(0.8)
    budget.hold(0.1)
    budget.settle(0.1, 0.04)
    assert budget.spent == pytest.approx(0.74)
    assert json.loads(budget.path.read_text(encoding="utf-8")) == {"spent": pytest.approx(0.74), "limit": 1.5, "blocked": False}


def test_case5_preflight_stops_later_cases_without_a_request(monkeypatch, tmp_path):
    class NoCalls:
        def __init__(self, *_):
            pass

        def complete(self, *_):
            pytest.fail("예산 부족인데 모델을 호출했습니다")

    monkeypatch.setattr(run, "OpenAIModel", NoCalls)
    budget = run.Ledger(1.5, tmp_path / "장부.json")
    rows = run.run_suite({i: load(ROOT / str(i)) for i in [5, 1]}, [5, 1], "실행", budget, tmp_path, run.MODEL)
    assert [row["run_status"] for row in rows] == ["돈 부족으로 하지 않음"] * 2
    assert rows[0]["minimum_usd"] == pytest.approx(1.85)
    assert budget.spent == 0


@pytest.mark.parametrize("args", [[], ["--실행"]])
def test_runner_never_starts_without_both_flags_and_key(args, monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["run", "--out", str(tmp_path), *args])
    with pytest.raises(SystemExit) as stopped:
        run.main()
    assert stopped.value.code == 2
    assert not list(tmp_path.iterdir())


def test_fake_reaches_word_and_catches_seeded_errors(monkeypatch, tmp_path):
    class NoAPI:
        def __init__(self, *_, **__):
            pytest.fail("모의에서 진짜 모델을 만들었습니다")

    monkeypatch.setattr(run, "OpenAIModel", NoAPI)
    cases = {i: load(ROOT / str(i)) for i in [2, 3, 4, 5]}
    budget = run.Ledger(1.5, tmp_path / "장부.json")
    rows = [row for mode in ("정답 모의", "오답 모의") for row in run.run_suite(cases, cases, mode, budget, tmp_path, run.MODEL)]
    run.verify_mock(rows)
    assert all(row["file"]["approved_only"] and row["file"]["reject_original"] for row in rows)
    assert rows[3]["stats"]["linked_ok"] == 2
    partial, = run.run_suite(cases, [5], "부분 승인 모의", budget, tmp_path, run.MODEL)
    run.verify_mock([rows[3], partial])
    folder = tmp_path / "부분 승인 모의" / "5-1"
    assert not (folder / "수정본.docx").exists()
    again = regrade_case(cases[5], folder)
    assert again["document"] is None and again["problems"] == partial["problems"]
    assert budget.spent == 0
