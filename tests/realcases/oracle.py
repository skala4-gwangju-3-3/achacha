"""정답 자료 검증과 모델과 독립적인 수치 계산."""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unicodedata import normalize

from doejipi.docx_read import read_docx
from doejipi.find import numbers
from doejipi.schema import DECISIONS, Document

NOTE = "not_request"


@dataclass
class Case:
    src: Path
    doc: Document
    feedback: str
    gold: dict


def values(text):
    # 제품의 숫자 표기 해석만 재사용한다. 정답 판정 및 산술/출처는 별도다.
    text = normalize("NFKC", text).replace("\u200b", "")
    return {n.value for n in numbers(text)}


def compute(calc):
    vals = [Decimal(x["use"] or x.get("value", x["old"])) for x in calc["inputs"]]
    if calc["op"] == "mean":
        return sum(vals) / len(vals)
    if calc["op"] == "growth":
        base, current = vals
        return (current - base) * 100 / base
    if calc["op"] == "percent":
        part, total = vals
        return part * 100 / total
    if calc["op"] == "difference":
        left, right = vals
        return left - right
    raise ValueError(f"모르는 계산: {calc['op']}")


def span(locus):
    a = locus["anchor"].index(locus["old"])
    return a, a + len(locus["old"])


def load(folder):
    src = folder / "원고.docx"
    case = Case(src, read_docx(src), (folder / "피드백.txt").read_text(encoding="utf-8"),
                json.loads((folder / "정답.json").read_text(encoding="utf-8")))
    validate(case)
    return case


def validate(case):
    doc, gold = case.doc, case.gold

    def require(ok, message):
        if not ok:
            raise ValueError(f"{case.src.parent}: {message}")

    def check(locus):
        b = doc.get(locus["block"])
        require(b and b.text == locus["anchor"], f"자리 원문 불일치: {locus}")
        require(locus["old"] and locus["count"] == 1 and b.text.count(locus["old"]) == locus["count"],
                f"자리 안 옛 문구의 횟수 불일치: {locus}")
        return b

    counts = {"paragraphs": sum(b.kind in {"heading", "caption", "para"} for b in doc.blocks),
              "tables": len({b.table for b in doc.blocks if b.table}),
              "footnotes": sum(b.kind == "footnote" for b in doc.blocks), "comments": len(doc.comments)}
    require(gold["counts"] == counts, f"문서 구성 불일치: {counts}")
    require(counts["tables"] and counts["footnotes"] and not doc.unread, "표·각주 누락 또는 읽지 못한 개체")
    require(counts["comments"] == (2 if gold["case"] == 5 else 0), "메모 수 불일치")
    all_o = gold["opinions"]
    by = {o["id"]: o for o in all_o}
    require(len(by) == len(all_o) and len({o['text'] for o in all_o}) == len(all_o), "의견 ID 또는 글 중복")
    require(len(all_o) in ({20} if gold["case"] == 5 else {5, 6}), "의견 수 불일치")
    expected_feedback, expected_comments, occupied = [], [], {}
    for o in all_o:
        code = o["id"]
        require(o["accept"] and set(o["accept"]) <= {*DECISIONS, NOTE}, f"{code}: 판단 이름 오류")
        require(("fix" in o["accept"]) == bool(o["edits"]), f"{code}: 자동 수정 유무가 판단과 다름")
        require((o["accept"] == [NOTE]) == code.startswith("n"), f"{code}: 요구 아님 ID 불일치")
        require(set(o["forbid"]) == {"unsupported_number", "unsupported_citation"}, f"{code}: 금지 항목 불일치")
        if o["comment"]:
            b = check(o["comment"])
            expected_comments.append((b.id, o["text"]))
            require(not o["label"] and o["quote"] == o["text"], f"{code}: 메모에 본문 번호 사용")
        else:
            expected_feedback.append(o["quote"])
            mark, _, body = o["quote"].partition(" ")
            label = str(ord(mark) - ord("①") + 1) if len(mark) == 1 and "①" <= mark <= "⑳" else mark.strip("().")
            require(label.isdecimal() and o["label"] == label and body == o["text"], f"{code}: 번호/원문 불일치")
            require(NOTE in o["accept"] or code == f"o{label}", f"{code}: 제품 의견 번호 불일치")
        for x in o["edits"] + o["manual"]:
            b = check(x)
            require(b.editable == (x in o["edits"]), f"{code}: 수정 가능 여부 불일치: {x}")
            require(x["new"] and all(n and n != x["old"] for n in x["new"]), f"{code}: 새 문구 없음: {x}")
            a, z = span(x)
            require(all(z <= i or j <= a for i, j in occupied.get(b.id, [])), f"{code}: 정답 수정 겹침: {x}")
            occupied.setdefault(b.id, []).append((a, z))
        for x in o["traps"]:
            check(x)
            a, z = span(x)
            require(not any(e["block"] == x["block"] and a < span(e)[1] and span(e)[0] < z for e in o["edits"]),
                    f"{code}: 고칠 곳과 함정이 겹침: {x}")
        if o["proof"]:
            check(o["proof"])
        if c := o["calculation"]:
            for x in c["inputs"]:
                check(x)
                if x["use"]:
                    require(Decimal(x["use"]) in values(o["text"]) and any(
                        x["block"] == e["block"] and x["old"] == e["old"] and x["use"] in e["new"] for e in o["edits"]),
                        f"{code}: 계산에 사용하는 정정값이 의견과 정답에 없거나 다름")
            result = compute(c)
            require(result == Decimal(c["expected"]), f"{code}: 계산 정답 {c['expected']} ≠ {result}")
            target = [x for x in o["edits"] + o["manual"] if all(result in values(s) for s in x["new"])]
            require(bool(target), f"{code}: 계산값이 쓰이는 자리가 없음")
        if d := o["depends"]:
            x = d["source"]
            check(x)
            require(d["before"] != code and any(e["block"] == x["block"] and e["old"] == x["old"] and d["new"] in e["new"]
                        for e in by[d["before"]]["edits"]), f"{code}: 선행 의견이 출처를 바꾸지 않음")
            require(all(values(d["new"]) & values(y) for e in o["edits"] for y in e["new"]), f"{code}: 의존 결과값 불일치")
    require(expected_feedback == [line for line in case.feedback.splitlines() if line and not line.startswith("심사위원 ")], "피드백 원문/순서 불일치")
    require(expected_comments == [(c.block_id, c.text) for c in doc.comments if not c.done], "워드 메모 원문/앵커 불일치")
    require(counts["comments"] == len(expected_comments), "채점하지 않는 메모가 있음")
    require(sum(bool(o["depends"]) for o in all_o) >= (2 if gold["case"] == 5 else 0), "연결 의견 부족")
