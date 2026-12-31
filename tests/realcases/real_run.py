"""실제 원고 시험. --regrade는 저장 기록만, --모의는 0원, --실행은 실제 모델을 불러 돈이 든다."""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import threading
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path
from time import monotonic
from zipfile import BadZipFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    if not sys.flags.isolated:
        raise SystemExit("python -I로 실행하세요.")
    sys.path.insert(0, str(ROOT))

from doejipi.agent import SPLIT_SYSTEM
from doejipi.docx_read import read_docx
from doejipi.flow import Flow, FlowError, Team
from doejipi.lessons import load as lessons
from doejipi.models import PRICES, ModelError, OpenAIModel
from doejipi.pipeline import FinalizeError, groups
from doejipi.review import SYSTEM as REVIEW_SYSTEM
from doejipi.schema import ALREADY, DECISIONS, FIX, UNSOLVED
from doejipi.tools import PAGE, _line, _table_lines
from doejipi.verify import combine
from tests.realcases.fake import Fake, calc_tool, reply, tool
from tests.realcases.grade import FILE_BLOCKED, attempts_from, blocked_export, citations, score, snapshot
from tests.realcases.oracle import NOTE, Case, compute, span, values
from tests.realcases.real_free import dump, error, external, files, output_folder, pages, write_checks, zip_parts
from tests.realcases.regrade import regrade_case
from tests.realcases.render import cells, detail
from tests.realcases.run import MODEL, Ledger, Meter, charge_by_opinion, execution_status

LABEL = re.compile(r"^(?:\(?(\d{1,2})[.)]\s+)(\S.*)$")
SOLVE = re.compile(r'<의견 번호="([^"]+)번">\n(.*?)\n</의견>', re.S)
BRACKET = re.compile(r"(?<![\w])\[(\d+(?:\s*[,;–-]\s*\d+)*)\]")
TOOL_RESULT = re.compile(r"^(?:count\d+: (\d+) \(|calc\d+: [^\n]* = (-?\d+(?:\.\d+)?))", re.M)


def feedback_items(feedback):
    return [x.strip() for x in feedback.splitlines() if x.strip()]


def manuscript_counts(doc):
    return {"paragraphs": sum(b.kind in {"heading", "caption", "para"} for b in doc.blocks),
            "tables": len({b.table for b in doc.blocks if b.table}),
            "footnotes": sum(b.kind == "footnote" for b in doc.blocks), "comments": len(doc.comments)}


