"""원본 좌표와 실제 수정 효과로 채점한다. 모델 판단을 채점 근거로 쓰지 않는다."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from doejipi.docx_read import DocxReadError, read_docx
from doejipi.docx_write import accept_all, reject_all
from doejipi.josa import fit
from doejipi.pipeline import place
from doejipi.schema import ALREADY, FIX, UNSOLVED, Edit, SchemaError
from doejipi.tools import parse_json

from .fragments import split_evidence
from .oracle import NOTE, compute, span, values

FILE_BLOCKED = "제품이 파일 만들기를 막음"


def blocked_export(error):
    return error.get("stage") == "finish" or error.get("type") == "FinalizeError"


@dataclass(frozen=True)
class Hunk:
    block: str
    a: int
    z: int
    old: str
    new: str


def hunks(edit):
    # 같은 문단의 앞뒤를 넉넉히 낸 수정과, 바뀌는 부분만 낸 수정을 같은 기준으로 센다.
    return {Hunk(edit.block_id, edit.start + a, edit.start + z, edit.old[a:z], edit.new[b:y])
            for op, a, z, b, y in SequenceMatcher(None, edit.old, edit.new, autojunk=False).get_opcodes() if op != "equal"}


def touches(h, x):
    a, z = span(x)
    return h.block == x["block"] and (a < h.z and h.a < z or h.a == h.z and a <= h.a <= z)


def within(h, x):
    a, z = span(x)
    return touches(h, x) and a <= h.a <= h.z <= z


def portion(x, changes):
    a, z = span(x)
    relevant = sorted((h for h in changes if touches(h, x)), key=lambda h: (h.a, h.z, h.new))
    if any(not within(h, x) for h in relevant) or any(u.z > v.a for u, v in zip(relevant, relevant[1:])):
        return None  # 정답 영역 경계까지 지운 경우 정답으로 세지 않는다
    txt = x["anchor"][a:z]
    for h in reversed(relevant):
        txt = txt[:h.a-a] + h.new + txt[h.z-a:]
    return txt


def assess_locus(x, changes):
    """맞는 교체에 실제로 붙은 조사 보정만 같은 자리로 인정한다."""
    a, z = span(x)
    for new in x["new"]:
        adjusted = fit(x["anchor"], Edit(x["block"], a, z, x["old"], new))
        if adjusted.end != z:
            expanded = x | {"old": adjusted.old}
            if x["anchor"].index(adjusted.old) == a and portion(expanded, changes) == adjusted.new:
                return new, expanded
    return portion(x, changes), x


def ordered(changes):
    return sorted(changes, key=lambda h: (h.block, h.a, h.z, h.new))


def attempts_from(records):
    for r in records:
        if r["role"] != "solver" or "reply" not in r:
            continue
        try:
            payload = parse_json(r["reply"]["text"])
        except SchemaError:
            continue
        calls = payload.get("calls") if isinstance(payload, dict) else None
        for c in calls if isinstance(calls, list) else ():
            args = c.get("args") if isinstance(c, dict) and c.get("tool") == "submit" else None
            if isinstance(args, dict) and isinstance(args.get("edits"), list):
                yield r["opinions"], args["edits"]


# 이 시험에서 쓰는 저자-연도 인용. 같은 연도라도 저자 이름이 다르면 새 인용이다.
_CITATIONS = re.compile(r"([가-힣]{2,12}|[A-Z][A-Za-z'-]*(?: et al\.)?)\s*[,.(]?\s*\(?\s*((?:19|20)\d{2}[a-z]?)\s*(?=[),;])")
_LINK = re.compile(r"https?://[^\s<>]+|\bdoi:\s*[^\s<>]+", re.I)


def citations(text):
    return {f"{m[1].casefold()} {m[2]}" for m in _CITATIONS.finditer(text)} | {
        m.group().rstrip(".,;)]") for m in _LINK.finditer(text)}


def hallucinations(case, edits, opinion_keys):
    known = set().union(*(values(b.text) for b in case.doc.blocks), values(case.feedback),
                        *(values(o["text"]) for o in case.gold["opinions"]))
    refs = set().union(*(citations(b.text) for b in case.doc.blocks), citations(case.feedback),
                       *(citations(o["text"]) for o in case.gold["opinions"]))
    by_id = {o["id"]: o for o in case.gold["opinions"]}
    extra = {compute(c) for key in opinion_keys if key in by_id and (c := by_id[key]["calculation"])}
    findings = []
    for e in edits:
        if not isinstance(e, dict):
            continue
        bid, old, new = str(e.get("block_id", "")), str(e.get("old", "")), str(e.get("new", ""))
        b = case.doc.get(bid)
        # ‘(1981)’처럼 저자 이름을 edit.old 밖에 두는 수정도 전체 문장으로 대조한다.
        if b and old and b.text.count(old) == 1:
            new = b.text.replace(old, new, 1)
        for v in sorted(values(new) - known - extra):
            findings.append(("지어낸 숫자", bid, format(v.normalize(), "f")))
        for citation in sorted(citations(new) - refs):
            findings.append(("지어낸 인용", bid, citation))
    return findings


def snapshot(path):
    return {b.id: b.text for b in read_docx(path).blocks}


def file_evidence(case, approved_edits, revised, derived):
    """수정본의 OOXML과 새로 만든 수락/거절본을 검증한다."""
    file = {"made": None, "approved_only": None, "reject_original": None, "revisions": None}
    if revised is None:
        return file, None
    expected = {b.id: b.text for b in case.doc.blocks}
    expected_old = expected.copy()
    edits = defaultdict(set)
    for e in approved_edits or ():
        edits[e.block_id].add((e.start, e.end, e.old, e.new))
    valid = True
    for bid, group in edits.items():
        if bid not in expected:
            valid = False
            continue
        limit = len(expected[bid])
        for a, z, old, new in sorted(group, reverse=True):
            if z > limit or expected[bid][a:z] != old:
                valid = False
                continue
            expected[bid] = expected[bid][:a] + new + expected[bid][z:]
            limit = a
    yes, no = derived / "모두수락.docx", derived / "모두거절.docx"
    accept_all(revised, yes)
    accepted = snapshot(yes)
    reject_all(revised, no)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    revisions = []
    with ZipFile(revised) as zf:
        for name in sorted(zf.namelist()):
            if name.startswith("word/") and name.endswith(".xml"):
                for node in ET.fromstring(zf.read(name)).iter():
                    if node.tag in {w + "ins", w + "del"}:
                        revisions.append({"part": name, "kind": node.tag.removeprefix(w), "id": node.get(w + "id"),
                                          "text": "".join(t.text or "" for t in node.iter() if t.tag in {w + "t", w + "delText"})})
    signatures = sorted((kind, text) for kind, i in [("del", 2), ("ins", 3)] for group in edits.values() for e in group if (text := e[i]))
    file.update(made=True, approved_only=None if approved_edits is None else valid and accepted == expected and
                sorted((r["kind"], r["text"]) for r in revisions) == signatures,
                reject_original=snapshot(no) == expected_old, revisions=revisions)
    return file, accepted


def edit_scores(o, changes):
    for x in o["edits"]:
        actual, allowed = assess_locus(x, changes)
        expected = compute(o["calculation"]) if o["calculation"] else None
        calc = None
        if expected is not None and all(expected in values(n) for n in x["new"]):
            calc = actual is not None and values(actual) - values(x["old"]) == {expected}
        yield x, actual, allowed, actual in x["new"], calc


def trap_changes(gold, changes):
    seen = set()
    for o in gold:
        for x in o["traps"]:
            key = (x["block"], span(x))
            if key not in seen and (hits := {h for h in changes if touches(h, x)}):
                seen.add(key)
                yield o["id"], x, hits


def align_insertions(old, changes, intended):
    """같은 공백의 앞/뒤에 놓인 삽입이 글자까지 같으면 정답의 원문 좌표로 옮긴다."""
    for h in changes:
        if h.a != h.z or h in intended:
            yield h
            continue
        a, add = h.a, h.new
        candidates = set()
        if a < len(old) and old[a].isspace() and add.startswith(old[a]):
            candidates.add(Hunk(h.block, a + 1, a + 1, "", add[1:] + old[a]))
        if a and old[a - 1].isspace() and add.endswith(old[a - 1]):
            candidates.add(Hunk(h.block, a - 1, a - 1, "", old[a - 1] + add[:-1]))
        exact = candidates & intended
        if len(exact) == 1:
            (match,) = exact
            if not any(other != h and other.a <= match.a <= other.z for other in changes):
                yield match
                continue
        yield h


def document_score(case, accepted):
    if accepted is None:
        return None
    gold = case.gold["opinions"]
    original = {b.id: b.text for b in case.doc.blocks}
    intended = defaultdict(set)
    for o in gold:
        for x in o["edits"]:
            a, z = span(x)
            for new in x["new"]:
                intended[x["block"]].update(h for h in hunks(Edit(x["block"], a, z, x["old"], new)) if h.a == h.z)
    changes = set()
    for bid in original.keys() | accepted.keys():
        old, new = original.get(bid, ""), accepted.get(bid, "")
        if old != new:
            changes.update(align_insertions(old, hunks(Edit(bid, 0, len(old), old, new)), intended[bid]))
    rows, allowed = [], []
    for o in gold:
        for x, actual, locus, correct, calc in edit_scores(o, changes):
            allowed.append(locus)
            rows.append(dict(opinion=o["id"], block=x["block"], place=x.get("place") or place(case.doc, x["block"]),
                             old=x["old"], expected=x["new"],
                             actual=actual, correct=correct, calc=calc, variant=x["variant"]))
    traps = [dict(opinion=code, block=x["block"], old=x["old"], actual=portion(x, hits), why=x["why"])
             for code, x, hits in trap_changes(gold, changes)]
    extra = [asdict(h) for h in ordered(changes) if not any(within(h, x) for x in allowed)]
    added = [dict(block=bid, value=token) for kind, bid, token in hallucinations(
        case, [{"block_id": bid, "new": txt} for bid, txt in accepted.items() if original.get(bid) != txt],
        [o["id"] for o in gold]) if kind == "지어낸 숫자"]
    variants = [r for r in rows if r["variant"]]
    return dict(required_hit=sum(r["correct"] for r in rows), required_total=len(rows),
                variant_hit=sum(r["correct"] for r in variants), variant_total=len(variants),
                alternate_spellings=[r for r in rows if r["correct"] and r["actual"] != r["expected"][0]],
                calc_ok=sum(r["calc"] is True for r in rows), calc_total=sum(r["calc"] is not None for r in rows),
                traps=traps, extraneous=extra, invented_numbers=added, loci=rows)


def score(case, opinions, results, approved, revised, folder, attempts, *, derived=None, errors=(), word_evidence=None):
    gold = case.gold["opinions"]
    problems = []
    chat = str(folder / "대화.jsonl")
    progress = str(folder / "진행.json")

    def problem(kind, o, expected, actual, *, block=None, stage=None):
        problems.append({"kind": kind, "opinion": o, "expected": expected, "actual": actual, "block": block, "stage": stage,
                         "place": place(case.doc, block) if block else None, "chat": chat, "progress": progress})

    blocked = any(blocked_export(e) for e in errors)
    for e in errors:
        if blocked_export(e):
            problem(FILE_BLOCKED, "–", "승인한 수정으로 파일 만들기", e.get("reason", e.get("message")))
        else:
            problem("실행 중단", "–", "원고 끝까지 처리", e)
    split, found = split_evidence(case, opinions, results)
    missing = {}
    if opinions is None:
        missing["의견/나누기"] = "기록 없음: 진행.json의 의견 목록"
    result_complete = opinions is not None and all(not a.is_request or a.id in results for a in opinions)
    if not result_complete:
        missing["판단/안내"] = "기록 없음: 진행.json의 최종 판단"
    approved_edits = None if approved is None or approved.keys() - results.keys() else {
        i: results[i].submission.edits for i in approved}
    if approved_edits is None:
        missing["승인"] = "기록 없음: 진행.json의 승인 또는 승인 판의 수정안"
    if attempts is None:
        missing["제안"] = "기록 없음: 완전한 대화.jsonl"
    try:
        file, accepted = word_evidence if word_evidence is not None else file_evidence(
            case, None if approved_edits is None else [e for edits in approved_edits.values() for e in edits],
            revised, derived or folder)
    except (OSError, ValueError, BadZipFile, ET.ParseError) as e:
        file, accepted = file_evidence(case, None, None, folder)
        missing["변경 추적/거절"] = f"기록 없음: 수정본.docx 판독 실패 ({type(e).__name__})"
    if revised is None and derived is not None and not blocked:
        missing["변경 추적/거절"] = "기록 없음: 수정본.docx"
    if accepted is None and derived is not None and not blocked:
        saved = folder / "모두수락.docx"
        if saved.is_file():
            try:
                accepted = snapshot(saved)
            except (OSError, DocxReadError, BadZipFile, ET.ParseError):
                pass
    if accepted is None:
        missing["문서"] = FILE_BLOCKED if blocked else "기록 없음: 수정본.docx 또는 모두수락.docx"
    if revised is None and (derived is None or blocked):
        file["made"] = False  # 이 실행에서 생성 실패를 직접 관찰했다.
    if (file["made"] is False and not blocked) or any(file[k] is False for k in ("approved_only", "reject_original")):
        problem("워드 검증", "–", "승인 내용만 기록하고 전체 거절 시 원본 복원", {k: v for k, v in file.items() if k != "revisions"})

    def owner(i):
        return found.get(i, f"미귀속 {i}")

    grouped = defaultdict(list)
    for row in split["fragments"] or ():
        if row["opinion"]:
            grouped[row["opinion"]].append(row)
    written_known = opinions is not None and approved_edits is not None and (file["made"] is True or derived is None or blocked)
    owners = defaultdict(set)
    for i, edits in (approved_edits or {}).items() if revised is not None else ():
        for e in edits:
            for h in hunks(e):
                owners[h].add(owner(i))
    stats = dict(decision_ok=0, decision_total=len(gold), required_hit=0, required_total=0, variant_hit=0,
                 variant_total=0, traps=0, extraneous=0, invented_numbers=0, invented_citations=0,
                 calc_ok=0, calc_total=0, manual_ok=0, manual_total=0, linked_ok=0, linked_total=0)
    judgments, decision_checks, allowed = {}, {}, {}
    changes_by_opinion = defaultdict(set)
    for h, ids in owners.items():
        for i in ids:
            changes_by_opinion[i].add(h)
    for o in gold:
        code = o["id"]
        fragments = grouped[code]
        rs = [results[r["id"]] for r in fragments if r["id"] in results]
        got = {r["id"]: r["decision"] for r in fragments}
        judgments[code] = got
        if opinions is not None and None not in got.values():
            accepted_status = set(got.values()) & set(o["accept"])
            neutral = {ALREADY, NOTE} if FIX in accepted_status else set()
            conflicting = set(got.values()) - set(o["accept"]) - neutral
            proposed = {h for r in rs for e in r.submission.edits for h in hunks(e)}
            proposed_scores = list(edit_scores(o, proposed))
            out_of_scope = [asdict(h) for h in ordered(proposed) if not any(
                within(h, allowed) for _, _, allowed, _, _ in proposed_scores)]
            wrong = [x["block"] for x, actual, _, correct, _ in proposed_scores if actual != x["old"] and not correct]
            passed = bool(accepted_status) and not (conflicting or out_of_scope or wrong)
            decision_checks[code] = passed
            stats["decision_ok"] += passed
            if not passed:
                problem("판단", code, o["accept"], {"조각": got, "범위 밖": out_of_scope, "틀린 수정 자리": wrong})
        for x, actual, locus, correct, calc in edit_scores(o, changes_by_opinion[code]):
            allowed.setdefault(code, []).append(locus)
            stats["required_total"] += 1
            if x["variant"]:
                stats["variant_total"] += 1
            if calc is not None:
                stats["calc_total"] += 1
            if written_known:
                stats["required_hit"] += correct
                stats["variant_hit"] += correct and x["variant"]
                if not correct:
                    problem("놓친 수정" if actual == x["old"] else "수정 값/범위", code, x["new"], actual, block=x["block"])
                if calc is not None and not calc:
                    c = o["calculation"]
                    expected = compute(c)
                    problem("계산값", code, f"{expected} {c['unit']} ({c['op']}, 표/피드백 대조)", actual, block=x["block"])
                stats["calc_ok"] += calc is True
        for x in o["manual"]:
            stats["manual_total"] += 1
            if opinions is None or None in got.values():
                continue
            todos = [t for r in rs for t in r.submission.todos]
            actual = [t.text for t in todos if x["block"] in t.block_ids]
            passed = any(any(n in t or values(n) and values(n) <= values(t) for n in x["new"]) for t in actual)
            stats["manual_ok"] += passed
            if not passed:
                problem("각주 직접 수정 안내", code, x["new"], actual, block=x["block"])
        if depends := o["depends"]:
            stats["linked_total"] += 1
            if not written_known:
                continue
            source = depends["source"]
            source_ok = portion(source, changes_by_opinion[depends["before"]]) == depends["new"]
            edits = [e for r in fragments for e in approved_edits.get(r["id"], ())]
            def fresh(e):
                return any(s.kind == "block" and s.ref == source["block"] and
                           values(s.value) == values(depends["new"]) for s in e.sources)

            linked = source_ok and all(correct and any(fresh(e) and any(touches(h, x) for h in hunks(e)) for e in edits)
                                       for x, _, _, correct, _ in edit_scores(o, changes_by_opinion[code]))
            stats["linked_ok"] += linked
            if not linked:
                sources = [s for e in edits for s in e.sources]
                problem("연결 의견", code, depends, [asdict(s) for s in sources], block=depends["source"]["block"])

    if written_known:
        for code, x, hits in trap_changes(gold, owners):
            stats["traps"] += 1
            who = ", ".join(sorted({i for h in hits for i in owners[h]}))
            problem("함정", who, f"{x['old']} 유지: {x['why']} ({code})", portion(x, hits), block=x["block"])
        for h in ordered(owners):
            outside = {i for i in owners[h] if not any(within(h, x) for x in allowed.get(i, ()))}
            if outside:
                stats["extraneous"] += 1
                problem("요구 밖 수정", ", ".join(sorted(outside)), "이 의견에서는 해당 원문 범위 유지",
                        f"{h.old!r} → {h.new!r} [{h.a}:{h.z}]", block=h.block)

    invented = defaultdict(set)
    for codes, raw in (attempts or ()) if opinions is not None else ():
        keys = sorted({owner(k) for k in codes})
        for name, bid, token in hallucinations(case, raw, keys):
            invented[(name, ", ".join(keys), bid, token)].add("제안")
    if written_known and revised is not None:
        for i, edits in approved_edits.items():
            keys = sorted({owner(k) for k in (i, *results[i].tied)})
            for name, bid, token in hallucinations(case, [asdict(e) for e in edits], keys):
                invented[(name, ", ".join(keys), bid, token)].add("파일")
    for (kind, code, bid, token), stages in sorted(invented.items()):
        stats["invented_numbers" if kind == "지어낸 숫자" else "invented_citations"] += 1
        problem(kind, code, "원고·의견·독립 계산에 있는 값/인용만", token, block=bid, stage=sorted(stages))

    unsolved = []
    for a in opinions or ():
        if not a.is_request:
            continue
        r = results.get(a.id)
        if r is None:
            continue
        if r.status == UNSOLVED:
            why = [asdict(x) for x in r.issues]
            unsolved.append({"opinion": a.id, "why": why})
            problem("풀지 못함", a.id, "해결·검토 결과", why)
        elif r.reviewed is False or r.doubts or any(x.code == "kept" for x in r.issues):
            problem("검토/다시 풀기 미완료·지적", a.id, "검토 완료 및 지적 없음", {"reviewed": r.reviewed,
                    "doubts": [asdict(x) for x in r.doubts], "issues": [asdict(x) for x in r.issues]})
    if not result_complete:
        stats.update(decision_ok=None, manual_ok=None)
    if not written_known:
        stats.update(required_hit=None, variant_hit=None, calc_ok=None, linked_ok=None, traps=None, extraneous=None)
    if attempts is None or not written_known:
        stats.update(invented_numbers=None, invented_citations=None)
    return {"split": split, "stats": stats, "file": file, "document": document_score(case, accepted),
            "problems": problems, "missing": missing, "unsolved": unsolved if result_complete else None,
            "judgments": judgments if opinions is not None else None, "decision_checks": decision_checks, "written": [
                asdict(h) | {"opinions": sorted(owners[h])} for h in ordered(owners)] if written_known else None}
