"""가짜 모델만 교체한다. 나누기·검사·검토·잇기·저장은 제품 경로를 그대로 쓴다."""
from __future__ import annotations

import json
import re

from doejipi.agent import SPLIT_SYSTEM
from doejipi.find import numbers
from doejipi.models import Reply
from doejipi.review import SYSTEM as REVIEW_SYSTEM

from .oracle import NOTE, compute, values

_SOLVING = re.compile(r'<의견 번호="([^"]+)번">\n(.*?)\n</의견>', re.S)
_MISSING = re.compile(r"^- (\S+:\d+-\d+) 「", re.M)


def reply(**data):
    return Reply(json.dumps(data, ensure_ascii=False))


def tool(name, **args):
    return {"tool": name, "args": args}


def source(kind, ref, value):
    return {"kind": kind, "ref": ref, "value": value}


def calc_tool(o, actual_id):
    c = o["calculation"]
    old = [x["use"] or x.get("value", x["old"]) for x in c["inputs"]]
    if c["op"] == "mean":
        expression = f"({'+'.join(old)})/{len(old)}"
        # calc은 분모도 근거가 필요하다. 세 측정 칸을 count로 먼저 센다.
        count = tool("count", of="보강 최대 가속도 측정 회차",
                     ids=[x["block"] for x in c["inputs"]])
        args = [count]
        divisor = [source("calc", "count1", str(len(old)))]
    else:
        a, b = old
        expression = {"growth": f"({b}-{a})/{a}*100", "percent": f"{a}/{b}*100", "difference": f"{a}-{b}"}[c["op"]]
        args, divisor = [], []
    inputs = [source("feedback", actual_id, x["use"]) if x["use"] else source("block", x["block"], x["old"]) for x in c["inputs"]]
    return args, tool("calc", expression=expression, inputs=[*inputs, *divisor])