def validate_gold(case):
    """기존 정답 구조를 유지하되 실제 문서에 표·각주·메모 유무를 강제하지 않는다."""
    gold = case.gold
    def require(ok, note):
        if not ok:
            raise ValueError(f"{case.src.parent.name} 정답: {note}")
    def locus(x):
        b = case.doc.get(x["block"])
        require(b is not None and b.text == x["anchor"], f"앵커 불일치: {x['block']}")
        require(x["old"] and b.text.count(x["old"]) == x["count"] == 1, f"원문 횟수 불일치: {x['block']} {x['old']!r}")
        if "전체횟수" in x:
            require(sum(t.text.count(x["old"]) for t in case.doc.blocks) == x["전체횟수"], "원고 전체 원문 횟수 불일치")
        return b
    ops = gold["opinions"]
    require(gold["counts"] == manuscript_counts(case.doc), "저장한 구조 수가 다름")
    require(4 <= len(ops) <= 6, "의견은 4~6개")
    require(len({o['id'] for o in ops}) == len({o['text'] for o in ops}) == len(ops), "의견 ID/내용 중복")
    attached = [(c.block_id, c.text) for c in case.doc.comments if c.text.strip() and not c.done]
    require([(o['comment']['block'], o['text']) for o in ops if o['comment']] == attached, "기존 워드 메모가 정답에 빠졌거나 다름")
    require([o['quote'] for o in ops if not o['comment']] == feedback_items(case.feedback), "피드백과 정답의 원문/순서가 다름")
    ids, occupied = {o['id']: o for o in ops}, defaultdict(list)
    note_no = 0
    for o in ops:
        code = o["id"]
        require(o["accept"] and set(o["accept"]) <= {*DECISIONS, NOTE}, f"{code}: 판단")
        if o['accept'] == [NOTE]:
            note_no += 1
        if o['comment']:
            locus(o['comment'])
        else:
            label = LABEL.fullmatch(o['quote'])
            require(label and label[1] == o['label'] and label[2] == o['text'], f"{code}: 피드백 번호/원문")
            require(code == (f'n{note_no}' if o['accept'] == [NOTE] else f'o{int(label[1])}'), f"{code}: ID")
        require(bool(o['edits']) == (FIX in o['accept']), f"{code}: 자동 수정과 판단 불일치")
        if o.get('확신') == '낮음':
            require(bool(o.get('확신_까닭')), f"{code}: 낮은 확신 까닭 없음")
        for x in [*o['edits'], *o['manual']]:
            b = locus(x)
            a, z = span(x)
            require(b.editable == (x in o['edits']) and x['new'] and all(n and n != x['old'] for n in x['new']), f"{code}: 수정 자리/새 문구")
            require(not any(a < j and i < z for i, j in occupied[b.id]), f"{code}: 겹치는 정답")
            occupied[b.id].append((a, z))
        for x in o['traps']:
            locus(x)
            a, z = span(x)
            require(not any(e['block'] == x['block'] and a < span(e)[1] and span(e)[0] < z for e in o['edits']), f"{code}: 정답과 겹치는 함정")
        if o['proof']:
            locus(o['proof'])
        if c := o['calculation']:
            for x in c['inputs']:
                locus(x)
                number = Decimal(x['use'] or x.get('value', x['old']))
                require(number in (values(o['text']) if x['use'] else values(x['old'])), f"{code}: 계산 입력 근거")
            result = compute(c)
            require(result == Decimal(c['expected']) and any(all(result in values(n) for n in x['new'])
                    for x in [*o['edits'], *o['manual']]), f"{code}: 계산 결과 불일치")
        if d := o['depends']:
            locus(d['source'])
            require(d['before'] in ids and d['before'] != code and any(e['block'] == d['source']['block'] and
                    e['old'] == d['source']['old'] and d['new'] in e['new'] for e in ids[d['before']]['edits']), f"{code}: 연결 근거")


def load_case(src):
    zip_parts(src)  # 손상/매크로가 붙은 원고는 모델·LibreOffice에 보내지 않는다
    base = src.parent
    paths = [base / x for x in ("피드백.txt", "정답.json")]
    if any(p.is_symlink() for p in paths):
        raise ValueError("피드백·정답 파일에 심볼릭 링크를 쓰지 마세요.")
    fb = paths[0].read_text(encoding="utf-8")
    case = Case(src, read_docx(src), fb, json.loads(paths[1].read_text(encoding="utf-8")) if paths[1].is_file() else None)
    if case.gold is not None:
        validate_gold(case)
    if not feedback_items(fb):
        raise ValueError("피드백이 비었습니다.")
    return case


