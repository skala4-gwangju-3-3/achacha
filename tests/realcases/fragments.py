"""피드백과 워드 메모의 좌표계를 분리해 원래 의견으로 묶는다."""
from collections import defaultdict

from .oracle import NOTE


def split_evidence(case, opinions, results):
    expected = case.gold["opinions"]
    if opinions is None:
        return {"expected": len(expected), "actual": None, "fragments": None}, {}

    # 제품은 붙여 넣은 글과 각 메모를 따로 나눈다. 메모마다 좌표는 0부터 시작한다.
    ranges, heads = [], []
    quotes = {o["quote"]: o["id"] for o in expected if not o["comment"]}
    at = 0
    for row in case.feedback.splitlines(keepends=True):
        quote = row.rstrip("\r\n")
        end = at + len(quote)
        if quote in quotes:
            ranges.append((quotes[quote], None, at, end, case.feedback))
        elif quote.startswith("심사위원 "):
            heads.append((at, end))
        at += len(row)
    ranges += [(o["id"], o["comment"]["block"], 0, len(o["quote"]), o["quote"])
               for o in expected if o["comment"]]

    found, grouped, rows = {}, defaultdict(list), []
    by_id = {o["id"]: o for o in expected}
    for a in opinions:
        def inside(start, end):
            return bool(a.spans) and all(start <= s < z <= end for s, z in a.spans)

        candidates = []
        for code, block, start, end, text in ranges:
            if a.block_id != block or not inside(start, end):
                continue
            # 같은 앵커에 메모가 여럿이면 좌표만으로는 출처가 유일하지 않을 수 있다.
            if block and a.text not in " ".join(text[s:z] for s, z in a.spans):
                continue
            candidates.append(code)
        code = candidates[0] if len(candidates) == 1 else None
        heading = not a.block_id and any(inside(s, z) for s, z in heads)
        want = NOTE not in by_id[code]["accept"] if code else False if heading else None
        r = results.get(a.id)
        row = {"id": a.id, "opinion": code, "text": a.text, "heading": heading, "spans": a.spans,
               "request": a.is_request, "expected_request": want, "label": a.label, "block": a.block_id,
               "decision": r.status if r else None if a.is_request else NOTE}
        rows.append(row)
        if code:
            found[a.id] = code
            grouped[code].append(row)

    # 공백을 빼고 번호부터 끝까지 원문이 한 번씩 덮여야 정상 분리다.
    incomplete = []
    for code, _, start, end, source in ranges:
        covering = defaultdict(int)
        for row in grouped[code]:
            for a, z in row["spans"]:
                for pos in range(a, z):
                    covering[pos] += 1
        if any(covering[pos] != 1 for pos in range(start, end) if not source[pos].isspace()):
            incomplete.append(code)
    split = {"expected": len(expected), "actual": len(opinions), "matched": len(grouped),
             "split_opinions": {k: [r["id"] for r in v] for k, v in grouped.items() if len(v) > 1},
             "heading_count": sum(r["heading"] for r in rows),
             "unmatched": [r["id"] for r in rows if not r["opinion"] and not r["heading"]],
             "incomplete": incomplete,
             "false_request": sum(r["request"] and r["expected_request"] is False for r in rows),
             "missed_request": sum(not r["request"] and r["expected_request"] is True for r in rows),
             "wrong_labels": [r["id"] for r in rows if (k := r["opinion"]) and r["label"] != by_id[k]["label"]],
             "fragments": rows}
    return split, found