class Fake:
    name = "가짜 모델"

    def __init__(self, case, bad=False, split=False):
        self.case, self.bad = case, bad
        self.by_text = {o["text"]: o for o in case.gold["opinions"]}
        self.parts = {}
        if split and case.gold["case"] == 5:
            for o in self.by_text.values():
                if o["id"] in {"o1", "o15", "o18"}:
                    head, tail = o["text"].split(". ", 1)
                    self.parts[o["id"]] = head + ".", tail
        self.solve = dict(self.by_text)
        for o in self.by_text.values():
            if o["id"] == "o18" and o["id"] in self.parts:
                # 두 문장은 모두 같은 범위 유지 요구다. o1·o15의 예외는 제품이 다시 붙인다.
                self.solve.update(dict.fromkeys(self.parts[o["id"]], o))

    def complete(self, system, messages):
        first, last = messages[0]["content"], messages[-1]["content"]
        assistant = [m["content"] for m in messages if m["role"] == "assistant"]
        if system == SPLIT_SYSTEM:
            text = first.split("<피드백>\n", 1)[1].rsplit("\n</피드백>", 1)[0]
            rows = []
            for o in self.by_text.values():
                if o["quote"] not in text:
                    continue
                quotes = [o["quote"]]
                if o["id"] in self.parts:
                    head, tail = self.parts[o["id"]]
                    quotes = [o["quote"][:o["quote"].index(head)] + head, tail]
                rows += [{"quote": q, "request": NOTE not in o["accept"]} for q in quotes]
            return reply(opinions=rows)
        if system == REVIEW_SYSTEM:
            if not assistant:
                return reply(calls=[tool("outline")])
            if "답은 아직 나오지 않았다" in first and "objections" not in last:
                o = next((o for o in self.by_text.values() if o["quote"] in first or o["text"] in first), None)
                return reply(ways=["한 방식으로 반영합니다.", "다른 기준을 먼저 확인합니다."] if o and o["accept"] == ["ask"] else ["의견에 적힌 범위를 확인합니다."])
            return reply(objections=[])
        m = _SOLVING.search(first)
        if not m or m[2] not in self.solve:
            raise AssertionError("가짜 해결 모델이 알 수 없는 의견")
        ident, o = "o" + m[1], self.solve[m[2]]
        ids = [b.id for b in self.case.doc.blocks]
        batches = [ids[k:k+28] for k in range(0, len(ids), 28)]
        todo = [tool("read", ids=b) for b in batches]
        if o["calculation"]:
            count, calc = calc_tool(o, ident)
            todo += [*count, calc]
        if len(assistant) < len(todo):
            return reply(calls=[todo[len(assistant)]])
        return reply(calls=[tool("submit", **self.submission(o, ident, first, messages, assistant[len(todo):]))])

    def submission(self, o, ident, first, messages, last_submits):
        d = o["accept"][0]
        if d == "already":
            q = o["proof"]
            return {"decision": d, "reason": "원고에 요구하신 내용이 이미 있습니다.", "quotes": [{"block_id": q["block"], "text": q["anchor"]}]}
        if d == "ask":
            return {"decision": d, "reason": "어느 기준을 적용할지 정해져 있지 않습니다.",
                    "question": o["question"], "ways": ["한쪽 기준을 적용합니다.", "다른 쪽 기준을 적용합니다."]}
        if d == "student":
            return {"decision": d, "reason": "원고만으로 확인하기 어려워 직접 해 주셔야 합니다.", "reanalysis": o["reanalysis"],
                    "todos": [{"text": o["todo"], "block_ids": [o["comment"]["block"]] if o["comment"] else []}]}
        edits = [self.edit(x, o, ident, first) for x in o["edits"]]
        if self.bad and self.case.gold["case"] == 2 and ident == "o1":
            edits.pop(1)  # 초록의 한글 비율 누락
            x = o["traps"][0]
            edits.append(self.edit(x | {"new": ["25%"]}, o, ident, first))  # 할인율을 잘못 수정
            edits.append({"block_id": o["edits"][2]["block"], "old": "주문 기록", "new": "주문 내역", "sources": []})
        if self.bad and self.case.gold["case"] == 3 and ident == "o1" and not last_submits:
            # 제품은 이 제안을 막는다. 채점기도 파일뿐 아니라 검증 전 제안을 읽어 찾아야 한다.
            edits[0]["new"] += "(427491건, 허구결, 2047)"
        if self.bad and self.case.gold["case"] == 4 and ident == "o1":
            x = o["traps"][0]
            edits.append(self.edit(x | {"new": ["120 minute"]}, o, ident, first))
        anchor = o["edits"][0]
        asked = {s for msg in messages if msg["role"] == "user" for s in _MISSING.findall(msg["content"])}
        return {"decision": d, "reason": "의견에 따른 자리와 근거를 확인했습니다.",
                "ways": ["같은 대상을 말하는 자리만 고칩니다."],
                "changes": [{"what": "요구한 문구나 값", "old": anchor["old"], "new": edits[0]["new"]}],
                "edits": edits, "spots": [{"spot_id": s, "answer": "keep", "reason": "뜻이 다르거나 이번 의견에서 맡지 않은 자리입니다."}
                                            for s in sorted(asked)],
                "todos": [{"text": f"각주의 값을 {x['new'][0]}로 직접 수정해 주세요.", "block_ids": [x["block"]]} for x in o["manual"]]}

    def edit(self, x, o, ident, first):
        old, new = x["old"], x["new"][0]
        depends = o["depends"]
        is_moved = "이 의견이 근거로 쓰는 값을 다른 의견이 이렇게 고쳤다:" in first
        if depends and not is_moved:
            before = str(next(iter(values(depends["source"]["old"]))))
            new = re.sub(r"\d+", before, new, count=1)
        srcs = []
        for n in numbers(new):
            if n.value in values(old):
                continue
            if depends:
                x_source = depends["new"] if is_moved else depends["source"]["old"]
                use = next(a.text for a in numbers(x_source) if a.value == n.value)
                src = source("block", depends["source"]["block"], use)
            elif o["calculation"] and n.value == compute(o["calculation"]):
                src = source("calc", "calc1", format(n.value, "f"))
            elif n.role == "ref":
                src = None  # 표 번호 참조는 참조 검사에서 확인한다
            elif n.value in values(o["text"]):
                save = next(a.text for a in numbers(o["text"]) if a.value == n.value)
                src = source("feedback", ident, save)
            else:
                candidates = [(b, a) for b in self.case.doc.blocks for a in numbers(b.text) if a.value == n.value]
                b, a = next(((b, a) for b, a in candidates if a.role == n.role and a.unit == n.unit), candidates[0])
                src = source("block", b.id, a.text)
            if src:
                srcs.append(src)
        return {"block_id": x["block"], "old": old, "new": new, "sources": srcs}