class RealFake(Fake):
    """검증에 필요한 근거만 읽고, 용어 수정의 전수 읽기 조건에는 실제 read 페이지를 보낸다."""
    def __init__(self, case):
        self.has_gold = case.gold is not None
        if self.has_gold:
            super().__init__(case)
        self.case = case
        self.page_starts = read_starts(case.doc)

    def complete(self, system, messages):
        first = messages[0]['content']
        if not self.has_gold and system == SPLIT_SYSTEM:
            body = first.split('<피드백>\n', 1)[1].rsplit('\n</피드백>', 1)[0]
            return reply(opinions=[{'quote': x, 'request': True} for x in feedback_items(body)])
        if system in (SPLIT_SYSTEM, REVIEW_SYSTEM):
            if not self.has_gold:
                return reply(ways=['직접 확인합니다.']) if '답은 아직 나오지 않았다' in first else reply(objections=[])
            return super().complete(system, messages)
        if not self.has_gold:
            return reply(calls=[tool('submit', decision='student', reason='정답 없는 모의 실행입니다.', reanalysis=False,
                                     todos=[{'text': '의견을 직접 검토합니다.', 'block_ids': []}])])
        m = SOLVE.search(first)
        if not m or m[2] not in self.by_text:
            raise AssertionError('정답에 없는 의견을 가짜 모델이 받았습니다.')
        ident, o = 'o' + m[1], self.by_text[m[2]]
        x = [*o['edits'], *o['manual'], *o['traps'], *o.get('reads', [])]
        x += [o['proof']] if o['proof'] else []
        x += o['calculation']['inputs'] if o['calculation'] else []
        x += [o['depends']['source']] if o['depends'] else []
        ids = list(dict.fromkeys(self.case.doc.get(t['block']).table or t['block'] for t in x))
        reads = ([tool('read', **{'from': bid}) for bid in self.page_starts] if o['accept'][0] == FIX
                 else [tool('read', ids=[bid]) for bid in ids])
        asks = [reads[i:i + 8] for i in range(0, len(reads), 8)]
        if o['calculation']:
            count, calc = calc_tool(o, ident)
            asks += [[c] for c in [*count, calc]]
        n = sum(t['role'] == 'assistant' for t in messages)
        if n < len(asks):
            return reply(calls=asks[n])
        return reply(calls=[tool('submit', **self.submission(o, ident, first, messages, []))])


def read_starts(doc):
    """Tools.read가 반환할 수 있는 페이지 첫 자리. 표는 중간에서 가르지 않는다."""
    starts, tables, size = [], set(), 0
    for b in doc.blocks:
        if b.table in tables:
            continue
        if b.table:
            tables.add(b.table)
        width = sum(map(len, _table_lines(doc, b.table))) if b.table else len(_line(b))
        if not starts or size and size + width > PAGE:
            starts.append(b.table or b.id)
            size = 0
        size += width
    return starts


def ref_tokens(text):
    return citations(text) | {f'[{x}]' for m in BRACKET.finditer(text) for x in re.findall(r'\d+', m[1])}


def unsupported(case, flow, events, attempts, approved):
    # 제품이 실제로 반환한 검증된 산술만 허용한다. 모델 입력/응답에서 주장한 결과는 근거가 아니다.
    calcs = defaultdict(set)
    for ev in events:
        if ev['type'] != 'step':
            continue
        for call in ev['step'].get('calls', []):
            if call['tool'] in ('count', 'calc') and (m := TOOL_RESULT.match(call.get('result', ''))):
                calcs[ev['opinion']].add(Decimal(m[1] or m[2]))
    for i, item in flow.items.items():
        if item.result and item.result.context:
            calcs[i].update(c.result for c in item.result.context.calcs.values())
    remarks = [m[2] if (m := LABEL.fullmatch(s)) else s for s in feedback_items(case.feedback)]
    originals = [*remarks, *(b.text for b in case.doc.blocks), *(c.text for c in case.doc.comments)]
    valid_values = set().union(*(values(t) for t in originals))
    valid_citations = set().union(*(ref_tokens(t) for t in originals))
    results = defaultdict(set)
    for stage, ids, edits in [('제안', ids, e) for ids, e in attempts] + [
            ('파일', [i, *flow.items[i].result.tied], [asdict(e) for e in flow.items[i].result.submission.edits]) for i in approved]:
        computed = set().union(*(calcs[i] for i in ids))
        for e in edits:
            if not isinstance(e, dict):
                continue
            bid, old, new = (str(e.get(k, '')) for k in ('block_id', 'old', 'new'))
            b = case.doc.get(bid)
            if old and b and b.text.count(old) == 1:
                new = b.text.replace(old, new, 1)  # 인용의 저자가 수정 경계 밖에 있을 수 있다
            for v in values(new) - valid_values - computed:
                results[('숫자', bid, format(v.normalize(), 'f'))].add((stage, ','.join(ids)))
            for ref in ref_tokens(new) - valid_citations:
                results[('인용', bid, ref)].add((stage, ','.join(ids)))
    return [dict(kind=k, block=b, token=v, sightings=sorted(stages)) for (k,b,v), stages in sorted(results.items())]


