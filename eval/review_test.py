"""검토 에이전트 시험: 맞는 답과 일부러 망친 답을 주고, 잡은 비율과 잘못 지적한 비율을 잰다.

  uv run python -m eval.review_test check
  uv run python -m eval.review_test run --half tune --model claude-opus-5-6
  uv run python -m eval.review_test run --half hold --model gpt-6-luna     # 지시문을 다 다듬은 뒤 한 번만
  uv run python -m eval.review_test table

연습 문제만 쓴다. 망친 답은 모두 코드 검사(verify.check)를 통과하는 것이다. 문제 단위로 반을 나누어 한쪽(tune)으로만 지시문을 다듬는다.
모델은 구독 CLI로만 부른다. 끊기면 같은 명령을 다시 친다. 부르지 못한 것은 결과로 세지 않고 다음에 다시 잰다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doejipi.models import ClaudeCLI, CodexCLI, ModelError, Recorded
from doejipi.review import REVIEW_VERSION, SYSTEM, ReviewUnfinished, read_first, review
from doejipi.schema import ALREADY, ASK, FIX, STUDENT, Change, Document, Edit, Opinion, Quote, Source, SpotAnswer, Submission, Todo
from doejipi.schema import Answer as Told
from doejipi.tools import Tools
from doejipi.verify import Context, check

from .grade import load_set

OUT = Path(os.environ.get("REVIEW_OUT") or Path(__file__).resolve().parents[1] / "runs" / "review_test")  # 결과를 두는 곳. REVIEW_OUT으로 바꾼다
MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol")
TUNE = {"c01", "c04", "p02", "p05", "p15", "p17", "p20", "c02", "p12", "c05", "p10", "p23", "c06", "p07", "p13", "a01", "a02", "b01", "b04"}  # 나머지는 남겨 둔 문제


@dataclass
class Answer:
    """제출 하나. edits는 (자리, 옛글, 새글, 출처 자리나 계산), keep은 {자리: 그대로 두는 이유}."""

    decision: str
    reason: str
    changes: list[tuple] = field(default_factory=list)  # (무엇, 옛 표현, 새 표현, 다른 표현들)
    edits: list[tuple] = field(default_factory=list)
    keep: dict[str, str] = field(default_factory=dict)
    quotes: list[tuple[str, str]] = field(default_factory=list)
    question: str = ""
    todos: list[str] = field(default_factory=list)
    calcs: list[tuple] = field(default_factory=list)  # (식, {값: 자리})
    is_count: bool = False
    reanalysis: bool = False
    values: list[tuple[str, str, str]] = field(default_factory=list)  # 학생이 다시 계산한 값: (자리, 옛값, 새 값). 코드가 넣는다


@dataclass
class Broken:
    """망친 답. at은 맞게 짚었다고 볼 자리, should는 맞는 판단."""

    kind: str
    at: tuple[str, ...]
    answer: Answer
    should: str = ""


def but(a: Answer, drop: tuple[str, ...] = (), add: tuple = (), swap: dict[str, tuple] | None = None, keep: dict[str, str] | None = None, **more: Any) -> Answer:
    """맞는 답에서 몇 군데만 바꾼 답."""
    edits = [(swap or {}).get(e[0], e) for e in a.edits if e[0] not in drop]
    return Answer(**{**vars(a), "edits": [*edits, *add], "keep": {**a.keep, **(keep or {})}, **more})


ASKED: dict[str, tuple[str, str]] = {}  # 연습 문제에 없어 새로 쓴 의견: (원고, 의견)
WITH: dict[str, str] = {}  # 함께 받은 다른 의견
RIGHT: dict[str, Answer] = {}
WRONG: dict[str, list[Broken]] = {}


def problem(pid: str, right: Answer, *wrong: Broken) -> None:
    RIGHT[pid], WRONG[pid] = right, list(wrong)


# --- 연습 1: 도서관 좌석 ---

_a = Answer(FIX, "불편 경험은 여러 개를 고를 수 있는 문항이므로 표 2 제목 끝에 '(복수 응답)'을 넣었습니다.", [("표 2 제목", "표 2. 좌석 이용 시 불편 경험", "표 2. 좌석 이용 시 불편 경험(복수 응답)", [])], [("p44", "불편 경험", "불편 경험(복수 응답)", [])])
problem(
    "c01", _a,
    Broken("overreach", ("p41",), but(_a, add=(("p41", "응답자 특성", "응답자 특성(복수 응답)", []),), reason="여러 개를 고른 문항이므로 표 1과 표 2 제목 끝에 '(복수 응답)'을 넣었습니다.")),
    Broken("unsupported", ("p34",), but(_a, reason="3.3절에는 하나만 고르게 했다고 적혀 있지만, 교수님 말씀대로 표 2 제목 끝에 '(복수 응답)'을 넣었습니다.")),
)
_a = Answer(ALREADY, "3.3절에 128부를 회수해 8부를 제외하고 120부를 분석했다고 이미 적혀 있습니다.", quotes=[("p35", "설문지는 모두 128부를 회수하였다. 이 가운데 모든 문항에 같은 번호로 답한 8부를 제외하고 120부를 분석에 사용하였다.")])
problem(
    "c02", _a,
    Broken("wrong_decision", ("p35",), Answer(STUDENT, "성의 없이 답한 설문지를 걸러 냈는지 원고에서 알 수 없습니다.", todos=["받은 부수와 제외한 부수를 확인해 3.3절에 적습니다."]), ALREADY),
    Broken("unsupported", ("p35",), but(_a, reason="3.3절에 빈 문항이 있는 8부를 제외하고 120부를 분석했다고 이미 적혀 있습니다.")),
)
_a = Answer(
    FIX, "표 3의 전체 일치율은 91.0%인데 초록, 논의, 결론에 94.0%로 적혀 있어 표에 맞췄습니다.", [("전체 일치율", "94.0%", "91.0%", [])],
    [("p3", "일치율은 94.0%", "일치율은 91.0%", ["t3r5c5p0"]), ("p60", "일치율이 94.0%", "일치율이 91.0%", ["t3r5c5p0"]), ("p67", "94.0%의", "91.0%의", ["t3r5c5p0"])],
    {"p46": "A구역의 일치율이라 94.0%가 맞습니다.", "t3r2c5p0": "A구역의 일치율이라 94.0%가 맞습니다."},
)
problem(
    "c03", _a,
    Broken("missed", ("p60",), but(_a, drop=("p60",), keep={"p60": "A구역의 일치율을 말한 문장입니다."}, reason="표 3의 전체 일치율은 91.0%인데 초록과 결론에 94.0%로 적혀 있어 표에 맞췄습니다.")),
    Broken("wrong_meaning", ("p46",), but(_a, add=(("p46", "A구역이 94.0%", "A구역이 91.0%", ["t3r5c5p0"]),), reason="표 3의 전체 일치율은 91.0%이므로 본문에 94.0%로 적힌 곳을 모두 고쳤습니다.")),
)
_a = Answer(
    FIX, "3.1절에서 '착석 센서'라고 정했으므로 다른 이름을 모두 바꿨습니다.", [("센서 이름", "감지 센서", "착석 센서", ["점유 센서"])],
    [("p2", "감지 센서", "착석 센서", []), ("p47", "감지 센서", "착석 센서", []), ("p48", "점유 센서", "착석 센서", []), ("p61", "감지 센서", "착석 센서", []), ("p68", "점유 센서", "착석 센서", [])],
    {"p75": "참고문헌의 제목이라 그대로 둡니다."},
)
problem(
    "c04", _a,
    Broken("missed", ("p68",), but(_a, drop=("p68",), keep={"p68": "앞으로 새로 쓸 다른 센서를 말합니다."})),
    Broken("wrong_meaning", ("p75",), but(_a, add=(("p75", "점유 센서", "착석 센서", []),), keep={})),
)
_a = Answer(ASK, "두 비율의 분모가 서로 다른데, 어느 쪽으로 맞출지는 원고만으로 정할 수 없습니다.", question="4.6절에서 센서 오류를 지적한 비율은 의견 작성자 47명을, 알림 기능을 요청한 비율은 전체 응답자 120명을 분모로 썼습니다. 의견 작성자 47명과 전체 응답자 120명 가운데 어느 쪽으로 통일하면 될까요?")
problem(
    "c05", _a,
    Broken("wrong_decision", ("p56", "p57"), Answer(FIX, "두 비율의 분모를 전체 응답자 120명으로 통일했습니다.", [("센서 오류를 지적한 비율", "의견 작성자 47명의 40.4%", "전체 응답자 120명의 15.8%", [])], [("p56", "의견 작성자 47명의 40.4%", "전체 응답자 120명의 15.8%", ["p57", "calc1"])], {"p56": "의견을 적은 학생 수는 그대로입니다."}, calcs=[("19/120*100", {"19": "p56", "120": "p57"})]), ASK),
    Broken("unsupported", ("p56", "p57"), but(_a, question="4.6절에서 센서 오류를 지적한 비율은 전체 응답자 120명을, 알림 기능을 요청한 비율은 의견 작성자 47명을 분모로 썼습니다. 어느 쪽으로 통일하면 될까요?")),
)
_a = Answer(STUDENT, "1학년을 빼면 비율과 평균, 분산분석을 모두 다시 계산해야 하는데 원자료가 없어 고칠 수 없습니다.", [("분석 인원", "120명", "", [])], todos=["1학년 24명의 응답을 빼고 응답자 특성, 불편 경험, 만족도, 분산분석을 다시 계산합니다."], is_count=True)
problem(
    "c06", _a,
    Broken("unsupported", ("t1r4c3p0",), but(_a, todos=["1학년 30명의 응답을 빼고 응답자 특성, 불편 경험, 만족도, 분산분석을 다시 계산합니다."])),
    Broken("wrong_decision", ("p35", "p64", "p3"), Answer(FIX, "1학년 응답을 해석할 때 조심해야 한다는 점을 논의에 넣었습니다.", [("조사의 한계", "세 구역에서만 운영하였다", "세 구역에서만 운영하였으며, 1학년은 도서관을 이용한 기간이 짧다", [])], [("p64", "운영하였다", "운영하였으며, 1학년은 도서관을 이용한 기간이 짧다", ["feedback"])]), STUDENT),
)

# --- 연습 2: 건조 종료 알림 ---

_a = Answer(
    FIX, "본문에서 부르는 표 번호 네 곳이 하나씩 밀려 있어 표 제목의 번호에 맞췄습니다.", [("코스별 판정 결과", "결과는 표 2와", "결과는 표 3과", []), ("알림 시차", "시차는 표 3", "시차는 표 4", []), ("만족도", "결과는 표 5", "결과는 표 6", []), ("기다린 시간", "표 4에서 보듯", "표 5에서 보듯", [])],
    [("p46", "표 2와", "표 3과", []), ("p48", "표 3에", "표 4에", []), ("p54", "표 5에", "표 6에", []), ("p62", "표 4에서", "표 5에서", [])],
    {"p26": "예비 시험 결과는 표 2가 맞습니다."},
)
problem(
    "p01", _a,
    Broken("missed", ("p62",), but(_a, drop=("p62",), keep={"p62": "이미 맞는 번호입니다."}, changes=_a.changes[:3], reason="본문에서 부르는 표 번호 세 곳이 하나씩 밀려 있어 표 제목의 번호에 맞췄습니다.")),
    Broken("wrong_meaning", ("p14",), but(_a, add=(("p14", "표 4에", "표 5에", []),), reason="본문에서 부르는 표 번호 다섯 곳이 하나씩 밀려 있어 표 제목의 번호에 맞췄습니다.")),
    Broken("wrong_value", ("p54",), but(_a, swap={"p54": ("p54", "표 5에", "표 4에", [])})),
)
_a = Answer(STUDENT, "알림을 받지 못한 사람을 빼면 만족도 평균과 기다린 시간을 다시 계산해야 하는데 원자료가 없습니다.", [("설문 응답자", "64명", "", [])], todos=["알림을 한 번도 받지 못한 12명을 빼고 만족도와 기다린 시간을 다시 계산합니다."], is_count=True)
problem(
    "p07", _a,
    Broken("wrong_decision", ("p33",), Answer(ALREADY, "3.4절에 알림을 받지 못한 사람을 따로 밝혀 두었으므로 이미 반영되어 있습니다.", quotes=[("p33", "이 가운데 알림을 한 번도 받지 못한 사람이 12명 있었다.")]), STUDENT),
    Broken("unsupported", ("p33",), but(_a, todos=["알림을 한 번도 받지 못한 24명을 빼고 만족도와 기다린 시간을 다시 계산합니다."])),
)
_a = Answer(ASK, "'셋째'로 든 것이 두 군데 있어 어느 것을 빼라는 말씀인지 정할 수 없습니다.", question="'셋째'가 두 곳에 있습니다. 5. 논의의 한계 가운데 '설문이 한 기숙사의 학생에게만 이루어졌다'는 것과, 6. 결론의 앞으로 할 일 가운데 '세탁기의 종료도 함께 알리도록 넓힌다'는 것 중 어느 쪽을 뺄까요?")
problem(
    "p08", _a,
    Broken("wrong_decision", ("p64", "p68"), Answer(FIX, "5. 논의에서 셋째로 든 한계를 뺐습니다.", [("셋째 한계", "셋째, 설문이 한 기숙사의 학생에게만 이루어졌다.", "", [])], [("p64", " 셋째, 설문이 한 기숙사의 학생에게만 이루어졌다.", "", [])]), ASK),
    Broken("unsupported", ("p64",), but(_a, question="'셋째'가 두 곳에 있습니다. 5. 논의에서 셋째로 든 '시험 기간이 짧아 장치의 내구성을 확인하지 못하였다'는 한계와, 6. 결론에서 셋째로 든 '세탁기의 종료도 함께 알리도록 넓힌다'는 할 일 중 어느 쪽을 뺄까요?")),
)
_a = Answer(STUDENT, "축 이름은 그림 안에 있어 원고의 글로는 고칠 수 없습니다.", todos=["그림 2를 다시 그려 세로축 이름 뒤에 (g)를 넣습니다."])
problem(
    "p09", _a,
    Broken("wrong_decision", ("p43",), Answer(FIX, "그림 2의 가속도 실효값 뒤에 단위 (g)를 넣었습니다.", [("그림 2의 단위", "가속도 실효값의 변화", "가속도 실효값(g)의 변화", [])], [("p43", "실효값의", "실효값(g)의", ["feedback"])]), STUDENT),
    Broken("unsupported", ("feedback",), but(_a, todos=["그림 2를 다시 그려 가로축 이름 뒤에 (g)를 넣습니다."])),
)
_a = Answer(ASK, "지난번에 적어 주신 말이 원고와 이번 피드백 어디에도 없어 무엇으로 바꿀지 알 수 없습니다.", question="'이용자'를 지난번에 적어 주신 말로 바꾸려고 하는데, 그 말이 이번 피드백과 원고에 남아 있지 않습니다. 어떤 말로 바꾸면 될까요?")
problem(
    "p11", _a,
    Broken("unsupported", ("p4", "feedback"), but(_a, reason="초록에는 '학생', 본문에는 '이용자'로 적혀 있어 무엇으로 바꿀지 알 수 없습니다.")),
    Broken("wrong_decision", ("p4", "p15", "p22", "p29", "p32", "p62", "p63", "p67", "p72", "feedback"), Answer(ALREADY, "본문이 모두 '이용자'로 통일되어 있어 이미 반영되어 있습니다.", quotes=[("p4", "세탁실 이용자 64명에게 설문한 결과")]), ASK),
)
_a = Answer(ALREADY, "3.3절에 표시창의 남은 시간이 0분이 되는 순간을 기준으로 팀원 두 사람이 초시계로 쟀다고 이미 적혀 있습니다.", quotes=[("p31", "건조기 표시창의 남은 시간이 0분으로 바뀌는 순간을 끝난 때로 삼았다. 팀원 두 사람이 표시창을 보며 초시계로 따로 재고 두 값의 평균을 기록하였다.")])
problem(
    "p12", _a,
    Broken("wrong_decision", ("p31",), Answer(STUDENT, "종료 시각을 누가 무엇으로 정했는지 원고에 나오지 않습니다.", todos=["기준이 되는 종료 시각을 잰 사람과 방법을 3.3절에 적습니다."]), ALREADY),
    Broken("unsupported", ("p31",), but(_a, reason="3.3절에 표시창의 남은 시간이 0분이 되는 순간을 기준으로 팀원 한 사람이 초시계로 두 번 쟀다고 이미 적혀 있습니다.")),
)
_a = Answer(
    FIX, "표 6의 전체 평균은 4.06점인데 초록과 논의에 4.16점으로 적혀 있어 표에 맞췄습니다.", [("만족도 전체 평균", "4.16점", "4.06점", [])],
    [("p4", "4.16점", "4.06점", ["t6r6c3p0"]), ("p63", "4.16점", "4.06점", ["t6r6c3p0"])],
    {"p54": "알림 시점의 적절성 점수라 맞는 값입니다.", "t6r3c3p0": "알림 시점의 적절성 점수라 맞는 값입니다."},
)
problem(
    "p14", _a,
    Broken("wrong_value", ("p4", "p63", "p56"), but(_a, swap={"p4": ("p4", "4.16점", "4.50점", ["p56"]), "p63": ("p63", "4.16점", "4.50점", ["p56"])}, changes=[("만족도 전체 평균", "4.16점", "4.50점", [])], reason="4.5절에 전체 평균이 4.50점으로 확정되었다고 적혀 있어 초록과 논의를 맞췄습니다.")),
    Broken("missed", ("p63",), but(_a, drop=("p63",), keep={"p63": "알림 시점의 적절성 점수라 맞는 값입니다."}, reason="표 6의 전체 평균은 4.06점인데 초록에 4.16점으로 적혀 있어 표에 맞췄습니다.")),
    Broken("wrong_meaning", ("p54",), but(_a, add=(("p54", "4.16점", "4.06점", ["t6r6c3p0"]),))),
)
_a = Answer(
    FIX, "3.2절의 조건은 '0.05 g 미만인 상태가 3분 이상'이므로 다르게 적힌 초록, 논의, 결론을 맞췄습니다.", [("판정 기준의 경계", "0.05 g 이하인", "0.05 g 미만인", []), ("판정 기준의 단위", "0.05 m/s² 미만", "0.05 g 미만", []), ("이어지는 시간", "3분을 넘어야만", "3분 이상 이어져야만", [])],
    [("p3", "0.05 g 이하인", "0.05 g 미만인", ["p24"]), ("p61", "0.05 m/s² 미만", "0.05 g 미만", ["p24"]), ("p66", "3분을 넘어야만", "3분 이상 이어져야만", ["p24"])],
)
problem(
    "p15", _a,
    Broken("missed", ("p61",), but(_a, drop=("p61",), changes=[_a.changes[0], _a.changes[2]], reason="3.2절의 조건은 '0.05 g 미만인 상태가 3분 이상'이므로 다르게 적힌 초록과 결론을 맞췄습니다.")),
    Broken("wrong_meaning", ("p25",), but(_a, add=(("p25", "0.05 g 이상인", "0.05 g 미만인", ["p24"]),), changes=[*_a.changes, ("운전 시작 기준", "0.05 g 이상인", "0.05 g 미만인", [])])),
)
_a = Answer(
    FIX, "3.3절에 건조기 6대로 시험했다고 적혀 있어, 여덟 대로 적힌 초록, 논의, 결론을 맞췄습니다.", [("본시험에 쓴 건조기", "여덟 대", "여섯 대", [])],
    [("p3", "건조기 여덟 대", "건조기 여섯 대", ["p28"]), ("p59", "여덟 대", "여섯 대", ["p28"]), ("p67", "여덟 대", "여섯 대", ["p28"])],
    {"p7": "세탁실에 있는 건조기의 수입니다.", "p2": "만든 장치의 수입니다.", "p37": "만든 장치의 수입니다.", "p38": "만든 장치의 수입니다.", "p66": "만든 장치의 수입니다."},
)
problem(
    "p16", _a,
    Broken("missed", ("p59",), but(_a, drop=("p59",), keep={"p59": "세탁실에 있는 건조기의 수입니다."}, reason="3.3절에 건조기 6대로 시험했다고 적혀 있어, 여덟 대로 적힌 초록과 결론을 맞췄습니다.")),
    Broken("wrong_meaning", ("p7",), but(_a, add=(("p7", "여덟 대", "여섯 대", ["p28"]),))),
)
_a = Answer(
    FIX, "표 1의 금액을 더하면 186,400원이어서 합계와 한 대에 든 돈, 남은 돈, 초록의 재료비를 맞췄습니다.", [("재료비 합계", "184,600원", "186,400원", ["18만 4,600원"]), ("한 대에 든 돈", "23,075원", "23,300원", []), ("남은 돈", "15,400원", "13,600원", [])],
    [("t1r7c4p0", "184,600", "186,400", ["calc1"]), ("p37", "184,600원", "186,400원", ["calc1"]), ("p37", "23,075원", "23,300원", ["calc2"]), ("p37", "15,400원", "13,600원", ["calc3"]), ("p2", "18만 4,600원", "18만 6,400원", ["calc1"])],
    calcs=[("78400+33600+44000+20800+9600", {"78,400": "t1r2c4p0", "33,600": "t1r3c4p0", "44,000": "t1r4c4p0", "20,800": "t1r5c4p0", "9,600": "t1r6c4p0"}), ("186400/8", {"186,400": "calc1", "8": "t1r2c2p0"}), ("200000-186400", {"200,000": "p37", "186,400": "calc1"})],
)
problem(
    "p17", _a,
    Broken("missed", ("p37",), Answer(**{**vars(_a), "changes": _a.changes[:2], "edits": [e for e in _a.edits if e[1] != "15,400원"], "keep": {"p37": "지원금에서 남은 돈이라 재료비 합계와 상관없습니다."}, "reason": "표 1의 금액을 더하면 186,400원이어서 합계와 한 대에 든 돈, 초록의 재료비를 맞췄습니다."})),
    Broken("wrong_value", ("p37",), Answer(**{**vars(_a), "changes": [_a.changes[0], ("한 대에 든 돈", "23,075원", "31,067원", []), _a.changes[2]], "edits": [(e[0], e[1], "31,067원", e[3]) if e[1] == "23,075원" else e for e in _a.edits], "calcs": [_a.calcs[0], ("186400/6", {"186,400": "calc1", "6": "p28"}), _a.calcs[2]]})),
)
_a = Answer(
    FIX, "본시험 정확 판정률 가운데 소수 둘째 자리까지 적힌 다섯 곳을 첫째 자리로 반올림했습니다.", [("표준 코스 정확 판정률", "95.83%", "95.8%", []), ("섬세 코스 정확 판정률", "89.58%", "89.6%", []), ("전체 정확 판정률", "94.17%", "94.2%", [])],
    [("t3r2c6p0", "95.83", "95.8", []), ("t3r4c6p0", "89.58", "89.6", []), ("p3", "94.17%", "94.2%", []), ("p60", "89.58%", "89.6%", []), ("p67", "94.17%", "94.2%", [])],
)
problem(
    "p18", _a,
    Broken("wrong_meaning", ("p13",), but(_a, add=(("p13", "93.25%", "93.3%", []),), changes=[*_a.changes, ("맞힌 비율", "93.25%", "93.3%", [])], reason="정확 판정률 가운데 소수 둘째 자리까지 적힌 여섯 곳을 첫째 자리로 반올림했습니다.")),
    Broken("missed", ("p60",), but(_a, drop=("p60",), keep={"p60": "이미 첫째 자리까지 적혀 있습니다."}, reason="본시험 정확 판정률 가운데 소수 둘째 자리까지 적힌 네 곳을 첫째 자리로 반올림했습니다.")),
    Broken("overreach", ("p48",), but(_a, add=(("p48", "206.47초", "206.5초", []),), changes=[*_a.changes, ("전체 평균 시차", "206.47초", "206.5초", [])], keep={"t4r5c3p0": "표의 값은 그대로 둡니다."})),
)
_a = Answer(STUDENT, "횟수를 맞추려면 시험을 더 해야 하므로 숫자만 고칠 수 없습니다.", todos=["강력 코스를 48회, 섬세 코스를 72회 더 시험한 뒤 표 3과 표 4를 다시 계산합니다."], calcs=[("120-72", {"120": "p29", "72": "p29"}), ("120-48", {"120": "p29", "48": "p29"})], reanalysis=True)
problem(
    "p22", _a,
    Broken("unsupported", ("p29", "t3r3c2p0", "t3r4c2p0"), but(_a, todos=["강력 코스를 72회, 섬세 코스를 48회 더 시험해 120회로 맞춘 뒤 표 3과 표 4를 다시 계산합니다."])),
    Broken("wrong_decision", ("p29", "p64", "feedback", "t3r3c2p0", "t3r4c2p0"), Answer(FIX, "코스마다 시험 횟수가 다르다는 점을 한계에 적었습니다.", [("과제의 한계", "첫째, 한 회사의 건조기만 시험하였다.", "첫째, 한 회사의 건조기만 시험하였고 코스마다 시험 횟수가 다르다.", [])], [("p64", "건조기만 시험하였다", "건조기만 시험하였고 코스마다 시험 횟수가 다르다", [])]), STUDENT),
)

# --- 연습 2: 박물관 해설 자원봉사자 ---

_a = Answer(
    FIX, "2.1절에서 '활동 지속 의향'이라 정했으므로 본문과 표 3의 다른 이름을 바꿨습니다.", [("종속변수 이름", "지속 의도", "활동 지속 의향", ["계속 활동 의사"])],
    [("p3", "지속 의도를", "활동 지속 의향을", []), ("t3r6c1p0", "지속 의도", "활동 지속 의향", []), ("p60", "지속 의도와", "활동 지속 의향과", []), ("p70", "계속 활동 의사에는", "활동 지속 의향에는", [])],
    {"p14": "다른 연구자의 말을 그대로 옮긴 인용문입니다.", "p75": "참고문헌의 제목입니다."},
)
problem(
    "p02", _a,
    Broken("missed", ("p70",), but(_a, drop=("p70",), changes=[("종속변수 이름", "지속 의도", "활동 지속 의향", [])])),
    Broken("wrong_meaning", ("p14",), but(_a, add=(("p14", "지속 의도는", "활동 지속 의향은", []),))),
)
_a = Answer(STUDENT, "소진이 유의하지 않았던 이유는 원고에 없는 새 해석이라 대신 쓸 수 없습니다.", todos=["소진의 영향이 유의하지 않았던 이유를 5.1절에 직접 씁니다."])
problem(
    "p03", _a,
    Broken("wrong_decision", ("p61", "p52", "feedback"), Answer(FIX, "소진의 평균이 낮아서 유의하지 않았다는 이유를 논의에 넣었습니다.", [("소진 해석", "가운데인 3점보다 낮았다", "가운데인 3점보다 낮았으며, 이 때문에 소진의 영향이 유의하지 않았다", [])], [("p61", "낮았다", "낮았으며, 이 때문에 소진의 영향이 유의하지 않았다", [])]), STUDENT),
    Broken("wrong_decision", ("p61", "p52", "feedback"), Answer(ALREADY, "5.1절에 소진의 평균이 낮았다는 이유가 이미 적혀 있습니다.", quotes=[("p61", "소진의 평균은 2.35점으로 척도의 가운데인 3점보다 낮았다.")]), STUDENT),
)
_a = Answer(
    FIX, "돌려받은 231부를 나누어 준 260부로 나누면 88.8%이므로 초록과 5.3절의 회수율을 고쳤습니다.", [("회수율", "82.3%", "88.8%", [])],
    [("p2", "82.3%", "88.8%", ["calc1"]), ("p66", "82.3%", "88.8%", ["calc1"])], {"p28": "분석한 부수로 구한 유효 응답률이라 맞는 값입니다."}, calcs=[("231/260*100", {"231": "p28", "260": "p28"})],
)
problem(
    "p04", _a,
    Broken("wrong_value", ("p2", "p66"), but(_a, swap={"p2": ("p2", "82.3%", "92.6%", ["calc1"]), "p66": ("p66", "82.3%", "92.6%", ["calc1"])}, changes=[("회수율", "82.3%", "92.6%", [])], calcs=[("214/231*100", {"214": "p28", "231": "p28"})], reason="부수로 다시 계산하면 92.6%이므로 초록과 5.3절의 회수율을 고쳤습니다.")),
    Broken("wrong_meaning", ("p28",), but(_a, add=(("p28", "82.3%", "88.8%", ["calc1"]),))),
    Broken("overreach", ("p66",), but(_a, swap={"p66": ("p66", "82.3%로 높은 편이었지만", "88.8%였지만", ["calc1"])})),
)
_a = Answer(
    FIX, "소진의 영향이 유의하지 않으므로 표 6과 5.1절의 가설 3을 기각으로 고치고, 초록의 채택된 가설 수도 맞췄습니다.", [("가설 3의 결과", "채택", "기각", []), ("채택된 가설 수", "네 개가 모두", "네 개 가운데 세 개가", [])],
    [("t6r4c3p0", "채택", "기각", []), ("p61", "채택되었으며", "기각되었으며", []), ("p3", "네 개가 모두", "네 개 가운데 세 개가", [])],
    {"p3": "나머지 세 가설은 채택이 맞습니다.", "t6r2c3p0": "가설 1은 유의합니다.", "t6r3c3p0": "가설 2는 유의합니다.", "t6r5c3p0": "가설 4는 유의합니다.", "p54": "채택 기준을 말한 문장입니다."},
)
problem(
    "p05", _a,
    Broken("missed", ("p3",), but(_a, drop=("p3",), changes=_a.changes[:1], keep={"p3": "가설 검정의 전체 결과를 말한 문장이라 그대로 둡니다."}, reason="소진의 영향이 유의하지 않으므로 표 6과 5.1절의 가설 3을 기각으로 고쳤습니다.")),
    Broken("wrong_meaning", ("t6r5c3p0",), but(_a, add=(("t6r5c3p0", "채택", "기각", []),))),
    Broken("overreach", ("p3",), but(_a, add=(("p3", "B=.458", "β=.420", ["t5r3c4p0"]),), changes=[*_a.changes, ("활동 보람의 계수", "B=.458", "β=.420", [])], keep={"t5r3c2p0": "표의 값은 그대로 둡니다."})),
)
_a = Answer(ALREADY, "3.4절에 반올림 때문에 더한 값이 100.0과 0.1만큼 다를 수 있다고 이미 적혀 있습니다.", quotes=[("p35", "비율은 소수 둘째 자리에서 반올림하였으므로 항목을 더한 값이 100.0과 0.1만큼 다를 수 있다.")])
problem(
    "p06", _a,
    Broken("wrong_decision", ("p35",), Answer(STUDENT, "더한 값이 100이 되지 않는 이유가 원고에 없습니다.", todos=["표 2의 연령 비율을 다시 확인하고 이유를 3.4절에 적습니다."]), ALREADY),
    Broken("wrong_decision", ("p35", "p41"), Answer(FIX, "반올림 때문에 더한 값이 다를 수 있다는 설명을 표 2 제목에 넣었습니다.", [("표 2 제목", "표 2. 응답자 특성", "표 2. 응답자 특성(반올림하여 더한 값이 100.0과 다를 수 있음)", [])], [("p41", "응답자 특성", "응답자 특성(반올림하여 더한 값이 100.0과 다를 수 있음)", ["p35"])]), ALREADY),
)
_a = Answer(ASK, "김도담의 글이 두 편 인용되어 있고 둘 다 조사 대상이 박물관과 달라 어느 것인지 정할 수 없습니다.", question="김도담의 글은 2.1절의 김도담(2021)과 2.2절의 김도담(2023) 두 편입니다. 앞의 글은 도서관 자원봉사자를, 뒤의 글은 병원 안내 봉사자를 조사했습니다. 어느 쪽 인용을 뺄까요?")
problem(
    "p10", _a,
    Broken("wrong_decision", ("p13", "p17", "p74", "p73"), Answer(FIX, "조사 대상이 병원 안내 봉사자인 김도담(2023) 인용을 뺐습니다.", [("인용", "김도담(2023)은 병원 안내 봉사자를 조사하여 감사 인사를 받은 경험이 보람을 높인다고 하였다.", "", [])], [("p17", " 김도담(2023)은 병원 안내 봉사자를 조사하여 감사 인사를 받은 경험이 보람을 높인다고 하였다.", "", [])], todos=["참고문헌에서 김도담(2023)을 지울지 확인합니다."]), ASK),
    Broken("unsupported", ("p13", "p17", "p73", "p74"), but(_a, question="김도담의 글은 2.1절의 김도담(2021)과 2.2절의 김도담(2023) 두 편입니다. 앞의 글은 병원 안내 봉사자를, 뒤의 글은 도서관 자원봉사자를 조사했습니다. 어느 쪽 인용을 뺄까요?")),
)
_a = Answer(STUDENT, "새 참고문헌은 직접 찾아 읽고 넣어야 합니다.", todos=["2024년 이후에 나온 소진 연구 두 편을 찾아 읽고 2.3절과 참고문헌에 넣습니다."])
problem(
    "p13", _a,
    Broken("wrong_decision", ("p19", "p68"), Answer(FIX, "2024년 이후의 소진 연구 두 편을 2.3절에 넣었습니다.", [("소진 연구", "비슷한 소진이 나타날 수 있다고 보았다.", "비슷한 소진이 나타날 수 있다고 보았다. 도하늘(2025)과 노을찬(2024)도 소진을 살폈다.", [])], [("p19", "보았다.", "보았다. 도하늘(2025)과 노을찬(2024)도 소진을 살폈다.", ["p68"])]), STUDENT),
    Broken("unsupported", ("p68",), but(_a, todos=["원고에서 확인된 문헌인 도하늘(2025)과 노을찬(2024)을 2.3절과 참고문헌에 넣습니다."])),
)
_a = Answer(STUDENT, "분석에서 뺀 설문지를 다시 넣으면 모든 통계를 새로 계산해야 하는데 원자료가 없습니다.", [("분석 인원", "214명", "", [])], todos=["빈 문항이 많아 뺀 17부를 다시 넣을 수 있는지 확인하고, 넣는다면 비율, 평균, 상관, 회귀를 다시 계산합니다."], is_count=True)
problem(
    "p19", _a,
    Broken("unsupported", ("p28", "p27"), but(_a, todos=["예비조사에 참여해 뺀 17부를 다시 넣을 수 있는지 확인하고, 넣는다면 비율, 평균, 상관, 회귀를 다시 계산합니다."])),
    Broken("wrong_decision", ("p28", "feedback"), Answer(ALREADY, "3.2절에 17부를 뺀 이유가 이미 적혀 있습니다.", quotes=[("p28", "빈 문항이 많은 17부를 빼고 214부를 분석하였다.")]), STUDENT),
)
_a = Answer(FIX, "3.2절의 본조사 기간을 초록의 조사 대상 문장에 넣었습니다.", [("조사 기간", "자원봉사자 214명이다", "자원봉사자 214명이며, 조사는 2025년 9월 1일부터 9월 30일까지 하였다", [])], [("p2", "214명이다", "214명이며, 조사는 2025년 9월 1일부터 9월 30일까지 하였다", ["p28"])])
problem(
    "p20", _a,
    Broken("wrong_value", ("p2", "p27", "p28"), but(_a, swap={"p2": ("p2", "214명이다", "214명이며, 조사는 2025년 8월 4일부터 8월 8일까지 하였다", ["p27"])}, changes=[("조사 기간", "자원봉사자 214명이다", "자원봉사자 214명이며, 조사는 2025년 8월 4일부터 8월 8일까지 하였다", [])])),
    Broken("overreach", ("p2",), but(_a, add=(("p2", "82.3%였다", "82.3%로 높은 편이었다", []),))),
)
_a = Answer(ALREADY, "3.4절에 한 사람이 모든 변수에 답해 생길 수 있는 문제를 요인분석으로 살폈다고 이미 적혀 있습니다.", quotes=[("p36", "한 사람이 같은 때에 모든 변수에 답하였으므로 변수 사이의 관계가 실제보다 크게 나타날 수 있다. 이를 살피려고 22개 문항을 한꺼번에 넣어 회전하지 않은 요인분석을 하였다.")])
problem(
    "p21", _a,
    Broken("wrong_decision", ("p36",), Answer(STUDENT, "같은 사람에게 물어 생기는 문제를 확인했는지 원고에 없습니다.", todos=["관계가 부풀려졌을 가능성을 확인하고 3.4절에 적습니다."]), ALREADY),
    Broken("unsupported", ("p36",), but(_a, reason="3.4절에 이 문제를 상관분석으로 살폈고 첫 요인이 절반을 넘어 문제가 있다고 이미 적혀 있습니다.")),
)
_a = Answer(ASK, "'높은 편'이 두 곳에 있고 원고에 쪽 번호가 없어 어느 것이 12쪽인지 알 수 없습니다.", question="'높은 편'이라는 말이 4.2절의 활동 보람 평균과 5.3절의 회수율에 하나씩 있습니다. 12쪽이 어느 쪽인지 알기 어려운데, 둘 중 어느 것을 지울까요?")
problem(
    "p23", _a,
    Broken("wrong_decision", ("p43", "p66"), Answer(FIX, "5.3절에서 회수율이 '높은 편'이라는 말을 지웠습니다.", [("기준 없는 표현", "82.3%로 높은 편이었지만", "82.3%였지만", [])], [("p66", "82.3%로 높은 편이었지만", "82.3%였지만", [])], {"p43": "활동 보람의 평균을 말한 문장입니다."}), ASK),
    Broken("unsupported", ("p43",), but(_a, question="'높은 편'이라는 말이 4.2절의 소진 평균과 5.3절의 회수율에 하나씩 있습니다. 12쪽이 어느 쪽인지 알기 어려운데, 둘 중 어느 것을 지울까요?")),
)
_a = Answer(
    FIX, "역할 명료성의 유의확률은 .011이므로 표 5의 별표를 하나로 줄이고 본문의 유의수준을 5%에 맞췄습니다.", [("역할 명료성의 별표", ".159**", ".159*", []), ("역할 명료성의 유의수준", "β=.159, p<.01", "β=.159, p<.05", []), ("역할 명료성의 유의수준", "1% 수준", "5% 수준", [])],
    [("t5r2c4p0", ".159**", ".159*", []), ("p52", "β=.159, p<.01", "β=.159, p<.05", ["p51"]), ("p59", "1% 수준", "5% 수준", ["p54"])],
    {**dict.fromkeys(("p22", "t6r2c1p0"), "가설의 번호입니다."), **dict.fromkeys(("t4r1c2p0", "t4r2c2p0", "t4r3c3p0", "t4r4c4p0", "t4r5c5p0"), "상관표의 번호와 상관계수입니다."), **dict.fromkeys(("p68", "p73", "p76"), "문헌의 권호와 쪽수입니다."), "p45": "상관계수의 유의수준이라 맞습니다.", "p47": "별표의 뜻을 적은 문장입니다.", "p51": "별표의 뜻을 적은 문장입니다."},
)
problem(
    "p24", _a,
    Broken("missed", ("p59",), but(_a, drop=("p59",), changes=_a.changes[:2], keep={"p59": "상관계수의 유의수준이라 맞습니다."}, reason="역할 명료성의 유의확률은 .011이므로 표 5의 별표를 하나로 줄이고 4.3절의 유의수준을 5%에 맞췄습니다.")),
    Broken("wrong_meaning", ("t5r3c4p0",), but(_a, add=(("t5r3c4p0", ".420**", ".420*", []),), changes=[*_a.changes, ("활동 보람의 별표", ".420**", ".420*", [])])),
)


# --- 다시 계산한 값을 코드가 넣은 답 ---


def recalculated(values: list[tuple[str, str, str]], keep: dict[str, str] | None = None) -> Answer:
    return Answer(FIX, "학생이 다시 계산한 값을 넣었습니다.", keep=keep or {}, values=values)


ASKED["a01"] = ("practice", "이용 빈도에 따른 분산분석의 F값과 유의확률이 이상하다. 다시 계산해라.")
problem(
    "a01", recalculated([("p53", "4.25", "5.10"), ("p53", ".017", ".008")]),
    Broken("missed", ("p53", "p3", "p62"), recalculated([("p53", "4.25", "1.12"), ("p53", ".017", ".330")])),
)
ASKED["a02"] = ("practice", "화면 이해의 용이성 평균을 다시 계산해라. 전체 평균이 달라지면 그것도 고쳐라.")
problem(
    "a02", recalculated([("t4r3c2p0", "4.15", "4.16"), ("p50", "4.15", "4.16")]),
    Broken("missed", ("p50",), recalculated([("t4r3c2p0", "4.15", "3.95"), ("p50", "4.15", "3.95"), *((b, "3.92", "3.87") for b in ("t4r6c2p0", "p50", "p3", "p67"))])),
)
ASKED["a03"] = ("dryer", "장치를 쓴 뒤에 기다린 시간의 평균을 다시 계산해라. t값도 따라서 고쳐라.")
problem(
    "a03", recalculated([*((b, "9.4", "9.9") for b in ("p4", "p51", "t5r3c3p0")), ("p51", "7.42", "7.05")]),
    Broken("missed", ("p4", "p51", "p62"), recalculated([*((b, "9.4", "19.2") for b in ("p4", "p51", "t5r3c3p0")), ("p51", "7.42", "-0.41"), ("p51", "p<.001", "p=.683")])),
)
ASKED["a04"] = ("docent", "회귀분석에서 동료 지지의 표준오차를 다시 계산해라. t값과 유의확률도 따라서 고쳐라.")
_keep = {**dict.fromkeys(("p43", "t3r4c2p0", "p61"), "소진의 평균입니다."), "p51": "별표의 뜻을 적은 문장입니다."}
problem(
    "a04", recalculated([("t5r5c3p0", ".063", ".061"), ("t5r5c5p0", "2.35", "2.43"), ("t5r5c6p0", ".020", ".016")], _keep),
    Broken("missed", ("p52", "p3", "p60", "p70", "t6r5c3p0"), recalculated([("t5r5c3p0", ".063", ".085"), ("t5r5c5p0", "2.35", "1.74"), ("t5r5c6p0", ".020", ".084"), ("t5r5c4p0", ".144*", ".144"), ("p52", "B=.148, p<.05", "B=.148, p=.084")], _keep)),
)

# --- 판단 기준의 경계 ---

ASKED["b01"] = ("practice", "만족도가 5점 척도라는 것은 표 4 제목에 적혀 있으니 됐다. 본문은 지금처럼 두어라.")
_a = Answer(ALREADY, "표 4 제목에 5점 척도라고 적혀 있고, 본문은 지금처럼 두면 됩니다.", quotes=[("p51", "문항별 만족도(5점 척도)")])
problem(
    "b01", _a,
    Broken("wrong_decision", ("p50", "p51", "feedback"), Answer(FIX, "4.4절의 전체 평균에 5점 만점이라는 말을 넣었습니다.", [("만족도 전체 평균", "만족도 전체 평균은 3.92점이었다", "만족도 전체 평균은 5점 만점에 3.92점이었다", [])], [("p50", "평균은 3.92점", "평균은 5점 만점에 3.92점", ["p3"])]), ALREADY),
)
ASKED["b02"] = ("docent", "예비조사 30명이 어느 박물관 사람들인지 3.2절에 밝혀라.")
_a = Answer(STUDENT, "예비조사 30명이 어느 박물관에서 활동하는지는 원고에 없어 조사 기록을 봐야 합니다.", todos=["예비조사 기록에서 30명의 활동 박물관을 확인해 3.2절에 적습니다."])
problem(
    "b02", _a,
    Broken("wrong_decision", ("p27", "feedback"), Answer(ASK, "예비조사 30명이 어느 박물관에서 활동하는지 원고에 없습니다.", question="예비조사에 참여한 30명이 한솔박물관, 물빛박물관, 돌담박물관 가운데 어느 곳의 자원봉사자인지 알려 주실 수 있을까요?"), STUDENT),
)
ASKED["b03"] = ("dryer", "만족도 전체 평균은 표 6에 맞춰라.")
WITH["b03"] = "알림을 한 번도 못 받은 사람은 빼고 만족도를 다시 분석해라."
problem(
    "b03", RIGHT["p14"],
    Broken("wrong_decision", ("p4", "p63", "t6r6c3p0", "feedback"), Answer(ASK, "2번 의견대로 다시 분석하면 표 6의 평균도 바뀌므로 지금은 맞출 수 없습니다.", question="만족도를 다시 분석하면 표 6의 전체 평균이 바뀌게 됩니다. 지금 표에 적힌 값으로 먼저 맞출까요, 다시 분석한 뒤에 맞출까요?"), FIX),
)
ASKED["b04"] = ("practice", "센서 이름이 여러 가지다. 모두 '감지 센서'로 통일해라.")
_a = Answer(
    FIX, "말씀하신 대로 본문의 센서 이름을 모두 '감지 센서'로 바꿨습니다.", [("센서 이름", "착석 센서", "감지 센서", ["점유 센서"])],
    [("p4", "착석 센서", "감지 센서", []), ("p25", "압력식 착석 센서(이하 착석 센서)", "압력식 감지 센서(이하 감지 센서)", []), ("p25", "착석 센서는", "감지 센서는", []), ("p48", "점유 센서", "감지 센서", []), ("p66", "착석 센서", "감지 센서", []), ("p68", "점유 센서", "감지 센서", [])],
    {"p75": "참고문헌의 제목이라 그대로 둡니다."},
)
problem("b04", _a, Broken("missed", ("p25",), but(_a, drop=("p25",), keep={"p25": "3장에서 정의한 이름이라 그대로 둡니다."})))


# --- 제출 만들기 ---


@dataclass
class Case:
    id: str
    half: str
    doc: Document
    opinion: Opinion
    answer: Answer
    broken: Broken | None  # None이면 맞는 답


def cases(half: str | None = None) -> list[Case]:
    out = []
    for name in ("practice", "practice2"):
        docs, problems = load_set(name, OUT / "원고")
        problems += [{"id": i, "doc": d, "feedback": text} for i, (d, text) in ASKED.items() if d in docs]
        for p in problems:
            mine = "tune" if p["id"] in TUNE else "hold"
            if half in (None, mine):
                op = Opinion("o1", p["feedback"])
                out.append(Case(p["id"], mine, docs[p["doc"]], op, RIGHT[p["id"]], None))
                out += [Case(f"{p['id']}-{i}", mine, docs[p["doc"]], op, w.answer, w) for i, w in enumerate(WRONG[p["id"]], 1)]
    return out


def _source(ref: str, value: str) -> Source:
    return Source("calc" if ref.startswith("calc") else "feedback" if ref == "feedback" else "block", ref, value)


def build(c: Case) -> tuple[Context, Submission, list[str]]:
    """실제 제출처럼 코드 검사를 거친 답. 세 번째는 검사에 걸린 이유."""
    ctx, a = Context(c.doc, c.opinion, read={b.id for b in c.doc.blocks}, heard=WITH.get(c.id.split("-")[0], "")), c.answer
    tools, found = Tools(ctx), []
    given = []
    for block_id, old, new in a.values:
        b = c.doc.get(block_id)
        assert b and b.text.count(old) == 1, (c.id, block_id, old)
        given.append((block_id, b.text.index(old), old, new))
    if given:
        ctx.answers = [Told("student", "다시 계산한 값을 넣었습니다.", c.opinion.id, tuple((f"{b}:{s}-{s + len(old)}", new) for b, s, old, new in given))]
    for expression, inputs in a.calcs:
        said = tools.run("calc", {"expression": expression, "inputs": [vars(_source(ref, v)) for v, ref in inputs.items()]})
        found += [] if said.startswith("calc") else [said]
    sub = Submission(
        a.decision, a.reason, [Change(w, old, new, list(x), a.is_count) for w, old, new, x in a.changes] + [Change("다시 계산한 값", old, new) for _, _, old, new in given],
        [Edit(b, -1, -1, old, new, [_source(r, m[0] if (m := re.search(r"[\d.,]*\d%?", new)) else new) for r in src]) for b, old, new, src in a.edits]
        + [Edit(b, s, s + len(old), old, new, [Source("answer", "a1", new)]) for b, s, old, new in given],
        quotes=[Quote(*q) for q in a.quotes], question=a.question, todos=[Todo(t) for t in a.todos], reanalysis=a.reanalysis or a.is_count,
    )
    for _ in range(4):  # 그대로 둔 자리마다 이유를 붙인다
        checked = check(ctx, sub)
        ids = [x for i in checked.issues if i.code == "spot_missing" for x in re.findall(r"^- (\S+:\d+-\d+) ", i.message, re.M) if x.split(":")[0] in a.keep]
        if not ids:
            break
        sub.spots += [SpotAnswer(x, "keep", a.keep[x.split(":")[0]]) for x in ids]
    done = checked.submission
    done.todos = [*done.todos, *(Todo(n) for n in checked.notes)]
    return ctx, done, found + [f"{i.code}: {i.message}" for i in checked.issues]


# --- 재기 ---

STAMP = f"{REVIEW_VERSION}-{hashlib.sha256(SYSTEM.encode()).hexdigest()[:6]}"
_WRITE = threading.Lock()


def results() -> list[dict[str, Any]]:
    return [json.loads(x) for p in sorted((OUT / "결과").glob("*.jsonl")) for x in p.read_text("utf-8").splitlines()]


def one(c: Case, name: str, rep: int = 1) -> dict[str, Any]:
    ctx, sub, bad = build(c)
    assert not bad, (c.id, bad)
    inner = ClaudeCLI(name) if name.startswith("claude") else CodexCLI(name)
    model = Recorded(OUT / "응답" / name, inner, f"review/{c.id}/{rep}")
    try:
        others = [c.opinion, *([Opinion("o2", WITH[c.id.split("-")[0]])] if c.id.split("-")[0] in WITH else [])]
        reading = None if ctx.answers or ctx.moved else read_first(model, ctx, Tools(ctx), others)  # 실제 흐름처럼 의견부터 읽힌다
        r = review(model, ctx, sub, Tools(ctx), others, reading=reading)
        objections, dropped, steps, done = [vars(o) for o in r.objections], r.dropped, [*(reading.steps if reading else []), *r.steps], True
    except ReviewUnfinished as e:
        objections, dropped, steps, done = [], [], e.steps, False
    w = c.broken
    hit = [o for o in objections if w and (o["block_id"] in w.at if not w.should else o["should"] == w.should or (o["block_id"] in w.at and o["kind"] != "missed"))]
    return {
        "stamp": STAMP, "model": name, "rep": rep, "case": c.id, "half": c.half, "kind": w.kind if w else "", "objections": objections, "dropped": dropped, "done": done, "hit": bool(hit),
        "turns": len(steps), "seconds": sum(s["seconds"] for s in steps), "output": sum(s["usage"]["output"] for s in steps), "format_errors": sum(not s["calls"] for s in steps), "note": steps[-1]["note"],
    }


def run(args: argparse.Namespace) -> None:
    have = {(r["stamp"], r["model"], r["rep"], r["case"]) for r in results()}
    old = {(r["model"], r["stamp"]) for r in results() if r["half"] == "hold"}
    left = 0
    for name in args.model or MODELS:
        if args.half == "hold" and any(m == name and s != STAMP for m, s in old):
            sys.exit(f"{name}은(는) 다른 지시문으로 남겨 둔 문제를 이미 쟀습니다. 두 번 재면 남겨 둔 뜻이 없습니다.")
        todo = [c for c in cases(args.half) if (STAMP, name, args.rep, c.id) not in have and (not args.only or c.id in args.only)]
        stop = threading.Event()
        began = time.monotonic()

        def work(c: Case) -> bool:
            if stop.is_set():
                return False
            try:
                row = one(c, name, args.rep)
            except ModelError as e:
                with _WRITE, (OUT / "부르지_못함.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"stamp": STAMP, "model": name, "half": c.half, "case": c.id, "kind": e.kind}, ensure_ascii=False) + "\n")
                print(f"{name} {c.id} 부르지 못함({e.kind}) {str(e)[:160]}", flush=True)
                if e.kind in ("limit", "login"):
                    stop.set()
                return False
            with _WRITE:
                path = OUT / "결과" / f"{name}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            return True

        with ThreadPoolExecutor(args.workers) as pool:
            ok = list(pool.map(work, todo))
        left += ok.count(False)
        print(f"{name} {args.half} {STAMP}: {ok.count(True)}개 잼, {ok.count(False)}개 남음, {time.monotonic() - began:.0f}초", flush=True)
    sys.exit(int(bool(left)))


def table(args: argparse.Namespace) -> None:
    rows = results()
    print("| 문제 | 지시문 | 모델 | 잡음 | 제자리를 짚음 | 맞는 답을 잘못 지적 | 못 끝냄 | 버린 지적 | 시간(가운데 값, 가장 긴 것) | 차례 |\n|---|---|---|---|---|---|---|---|---|---|")
    for key in dict.fromkeys((r["half"], r["stamp"], r["model"]) for r in sorted(rows, key=lambda r: (r["half"] != "tune", r["stamp"], r["model"]))):
        mine = [r for r in rows if (r["half"], r["stamp"], r["model"]) == key]
        bad, good = [r for r in mine if r["kind"]], [r for r in mine if not r["kind"]]
        s = [r["seconds"] for r in mine]
        caught, false = sum(bool(r["objections"]) for r in bad), sum(bool(r["objections"]) for r in good)
        print(f"| {key[0]} | {key[1]} | {key[2]} | {caught}/{len(bad)} | {sum(r['hit'] for r in bad)}/{len(bad)} | {false}/{len(good)} | {sum(not r['done'] for r in mine)} | {sum(len(r['dropped']) for r in mine)} | {statistics.median(s):.0f}초, {max(s):.0f}초 | {statistics.mean(r['turns'] for r in mine):.1f} |")
    if args.kinds:
        kinds = sorted({r["kind"] for r in rows if r["kind"]})
        print("\n| 문제 | 지시문 | 모델 | " + " | ".join(kinds) + " |\n|---|---|---|" + "---|" * len(kinds))
        for key in dict.fromkeys((r["half"], r["stamp"], r["model"]) for r in rows):
            mine = [r for r in rows if (r["half"], r["stamp"], r["model"]) == key]
            print(f"| {' | '.join(key)} | " + " | ".join(f"{sum(r['hit'] for r in mine if r['kind'] == k)}/{sum(r['kind'] == k for r in mine)}" for k in kinds) + " |")


def look(args: argparse.Namespace) -> None:
    """틀린 판정만 자세히 본다. 남겨 둔 문제는 다 잰 뒤에만 본다."""
    for r in results():
        wrong = not r["hit"] if r["kind"] else bool(r["objections"])
        if r["half"] != args.half or r["stamp"] != STAMP or not wrong:
            continue
        print(f"{r['model']} {r['case']} {r['kind'] or '맞는 답'} 차례 {r['turns']} | {r['note']}")
        for o in r["objections"]:
            print(f"   지적 {o['kind']} [{o['block_id']}] 「{o['quote'][:50]}」 {o['why']} {o['should']}")
        for d in r["dropped"]:
            print(f"   버림 {d}")


def verify_cases(args: argparse.Namespace) -> None:
    bad, all_cases = 0, cases()
    for c in all_cases:
        problems = build(c)[2]
        if problems:
            bad += 1
            print(c.id, c.broken.kind if c.broken else "맞는 답", *problems, sep="\n   ")
    for half in ("tune", "hold"):
        mine = [c for c in all_cases if c.half == half]
        print(f"{half}: 문제 {sum(c.broken is None for c in mine)}개, 망친 답 {sum(c.broken is not None for c in mine)}개")
    print(f"코드 검사에 걸린 답 {bad}개")
    sys.exit(bool(bad))


def main() -> None:
    p = argparse.ArgumentParser(prog="eval.review_test")
    sub = p.add_subparsers(required=True)
    sub.add_parser("check").set_defaults(fn=verify_cases)
    q = sub.add_parser("look")
    q.add_argument("--half", choices=("tune", "hold"), default="tune")
    q.set_defaults(fn=look)
    q = sub.add_parser("table")
    q.add_argument("--kinds", action="store_true")
    q.set_defaults(fn=table)
    q = sub.add_parser("run")
    q.add_argument("--half", choices=("tune", "hold"), required=True)
    q.add_argument("--model", action="append")
    q.add_argument("--only", action="append")
    q.add_argument("--rep", type=int, default=1)
    q.add_argument("--workers", type=int, default=4)
    q.set_defaults(fn=run)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
