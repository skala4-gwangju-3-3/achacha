"""별도 서버 프로세스에서 기존 정답 모델(Both)을 예시 원고에 맞춰 꽂는다."""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from doejipi import server
from doejipi.docx_read import read_docx
from doejipi.models import BudgetExceeded
from test_server import Both

CARD_PART = "표 제목을 다듬고,"
CARD_TAIL = "독자를 위해 표의 근거를 보여 줍니다."
HELP_TURN = "검토할 표의 범위를 정해 주세요"

class ExampleBoth(Both):
    def __init__(self, doc, mode):
        super().__init__(doc, wrong=mode == "broken")
        self.mode = mode

    def complete(self, system, messages):
        # 테스트는 잠들지 않는다. 서버 쪽 가짜 응답에만 지연을 넣어 진행 상태가 화면에 그려진다.
        time.sleep(0.35)
        first = messages[0]["content"].split("</의견>")[0]
        if "나누어" in first:
            text = first.split("<피드백>\n", 1)[1].rsplit("\n</피드백>", 1)[0]
            if HELP_TURN in text:
                return self._reply({"opinions": [{"quote": line, "request": True} for line in text.splitlines()]})
            if text in {"ㅁㅁ ㅎㅎ", "오늘 날씨가 좋네요. 점심 맛있게 드세요."}:
                return self._reply({"opinions": [{"quote": text, "request": False}]})
            if text == f"{CARD_PART} {CARD_TAIL}":
                return self._reply({"opinions": [{"quote": CARD_PART, "request": True}, {"quote": CARD_TAIL, "request": False}]})
        if "나누어" in first or system.startswith("너는 검토자다"):
            return super().complete(system, messages)
        if self.mode == "arithmetic":
            if "셋째 회차" in first:
                return self._submit(decision="fix", reason="회차 값을 정정합니다.", ways=["교수님이 정정한 값으로 맞춥니다."],
                                    changes=[{"what": "셋째 회차", "old": "18", "new": "21"}],
                                    edits=[{"block_id": "t1r4c2p0", "old": "18", "new": "21"}])
            return self._submit(decision="student", reason="확인할 기록이 남아 있습니다.", reanalysis=False,
                                todos=[{"text": "원자료의 기록을 확인해 주세요."}])
        if HELP_TURN in first:
            return self._submit(decision="ask", reason="어느 표인지 나와 있지 않습니다.", question="어느 표를 검토할까요?")
        if CARD_PART in first:
            return self._submit(decision="ask", reason="어느 표인지 나와 있지 않습니다.", question="어느 표의 제목을 고칠까요?")
        if "표에 맞추세요" in first:
            source = [{"kind": "block", "ref": "t1r6c3p0", "value": "118"}]
            survey = self.doc.get("p10").text
            kept = [(survey.index(part), why) for part, why in [("120분", "설문 시간"), ("120부", "회수한 부수")]]
            return self._submit(
                decision="fix", ways=["의견대로 고칩니다."], reason="표에는 118명입니다.",
                changes=[{"what": "분석 인원", "old": "120명", "new": "118명", "is_count": True}],
                edits=[
                    {"block_id": "p2", "old": "120", "new": "118", "sources": source},
                    {"block_id": "p26", "old": "백이십", "new": "백십팔", "sources": source},
                ],
                spots=[{"spot_id": f"p10:{start}-{start + 3}", "answer": "keep", "reason": why}
                       for start, why in kept],
            )
        if "웨이팅 시간" in first and not self.wrong:
            if self.mode == "budget":
                raise BudgetExceeded("승인한 금액 0.30달러를 넘을 수 있어 멈췄습니다. 지금까지 0.0250달러를 썼습니다.")
            if len(messages) == 1:
                return self._reply({"note": "", "calls": [{"tool": "read", "args": {"from": "p0"}}]})
            return self._submit(
                decision="fix", ways=["의견대로 고칩니다."], reason="용어를 통일합니다.",
                changes=[{"what": "용어", "old": "웨이팅 시간", "new": "대기 시간"}],
                edits=[{"block_id": "p8", "old": "웨이팅 시간", "new": "대기 시간"}],
            )
        if "어느 기준으로" in first:
            return self._submit(decision="ask", reason="원고의 만족도 기준이 서로 다릅니다.",
                                question="어느 쪽의 만족도 기준을 따를까요?")
        # 실패 모드에서는 기존 Scripted(wrong=True)의 ModelError가 두 번째 의견에서 난다.
        return super().complete(system, messages)


def block_egress(event, args):
    if event == "socket.connect" and args[1][0] != "127.0.0.1":
        raise AssertionError("E2E 서버의 외부 연결은 금지됩니다")


if __name__ == "__main__":
    sys.addaudithook(block_egress)
    mode = sys.argv.pop(1)
    assert mode in {"fake", "broken", "budget", "slow-result", "arithmetic"}
    if mode == "slow-result":
        view = server.result_view

        def slow_view(doc, result, item):
            if result.opinion_id == "o1":
                time.sleep(0.40)  # 상태와 결과 사이에 화면의 다음 조회가 들어오는 경우
            return view(doc, result, item)

        server.result_view = slow_view
    manuscript = read_docx(ROOT / "example/캡스톤_보고서.docx")
    server.connect = lambda name, budget: ExampleBoth(manuscript, mode)
    server._needs_key = lambda name: False
    server.main()