def eligible(flow):
    return {i: x.version for i, x in flow.items.items() if x.result and x.result.status in (FIX, ALREADY)}


def exclusion(flow, approved):
    """선택하지 않은 실제 제안도 다시 내보내어 승인 경계를 시험한다. 모델은 다시 부르지 않는다."""
    fixes = sorted(i for i in approved if flow.items[i].result.status == FIX)
    if not fixes:
        return None
    skip = {fixes[-1]}
    while True:
        bigger = skip | {i for g in groups(flow.results) if skip.intersection(g.opinion_ids) for i in g.opinion_ids}
        bigger |= {i for i in approved if bigger.intersection(flow.items[i].leans)}
        if bigger == skip:
            return {i: v for i, v in approved.items() if i not in skip}, sorted(skip)
        skip = bigger


def selected_edits(case, flow, approved):
    return combine({i: flow.items[i].result.submission.edits for i in approved if flow.items[i].result.status == FIX}, case.doc)


def word_score_evidence(checks, folder):
    return ({'made': True, 'approved_only': checks['accepted_text'] and checks['revisions_ok'],
             'reject_original': checks['rejected_text'], 'revisions': checks['revisions']},
            snapshot(folder / '모두수락.docx'))


def score_confidence(case, scored):
    low = {o['id'] for o in case.gold['opinions'] if o.get('확신') == '낮음'}
    scored['confidence'] = {flag: {'total': len(ids), 'decision_ok': sum(scored['decision_checks'].get(i) is True for i in ids)}
                            for flag in ('높음', '낮음')
                            if (ids := [o['id'] for o in case.gold['opinions'] if (o['id'] in low) == (flag == '낮음')])}
    for p in scored['problems']:
        p['확신'] = '낮음' if p['opinion'] in low else '높음' if p['opinion'] in (scored['judgments'] or {}) else None


