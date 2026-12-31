"""원고 하나와 피드백을 끝까지 처리한다: 의견 나누기 → 풀기 → 승인 → 파일 만들기."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .agent import bare, number, split_feedback
from .derived import broken as derived_issues, copies_left, opposite_edits
from .docx_read import read_docx
from .docx_write import DocxWriteError, accept_all, reject_all, write_tracked
from .find import caption_of, find_text
from .links import rests_on
from .models import Model
from .pointers import reference_issues
from .report import ReportRow, write_report
from .schema import ALREADY, ASK, FIX, UNSOLVED, Document, Edit, Issue, Opinion, Quote, Result
from .verify import Bundle, after, apply_text, bundles, combine, recheck, table_issues

Event = Callable[[dict[str, Any]], None]
REVISED, REPORT = "수정본.docx", "수정대조표.docx"


class FinalizeError(RuntimeError):
    """승인한 것을 파일로 만들 수 없을 때. 문장은 화면에 그대로 보인다."""

    def __init__(self, message: str, *, block: str = "", opinions: Sequence[str] = ()):
        super().__init__(message)
        self.block, self.opinions = block, list(opinions)


def write_probe(src: Path, doc: Document) -> Callable[[list[Edit]], str | None]:
    """수정을 임시 파일에 실제로 써 보고, 안 되면 이유를 돌려주는 함수."""

    def probe(edits: list[Edit]) -> str | None:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                write_tracked(src, Path(tmp) / "probe.docx", doc, edits)
            except DocxWriteError as e:
                return str(e)
        return None

    return probe


def collect_opinions(model: Model, doc: Document, feedback: str, on: Event = lambda _: None) -> list[Opinion]:
    """붙여 넣은 피드백과 원고에 달린 메모를 의견으로 나눈다."""
    out: list[Opinion] = []
    sources = [(feedback, None, None)] if feedback.strip() else []
    sources += [(c.text, c.block_id, c.until) for c in doc.comments if c.text.strip() and not c.done]
    for source, (text, block_id, until) in enumerate(sources):
        on({"type": "split"})
        found, _ = split_feedback(model, text)
        out += [replace(o, block_id=block_id, until=until, label="" if block_id else o.label, group=f"{source}:{o.group}" if o.group else "") for o in found]
    return number(out)


def groups(results: list[Result]) -> list[Bundle]:
    """함께 승인하거나 거절해야 하는 의견의 묶음."""
    return bundles({r.opinion_id: r.submission.edits for r in results if r.status == FIX})


# --- 사람이 읽는 위치 ---


def place(doc: Document, block_id: str) -> str:
    """"3. 결론, 2번째 문단"처럼 사람이 찾을 수 있는 위치."""
    b = doc.get(block_id)
    if b is None:
        return block_id
    if b.table:
        cap = caption_of(doc, b.table)
        return f"{cap.title if cap else f'{b.table[1:]}번째 표'}, {b.row}행 {b.col}열"
    if b.kind == "caption":
        return b.title
    if b.kind == "heading":
        return f"제목 「{b.title}」"
    if b.kind == "footnote":
        return f"{'미주' if b.id.startswith('en') else '각주'} {b.number}".strip()
    if b.kind == "header":
        return "바닥글" if b.id.startswith("ft") else "머리글"
    same = [x.id for x in doc.blocks if x.section == b.section and x.kind == "para"]
    return f"{b.section[-1] if b.section else '맨 앞'}, {same.index(b.id) + 1}번째 문단"


def snippet(text: str, edits: list[Edit], every: Sequence[Edit] = (), width: int = 40) -> tuple[str, str]:
    """edits 둘레의 고치기 전과 고친 뒤. 고친 뒤에는 같은 문단의 다른 수정(every)도 들어가 파일과 같은 글이 된다."""
    left, right = max(0, min(x.start for x in edits) - width), min(len(text), max(x.end for x in edits) + width)
    every = [*every] or edits
    while cut := [x for x in every if x.start < right and left < x.end and not (left <= x.start and x.end <= right)]:
        left, right = min([left, *(x.start for x in cut)]), max([right, *(x.end for x in cut)])
    head, tail = "…" if left else "", "…" if right < len(text) else ""
    inside = [replace(x, start=x.start - left, end=x.end - left) for x in every if left <= x.start and x.end <= right]
    return head + text[left:right] + tail, head + apply_text(text[left:right], inside) + tail


BLOCK_ID = re.compile(r"(?<![A-Za-z0-9])(?:p\d+|t\d+r\d+c\d+p\d+|t\d+|(?:fn|en|hd|ft)\d+p\d+)(?![A-Za-z0-9])")


def humanize(doc: Document, text: str) -> str:
    """모델과 검증이 쓰는 자리 번호를 사람이 찾을 수 있는 말로 바꾼다."""

    def name(m: re.Match[str]) -> str:
        cells = doc.table(m[0])
        if cells:
            return place(doc, cells[0].id).rsplit(",", 1)[0]
        return place(doc, m[0]) if doc.get(m[0]) else m[0]

    return BLOCK_ID.sub(name, text)


_MODEL_FIELDS = re.compile(r"(?<![A-Za-z])(?:decision|edits|spots|todos|quotes|changes|question|ways|basis|reanalysis|calc\d*|count\d*|submit|find|read|keep|recalc|fix|student|already|JSON)(?![A-Za-z])")


def plain(doc: Document, text: str) -> str:
    """학생에게 보여 줄 검사 설명. 모델의 재제출 명령은 따로 둔다."""
    lines = []
    for line in re.sub(rf"({BLOCK_ID.pattern}):\d+-\d+", r"\1", text).splitlines():
        kept = []
        for part in re.split(r"(?<=[다요]\.)\s+", line.removeprefix("- ")):
            detail = re.sub(r"「[^」]*」", "", part)
            if part and not _MODEL_FIELDS.search(detail):
                kept.append(part)
        if kept:
            lines.append(humanize(doc, " ".join(kept)))
    return "\n".join(lines) or "답이 검사 기준에 맞지 않았습니다."


def unsolved_reason(doc: Document, r: Result) -> str:
    # 검증 지적에는 버린 수정안의 값이 들어갈 수 있으므로 그 값을 결과로 내보내지 않는다.
    why = next((i.message for i in r.issues if i.code == "model" and i.message), r.submission.reason)
    return plain(doc, why)


def unread_places(doc: Document) -> dict[str, list[str]]:
    """읽지 못한 것의 종류와 자리."""
    kinds = {"image": "그림", "textbox": "글상자", "equation": "수식"}
    out: dict[str, list[str]] = {}
    for u in doc.unread:
        out.setdefault(kinds.get(u.kind, "기타 개체"), []).append(place(doc, u.near))
    return out


# --- 파일 만들기 ---


@dataclass
class Outcome:
    revised: Path
    report: Path
    edits: list[Edit]
    notes: int
    left: int  # 수정대조표의 남은 일과 여쭤볼 것


def finalize(src: Path, out: Path, doc: Document, opinions: list[Opinion], results: list[Result], approved: set[str], title: str = "수정대조표", more: Sequence[str] = ()) -> Outcome:
    """승인한 의견만 모아 처음부터 다시 검증하고, 통과할 때만 파일을 쓴다."""
    by_id = {r.opinion_id: r for r in results}
    fixes = {i: by_id[i] for i in sorted(approved) if i in by_id and by_id[i].status == FIX}
    for g in groups(results):
        chosen = [i for i in g.opinion_ids if i in fixes]
        if chosen and len(chosen) != len(g.opinion_ids):
            raise FinalizeError(f"{_names(g.opinion_ids)} 의견은 같은 자리를 고칩니다. 작업 화면에서 이 의견을 함께 승인하거나 「반영하지 않기」를 눌러 함께 빼 주세요.", opinions=g.opinion_ids)
    for i, r in fixes.items():
        issues = recheck(r.context, r).issues
        if issues:
            raise FinalizeError(f"{_names([i])} 의견이 다시 확인하는 단계에서 걸렸습니다. {plain(doc, issues[0].message)} 해당 의견을 돌려보내거나 「반영하지 않기」를 눌러 주세요.", block=issues[0].where, opinions=[i])
    try:
        edits = combine({i: r.submission.edits for i, r in fixes.items()}, doc)
    except ValueError as e:  # 다시 계산한 값을 의견마다 다르게 넣었을 때
        raise FinalizeError(f"승인한 의견이 같은 자리를 서로 다르게 고칩니다. {e}") from None
    if old := outdated(doc, fixes):
        raise FinalizeError(old)
    broken = [*table_issues(doc, edits), *derived_issues(doc, edits)]
    if broken:
        issue = broken[0]
        people = _calculation_owners(doc, fixes, issue)
        raise FinalizeError(f"승인한 수정을 모으면 표가 맞지 않습니다. {plain(doc, issue.message)} {_finish_action(people, '표의 입력과 계산 결과를 함께 고치게')}", block=issue.where, opinions=people)
    if wrong := opposite_edits(doc, edits):
        issue = wrong[0]
        raise FinalizeError(f"{humanize(doc, issue.message)} 관련 의견을 돌려보내거나 반영하지 말아 주세요.", block=issue.where)
    for issue in copies_left(doc, edits):
        b = doc.get(issue.where)
        if b and b.editable and issue.code == "derived_copy":
            people = _calculation_owners(doc, fixes, issue)
            raise FinalizeError(f"{place(doc, b.id)}: {issue.message} {_finish_action(people, '이 자리도 고치게')}", block=b.id, opinions=people)
        if b and not any(b.id in t.block_ids or b.text.strip() in t.text or t.text == f"{b.id}: {issue.message}" for r in fixes.values() for t in r.submission.todos):
            more = [*more, f"{place(doc, b.id)}: {issue.message}" + (" 이 자리는 직접 고쳐 주세요." if issue.code == "derived_copy" else "")]
    lost = reference_issues(doc, edits)
    if lost:
        raise FinalizeError(f"승인한 수정을 모으면 글이 가리키는 곳이 없어집니다. {humanize(doc, lost[0].message)} 관련 의견을 돌려보내거나 그 수정의 승인을 풀어 주세요.", block=lost[0].where)

    kept = [r for r in results if r.status != FIX or r.opinion_id in fixes]  # 반영하지 않은 수정안의 뒷일은 적지 않는다
    notes = _notes(doc, kept)
    out.mkdir(parents=True, exist_ok=True)
    revised, report = out / REVISED, out / REPORT
    try:
        write_tracked(src, revised, doc, edits, notes)
    except DocxWriteError as e:
        raise FinalizeError(f"워드 파일을 만들지 못했습니다. {e}") from None
    _reopen(revised, doc, edits)
    questions = _merged([(r.opinion_id, humanize(doc, r.submission.question)) for r in results if r.status == ASK])
    todos = _merged([(r.opinion_id, humanize(doc, x)) for r in kept for x in [*(t.text for t in r.submission.todos), *_doubted(doc, r)]])
    unread = [f"{kind} {len(at)}개는 읽지 못했습니다. 그 안의 글자와 숫자를 직접 확인해 주세요: {', '.join(list(dict.fromkeys(at))[:5])} 근처" for kind, at in unread_places(doc).items()]
    write_report(report, title, _rows(doc, opinions, by_id, approved, edits), questions, [*todos, *more, *unread])
    return Outcome(revised, report, edits, len(notes), len(questions) + len(todos) + len(more))


def _calculation_owners(doc: Document, fixes: dict[str, Result], issue: Issue) -> list[str]:
    b = doc.get(issue.where)
    if issue.related:
        return [i for i, r in fixes.items() if any(e.block_id in issue.related for e in r.submission.edits)]
    return [i for i, r in fixes.items() if any((c := doc.get(e.block_id)) and b and c.table and c.table == b.table for e in r.submission.edits)]


def _finish_action(ids: list[str], work: str) -> str:
    who = f"{_names(ids)} 의견" if ids else "표를 고친 의견"
    return f"작업 화면에서 {who}을 돌려보내 {work} 하거나, 그 의견에서 「반영하지 않기」를 눌러 표 수정을 빼고 만들어 주세요."


def outdated(doc: Document, fixes: dict[str, Result]) -> str | None:
    """함께 반영할 수정(fixes)이 서로의 옛값을 근거로 쓰는가. 쓰면 화면에 그대로 보일 문장."""
    for i, r in fixes.items():
        solved = {_same(e) for e in r.context.moved}  # 풀 때 이미 바뀐 것으로 본 자리
        others = {j: x.submission.edits for j, x in fixes.items() if j != i and j not in r.tied}
        under = {j: edits for j, edits in others.items() if solved & {_same(e) for e in edits} or rests_on(doc, r, edits)}
        moved = combine(under, doc)
        if {_same(e) for e in moved} == solved:  # 풀 때 본 것과 같아 이미 확인했다
            continue
        # 이유나 할 일에 적은 옛값은 원고에 들어가지 않으므로 막지 않는다
        if any(x.code != "told_number" for x in recheck(replace(r.context, moved=moved), r).issues):
            return f"{_names([i])} 의견은 다른 의견이 고치기 전의 값을 근거로 씁니다. 돌려보내서 새 값으로 다시 풀어 주세요."
    return None


def _same(e: Edit) -> tuple[str, int, int, str]:
    return e.block_id, e.start, e.end, e.new


def _names(ids: Sequence[str]) -> str:
    return ", ".join(map(bare, ids)) + "번"


def _merged(said: Sequence[tuple[str, str]]) -> list[str]:
    """여러 의견에서 나온 같은 말은 한 줄로 모으고 의견 번호를 함께 적는다."""
    by: dict[str, list[str]] = {}
    for i, text in said:
        by.setdefault(text, []).append(i)
    return [f"({_names(list(dict.fromkeys(ids)))}) {text}" for text, ids in by.items()]


def _doubted(doc: Document, r: Result) -> list[str]:
    """승인했더라도 검토가 끝까지 남긴 지적은 숨기지 않는다."""
    out = [f"검토에서 이런 지적이 남았습니다. 맞는지 확인해 주세요: {o.why}{f' ({place(doc, o.block_id)})' if doc.get(o.block_id) else ''}" for o in r.doubts]
    if r.reviewed is False:
        out.append("검토를 마치지 못했습니다. 고친 곳을 원고와 한 번 더 견주어 주세요.")
        out.extend(plain(doc, i.message) for i in r.issues if i.code == "review_model")
    return out


def _notes(doc: Document, results: list[Result]) -> list[tuple[str, str]]:
    """학생이 할 일이 있는 자리에 다는 메모. 한 자리에는 하나로 모은다."""
    by: dict[str, list[tuple[str, str]]] = {}
    for r in results:
        for t in r.submission.todos:
            for bid in t.block_ids:
                b = doc.get(bid)
                if b:
                    by.setdefault(bid, []).append((r.opinion_id, humanize(doc, t.text)))
    out: dict[tuple[str, str], str] = {}
    for bid, said in by.items():
        b, body = doc.get(bid), "\n".join(_merged(said))
        # 구역마다 있는 머리글의 메모는 모두 첫 문단에 달린다. 같은 말은 한 번만 단다
        out.setdefault((place(doc, bid) if b and b.kind == "header" else bid, body), bid)
    return [(bid, body) for (_, body), bid in out.items()]


def _reopen(revised: Path, doc: Document, edits: list[Edit]) -> None:
    """만든 파일을 다시 열어, 모두 거부하면 원본이고 모두 적용하면 승인한 글인지 본다."""
    with tempfile.TemporaryDirectory() as tmp:
        yes, no = Path(tmp) / "yes.docx", Path(tmp) / "no.docx"
        accept_all(revised, yes)
        reject_all(revised, no)
        got_yes, got_no = read_docx(yes), read_docx(no)
    want = [b.text for b in after(doc, edits).blocks if b.text]
    if [b.text for b in got_yes.blocks] != want or [b.text for b in got_no.blocks] != [b.text for b in doc.blocks]:
        revised.unlink(missing_ok=True)
        raise FinalizeError("만든 파일을 다시 열어 보니 승인한 내용과 달라 내보내지 않았습니다.")


def _rows(doc: Document, opinions: list[Opinion], by_id: dict[str, Result], approved: set[str], edits: list[Edit]) -> list[ReportRow]:
    rows, done = [], set()
    # 위치는 원고 기준이지만 표를 찾는 데 쓰는 표제에는 승인한 새 인원이 보여야 한다.
    captions = {b.id for b in doc.blocks if b.kind == "caption"}
    revised = after(doc, [e for e in edits if e.block_id in captions])
    order = {b.id: n for n, b in enumerate(doc.blocks)}
    for o in opinions:
        r = by_id.get(o.id)
        if r is None:  # 빠뜨린 것이 없는지 보이도록 의견이 아니라고 본 글도 남긴다
            rows.append(ReportRow("-", o.text, "", "", o.ignored_reason or "고쳐 달라는 말이 아닌 것으로 보았습니다.", "해당 없음"))
            continue
        if o.id in done:
            continue
        together = [x for x in opinions if x.id == o.id or x.id in r.tied]  # 합쳐 푼 의견은 한 줄로 적는다
        done |= {x.id for x in together}
        no, text, s = ", ".join(bare(x.id) for x in together), "\n".join(x.text for x in together), r.submission
        yes = all(x.id in approved for x in together)
        if r.status == FIX and yes:
            by: dict[str, list[Edit]] = {}
            for e in s.edits:
                by.setdefault(e.block_id, []).append(e)
            for bid in sorted(by, key=order.__getitem__):
                b = doc.get(bid)
                assert b is not None
                rows.append(ReportRow(no, text, place(revised, bid), *snippet(b.text, by[bid], [e for e in edits if e.block_id == bid]), "고침"))
        elif r.status == FIX:
            rows.append(ReportRow(no, text, "", "", "수정안을 반영하지 않음", "미완"))
        elif r.status == ALREADY:
            where = "\n".join(place(revised, q.block_id) for q in s.quotes)
            shown = [_quoted(doc, q, edits) for q in s.quotes]
            quoted, now = ("\n".join(x) for x in zip(*shown)) if shown else ("", "")
            after_them = "다른 의견의 수정안을 반영하지 않아, 근거로 든 글이 원고에 없습니다." if not all(b for _, b in shown) else f"다른 의견에서 고친 뒤의 글입니다.\n{now}"
            rows.append(ReportRow(no, text, where, quoted, "고칠 것 없음" if now == quoted else after_them, "이미 반영됨" if yes else "확인 필요"))
        elif r.status == ASK:
            rows.append(ReportRow(no, text, "", "", "교수님께 여쭤본 뒤 고침", "확인 필요"))
        elif r.status == UNSOLVED:
            rows.append(ReportRow(no, text, "", "", unsolved_reason(doc, r), "풀지 못함"))
        else:
            rows.append(ReportRow(no, text, "", "", s.reason, "미완"))
    return rows


def _quoted(doc: Document, q: Quote, edits: list[Edit]) -> tuple[str, str]:
    """근거로 든 글의 (고치기 전, 고친 뒤). 다른 의견이 고친 뒤의 글을 근거로 들었으면 원고의 글과 나란히 놓는다."""
    b = doc.get(q.block_id)
    if b is None or find_text(b.text, q.text):
        return q.text, _now(doc, q, edits)
    here = [e for e in edits if e.block_id == b.id]
    return snippet(b.text, here, here) if here else (b.text[:120], "")


def _now(doc: Document, q: Quote, edits: list[Edit]) -> str:
    """근거로 든 글이 다른 의견의 수정으로 바뀌었으면 바뀐 글."""
    b = doc.get(q.block_id)
    at = b.text.find(q.text) if b else -1
    mine = [replace(e, start=e.start - at, end=e.end - at) for e in edits if e.block_id == q.block_id and at <= e.start and e.end <= at + len(q.text)] if at >= 0 else []
    return apply_text(q.text, mine) if mine else q.text
