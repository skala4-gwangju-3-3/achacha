"""실행과 오프라인 재채점이 공유하는 채점표."""

MISSING = "기록 없음"


def shown(value):
    return MISSING if value is None else str(value)


def ratio(row, numerator, denominator):
    hit = row[numerator]
    return MISSING if hit is None else f"{hit}/{row[denominator]}"


def cells(*values):
    return "| " + " | ".join(shown(x).replace("|", r"\|").replace("\n", "<br>") for x in values) + " |"


def opinion_cells(s, f, unsolved):
    word = [f[k] for k in ("made", "approved_only", "reject_original")]
    checks = "실패" if False in word else MISSING if None in word else "통과"
    invented = MISSING if s["invented_numbers"] is None else f"{s['invented_numbers']}/{s['invented_citations']}"
    return [ratio(s, "decision_ok", "decision_total"), ratio(s, "required_hit", "required_total"),
            ratio(s, "variant_hit", "variant_total"), s["traps"], s["extraneous"], invented,
            ratio(s, "calc_ok", "calc_total"), ratio(s, "manual_ok", "manual_total"),
            ratio(s, "linked_ok", "linked_total"), len(unsolved) if unsolved is not None else None, checks]


def detail(row):
    split, doc = row["split"], row["document"]
    lines = ["#### 문서 기준 — 전체 수락본", ""]
    if doc is None:
        lines.append(MISSING)
    else:
        lines += [cells("고칠 곳", "변형 표기 자리", "다른 허용 표기", "함정", "요구 밖", "계산", "근거 없는 새 숫자"),
                  cells(*["---"] * 7),
                  cells(ratio(doc, "required_hit", "required_total"), ratio(doc, "variant_hit", "variant_total"),
                        len(doc["alternate_spellings"]), len(doc["traps"]), len(doc["extraneous"]),
                        ratio(doc, "calc_ok", "calc_total"), len(doc["invented_numbers"]))]
        for r in doc["loci"]:
            if not r["correct"]:
                lines.append(f"- {r['opinion']} [{r['block']}] 기대 {r['expected']!r} · 실제 {r['actual']!r}")
        for r in doc["alternate_spellings"]:
            lines.append(f"- 다른 허용 표기 [{r['block']}]: {r['expected'][0]!r} 대신 {r['actual']!r}")
        for r in doc["traps"]:
            lines.append(f"- 함정 [{r['block']}]: {r['old']!r} → {r['actual']!r} ({r['why']})")
        for r in doc["extraneous"]:
            lines.append(f"- 요구 밖 [{r['block']}:{r['a']}-{r['z']}]: {r['old']!r} → {r['new']!r}")
        for r in doc["invented_numbers"]:
            lines.append(f"- 근거 없는 새 숫자 [{r['block']}]: {r['value']}")
    lines += ["", "#### 나누기", ""]
    if split["fragments"] is None:
        lines.append(MISSING)
    else:
        lines += [cells("정답 의견", "조각", "분할 의견", "머리 줄", "요구 아님→요구", "요구→요구 아님"),
                  cells(*["---"] * 6),
                  cells(split["expected"], split["actual"], len(split["split_opinions"]), split["heading_count"],
                        split["false_request"], split["missed_request"]), "",
                  "분할: " + (", ".join(f"{k} ({', '.join(v)})" for k, v in split["split_opinions"].items()) or "없음"),
                  "미귀속/누락·겹침/원래 번호 불일치: " + " / ".join(
                      ", ".join(split[k]) or "없음" for k in ("unmatched", "incomplete", "wrong_labels")), "",
                  cells("조각", "정답 의견", "요구로 분류", "판단", "조각 글"), cells(*["---"] * 5)]
        for r in split["fragments"]:
            lines.append(cells(r["id"], r["opinion"] or ("머리 줄" if r["heading"] else "미귀속"),
                               "예" if r["request"] else "아니오", r["decision"], r["text"]))
    if row["missing"]:
        lines += ["", *(f"- {k}: {v}" for k, v in row["missing"].items())]
    lines += ["", "#### 의견 기준 문제", ""]
    for p in row["problems"]:
        stage = f" · {', '.join(p['stage'])}" if p.get("stage") else ""
        where = f" · {p['place']} [{p['block']}]" if p.get("block") else ""
        lines += [f"- {p['opinion']} · {p['kind']}{where}{stage}: 기대 {p['expected']!r}, 실제 {p['actual']!r}.",
                  f"  대화: `{p['chat']}` · 코드 진행: `{p['progress']}`"]
    if not row["problems"]:
        lines.append("확인된 문제 없음" if row["missing"] else "없음")
    return lines