def run_case(case, model, budget, folder, original_pages, built_in, mock):
    began, spent = monotonic(), budget.spent
    records, events, cut, errors = [], [], {}, []
    lock = threading.Lock()
    chat = folder / '대화.jsonl'
    chat.touch()
    def on(ev):
        t = ev['type']
        with lock:
            when = monotonic()
            if t in ('opinions', 'settled'):
                cut[t] = when
            row = {k: v for k, v in ev.items() if k not in {'result', 'results', 'opinions', 'links'}}
            if t == 'result':
                r = ev['result']
                row.update(status=r.status, reviewed=r.reviewed, issues=[asdict(x) for x in r.issues],
                           submission=r.submission.to_dict(), doubts=[asdict(x) for x in r.doubts], tied=r.tied)
            elif t == 'opinions':
                row['opinions'] = [asdict(x) for x in ev['opinions']]
            elif t == 'settled':
                row['links'] = [asdict(x) for x in ev['links']]
            events.append({'at': when - began, **row})
    flow = Flow(case.src, case.doc, on=on)
    team = Team(*(Meter(model, role, budget, chat, records, lock) for role in ('solver','reviewer')), built_in)
    out, approved, withheld = None, {}, None
    stage = 'run'
    try:
        flow.run(team, case.feedback)
        approved = eligible(flow)
        if mock and (part := exclusion(flow, approved)):
            filtered, skipped = part
            negative = Flow(case.src, case.doc)
            # finish가 Item을 닫는다. Item은 새로 만들되 이미 계산한 결과는 그대로 쓴다.
            negative.opinions, negative.links = flow.opinions, flow.links
            negative.items = {k: replace(v) for k, v in flow.items.items()}
            try:
                sub = folder / '미승인_대조'
                another = negative.finish(sub, filtered)
                withheld = {'excluded': skipped, 'approved': filtered,
                            'checks': write_checks(case.src, another.revised, case.doc, selected_edits(case, negative, filtered), sub, original_pages)}
            except (FlowError, FinalizeError) as e:
                refusal = error(e) | {'stage': 'finish'}
                withheld = {'excluded': skipped, 'status': execution_status([refusal]), 'error': refusal}
            except (OSError, ValueError, BadZipFile) as e:
                withheld = {'excluded': skipped, 'error': error(e)}
        stage = 'finish'
        out = flow.finish(folder, approved)
    except (FlowError, FinalizeError, ModelError) as e:
        errors.append(error(e) | {'stage': stage})
    stopped = monotonic()
    dump(folder / '진행.json', {'events': events, 'approved': approved, 'errors': errors, 'calls': len(records)})
    attempts = list(attempts_from(records))
    file = {'made': out is not None}
    word_evidence = None
    if out:
        try:
            file |= write_checks(case.src, out.revised, case.doc, selected_edits(case, flow, approved), folder, original_pages)
            file['approved_only'] = file['accepted_text'] and file['revisions_ok']
            if case.gold is not None:
                # 실제 워드에는 하나의 수정이 여러 추적 삭제 런으로 기록될 수 있다.
                word_evidence = word_score_evidence(file, folder)
        except (OSError, ValueError, BadZipFile) as e:
            file['error'] = error(e)
    scored = None
    if case.gold is not None:
        try:
            scored = score(case, flow.opinions if 'opinions' in cut else None,
                           {r.opinion_id: r for r in flow.results}, approved, out.revised if out else None,
                           folder, attempts, errors=errors, word_evidence=word_evidence)
            score_confidence(case, scored)
        except (OSError, ValueError, BadZipFile) as e:
            scored = {'error': error(e)}
    unsolved = {a.id: ([asdict(x) for x in item.result.issues] if item and item.result else ['해결 결과 없음'])
                for a in flow.opinions if a.is_request and (not (item := flow.items.get(a.id)) or not item.result or item.result.status == UNSOLVED)}
    split = cut.get('opinions', stopped)
    last = cut.get('settled', stopped)
    per_op = defaultdict(float)
    for rec in records:
        for i in rec['opinions']:
            per_op[i] += rec['seconds']  # 병렬 호출도 각각 합산, 벽시계와 다름
    wall = {}
    for event in events:
        i = event.get('opinion')
        if event['type'] == 'state' and event['state'] == 'solving':
            wall.setdefault(i, [event['at'], None])
        if event['type'] == 'result' and i in wall:
            wall[i][1] = event['at']
    return dict(status=execution_status(errors), errors=errors, expected_opinions=opinion_count(case), actual_opinions=len(flow.opinions),
                unsolved=unsolved, approvals=approved, file=file, withheld=withheld, grade=scored,
                unsupported=unsupported(case, flow, events, attempts, approved if out else {}), output=str(folder),
                timing={'split_seconds': split-began, 'solve_seconds': last-split, 'flow_seconds': stopped-began,
                        'total_seconds': monotonic()-began, 'sum_call_seconds_by_opinion': per_op,
                        'wall_seconds_by_opinion': {i: z-a for i,(a,z) in wall.items() if z is not None}},
                cost={'usd': budget.spent-spent, 'by_opinion': charge_by_opinion(records, [x.id for x in flow.opinions]),
                      'budget_refusals': sum(r.get('error') == 'BudgetExceeded' for r in records)}, calls=len(records))


