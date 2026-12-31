"""우회 시험용 서버. 가짜 모델이 까닭·메모·수정안·질문·할 일에 스크립트처럼 보이는 글을 넣어 낸다."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from doejipi import server
from doejipi.models import Reply


def payload(name):
    """실행되면 window.__뚫림_<이름>이 생긴다. 숫자가 없어 출처 검사에 걸리지 않는다."""
    return f'<img src=x onerror="window.__뚫림_{name}=true"><script>window.__뚫림_{name}=true</script> javascript:window.__뚫림_{name}=true'


class Hostile:
    name = "fake"

    def complete(self, system, messages):
        first = messages[0]["content"]
        if "나누어" in first:
            lines = first.split("<피드백>\n")[1].split("\n</피드백>")[0].split("\n")
            return self._reply({"opinions": [{"quote": q, "request": True} for q in lines if q]})
        if system.startswith("너는 검토자다"):
            return self._review(messages)
        opinion = first.split("</의견>")[0]
        note = payload("memo")
        if "용어" in opinion:
            return self._submit(
                note, decision="fix", ways=[payload("way")], reason=payload("reason"),
                changes=[{"what": "덧붙인 말", "old": "", "new": payload("edit")}],
                edits=[{"block_id": self._block(first), "old": "바꿀말", "new": "바꿀말 " + payload("edit")}],
            )
        if "여쭤" in opinion and "<답 " not in first:
            return self._submit(note, decision="ask", ways=[payload("choiceA"), payload("choiceB")], reason=payload("askreason"), question=payload("question"))
        return self._submit(note, decision="student", reason=payload("student"), reanalysis=False, todos=[{"text": payload("todo")}])

    def _block(self, first):
        # 메모가 아닌 피드백 의견에는 자리가 없으므로 시험이 원고 끝에 붙인 문단의 번호를 의견에 적어 보낸다
        return first.split("자리=")[1].split()[0]

    def _review(self, messages):
        answered = any("<검토할 답>" in m["content"] for m in messages)
        if len(messages) == 1 or "<검토할 답>" in messages[-1]["content"]:
            return self._reply({"note": "", "calls": [{"tool": "outline", "args": {}}]})
        return self._reply({"note": "", "objections": []} if answered else {"note": "", "ways": ["의견대로 고칩니다."], "basis": None})

    def _submit(self, note, **args):
        return self._reply({"note": note, "calls": [{"tool": "submit", "args": args}]})

    def _reply(self, data):
        return Reply(json.dumps(data, ensure_ascii=False))


def block_egress(event, args):
    if event == "socket.connect" and args[1][0] != "127.0.0.1":
        raise AssertionError("E2E 서버의 외부 연결은 금지됩니다")


if __name__ == "__main__":
    sys.addaudithook(block_egress)
    server.connect = lambda name, budget: Hostile()
    server._needs_key = lambda name: False
    server.main()