def opinion_count(case):
    if case.gold is not None:
        return len(case.gold['opinions'])
    return len(feedback_items(case.feedback)) + sum(bool(c.text.strip()) and not c.done for c in case.doc.comments)


def minimum_usd(n):
    return Decimal(n) * Decimal('0.12') + Decimal('0.45')


def can_start(budget, opinion_number):
    return Decimal(str(budget.limit)) - Decimal(str(budget.spent)) >= minimum_usd(opinion_number)


def report(out, rows, budget, model):
    dump(out/'결과.json', {'runs': rows, 'limit_usd': budget.limit, 'spent_usd': budget.spent, 'model': model})
    lines = ['# 실제 원고 아차차 실행', f'장부 ${budget.spent:.4f} / ${budget.limit:.2f}', '',
             '| 번호 | 상태 | 원본/수정 쪽 | 분리/기대 | 판단 | 문서 수정 | 미해결 | 근거 없는 값/인용 | 돈 | 전체 초 |',
             '|---|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        t, c = r.get('timing', {}), r.get('cost', {})
        f = Counter(x['kind'] for x in r.get('unsupported', []))
        grade = r.get('grade') or {}
        stats, doc = grade.get('stats', {}), grade.get('document') or {}
        judgment = f"{stats['decision_ok']}/{stats['decision_total']}" if stats.get('decision_ok') is not None else '–'
        edits = f"{doc['required_hit']}/{doc['required_total']}" if doc else '–'
        lines.append(f"| {r['id']} | {r['status']} | {r.get('pages','–')}/{r.get('file', {}).get('pages','–')} | "
          f"{r.get('actual_opinions','–')}/{r.get('expected_opinions','–')} | {judgment} | {edits} | {len(r['unsolved']) if 'unsolved' in r else '–'} | "
          f"{f['숫자']}/{f['인용']} | {c.get('usd','–')} | {round(t['total_seconds'],2) if t else '–'} |")
    for r in rows:
        for e in r.get('errors', []):
            if blocked_export(e):
                lines.append(f"\n- {r['id']} {FILE_BLOCKED} (까닭: {e['message']})")
    lines += ['', '문서별 상세 판정, 검토와 수정 전 제안 대화, 승인·미승인 OOXML 대조는 결과 JSON과 번호별 폴더에 있다.']
    (out/'결과.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')


def regrade_word(case, revised, results, approved, work):
    edits = combine({i: results[i].submission.edits for i in approved if results[i].status == FIX}, case.doc)
    checks = write_checks(case.src, revised, case.doc, edits, work, None, layout=False)
    return word_score_evidence(checks, work)


def regrade_saved(folder, saved, out, only=()):
    saved, out = external(saved), external(out)
    if out.is_relative_to(saved) or saved.is_relative_to(out):
        raise ValueError('재채점 출력은 기존 실행 폴더와 겹치지 않아야 합니다.')
    summary = json.loads((saved / '결과.json').read_text(encoding='utf-8'))
    ids = [r['id'] for r in summary['runs']]
    if not ids or any(not isinstance(i, str) or not i.isdecimal() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError('결과.json의 원고 번호가 비었거나 잘못되었습니다.')
    if set(only) - set(ids):
        raise ValueError('저장된 결과에 없는 번호입니다.')
    sources = files(folder, only or ids, feedback=True)
    rows = []
    for i, src in sources.items():
        run_dir = saved / i
        if run_dir.is_symlink() or any((run_dir / name).is_symlink() for name in
                                      ('진행.json', '대화.jsonl', '수정본.docx', '모두수락.docx')):
            raise ValueError(f'{i}: 실행 기록에는 심볼릭 링크를 쓰지 마세요.')
        case = load_case(src)
        if case.gold is None:
            raise ValueError(f'{i}: 다시 채점할 정답.json이 없습니다.')
        row = regrade_case(case, run_dir, read_word=regrade_word)
        score_confidence(case, row)
        rows.append(row | {'id': i})
    target = output_folder(out, folder)
    dump(target / '결과_다시채점.json', {'model_calls': 0, 'source': str(saved), 'runs': rows})
    lines = ['# 실제 원고 다시채점', '모델 호출: 0', '',
             cells('번호', '판단', '의견 수정', '문서 수정', '문서 계산', '미해결', '채점 문제'), cells(*['---'] * 7)]
    def ratio(row, hit, total):
        return '–' if row.get(hit) is None or not row.get(total) else f'{row[hit]}/{row[total]}'

    for row in rows:
        s, d = row['stats'], row['document'] or {}
        lines.append(cells(row['id'], ratio(s, 'decision_ok', 'decision_total'), ratio(s, 'required_hit', 'required_total'),
                           ratio(d, 'required_hit', 'required_total'), ratio(d, 'calc_ok', 'calc_total'),
                           len(row['unsolved']) if row['unsolved'] is not None else '–', len(row['problems'])))
    for row in rows:
        lines += ['', f"### {row['id']}", '', *detail(row)]
    md = target / '결과_다시채점.md'
    md.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return md


def main():
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument('--모의', dest='mock', action='store_true')
    modes.add_argument('--실행', dest='real', action='store_true')
    modes.add_argument('--regrade', type=Path, metavar='저장한 실행 폴더')
    p.add_argument('--folder', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--only', action='append', default=[])
    p.add_argument('--budget', type=float, default=2.5)
    p.add_argument('--model', choices=PRICES, default=MODEL)
    p.add_argument('--정답검사', action='store_true', dest='validate', help='--모의와 함께, 원문 좌표만 검사하고 종료')
    args = p.parse_args()
    if not math.isfinite(args.budget) or args.budget < 0 or args.validate and not args.mock:
        p.error('비용 상한은 0 이상의 유한한 값, --정답검사는 --모의만 가능합니다.')
    try:
        if args.regrade is not None:
            print(regrade_saved(args.folder, args.regrade, args.out, args.only))
            return
        sources = files(args.folder, args.only, feedback=True)
        cases = {i: load_case(s) for i,s in sources.items()}
        if args.validate:
            for i, c in cases.items():
                print(i, len(c.gold['opinions']) if c.gold is not None else '정답 없음')
            return
        out = output_folder(args.out, args.folder)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile) as e:
        p.error(str(e))
    budget = Ledger(args.budget, out/'장부.json')
    model_name = args.model if args.real else '모의'
    model = OpenAIModel(args.model, budget) if args.real else None
    built_in = lessons()
    rows, ready = [], []
    for i, case in cases.items():
        sub = out/i
        sub.mkdir()
        try:
            n = pages(case.src, sub)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
            rows.append(dict(id=i, status='원본 PDF 조판 불가', errors=[error(e)]))
        else:
            ready.append((n, i))
    for n, i in sorted(ready):
        case = cases[i]
        k = opinion_count(case)
        header = dict(id=i, pages=n, expected_opinions=k)
        if args.real and not can_start(budget, k):
            row = dict(status='돈 부족으로 하지 않음', remaining_usd=max(0,budget.limit-budget.spent), minimum_usd=float(minimum_usd(k)))
        else:
            try:
                row = run_case(case, model if model is not None else RealFake(case), budget, out/i, n, built_in, args.mock)
            except Exception as e:
                row = dict(status='시험 오류', errors=[error(e)])
        rows.append(header | row)
        report(out, rows, budget, model_name)
        print(f"{i} {n}쪽 · {row['status']}", flush=True)
    report(out, rows, budget, model_name)
    if any(r['status'] not in {'완료','돈 부족으로 하지 않음'} for r in rows):
        raise SystemExit('완료하지 못한 원고가 있습니다. 결과.json을 확인하세요.')


if __name__ == '__main__':
    main()
