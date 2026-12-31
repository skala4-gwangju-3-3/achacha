"""실제 자료·LibreOffice·인터넷 없이 실행기의 경계만 검사한다."""
from decimal import Decimal
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from docx import Document as Word

from doejipi.context import Context
from doejipi.docx_read import TRACKED_MESSAGE, read_docx
from doejipi.docx_write import write_tracked
from doejipi.models import Budget, BudgetExceeded
from doejipi.schema import Block, Document, Edit, Opinion
from doejipi.tools import Tools
from tests.realcases import real_free, real_run
from tests.realcases.oracle import Case, compute


def joined_word(tmp_path):
    src = tmp_path / 'source.docx'
    word = Word()
    p = word.add_paragraph()
    p.add_run('Intro seg').bold = True
    p.add_run('ment stays.')
    word.save(src)
    return src


def test_revision_pieces_and_full_roundtrip(tmp_path, monkeypatch):
    src = joined_word(tmp_path)
    doc = read_docx(src)
    e = Edit('p0', 6, 13, 'segment', 'passage')
    dst = tmp_path / 'tracked.docx'
    write_tracked(src, dst, doc, [e])
    monkeypatch.setattr(real_free, 'pages', lambda src, folder: 3 if src == dst else 1)
    checks = real_free.write_checks(src, dst, doc, [e], tmp_path, 1)
    assert all(checks[k] for k in ('xml_zip', 'accepted_text', 'rejected_text', 'parts_ok', 'revisions_ok'))
    assert checks['revisions']['actual'] == {'ins': 1, 'del': 2}
    assert checks['page_ok'] is False and checks['resolved_pages'] == {'accepted': 1, 'rejected': 1}
    assert read_docx(tmp_path / '모두수락.docx').blocks[0].text == 'Intro passage stays.'
    assert read_docx(tmp_path / '모두거절.docx').blocks[0].text == 'Intro segment stays.'


def test_free_records_tracked_input_rejection(tmp_path, monkeypatch):
    src = joined_word(tmp_path)
    doc = read_docx(src)
    dst = tmp_path / 'tracked.docx'
    write_tracked(src, dst, doc, [Edit('p0', 6, 13, 'segment', 'passage')])
    monkeypatch.setattr(real_free, 'pages', lambda *args: 2)
    row = real_free.measure('01', dst, tmp_path / 'results')
    assert row['status'] == '추적 변경 거절'
    assert row['read_error']['message'] == TRACKED_MESSAGE
    assert row['pages'] == 2 and not row['probes']


def test_macro_package_not_passed_to_office(tmp_path, monkeypatch):
    src = joined_word(tmp_path)
    with ZipFile(src, 'a') as z:
        z.writestr('word/vbaProject.bin', b'not executable; name guard only')
    monkeypatch.setattr(real_free, 'pages', lambda *args: pytest.fail('opened a macro package'))
    row = real_free.measure('01', src, tmp_path / 'results')
    assert row['failures'][0]['check'] == '원본 ZIP/XML'
    assert '매크로' in row['failures'][0]['message']


def test_product_read_page_plan_visits_every_block_once():
    blocks = [Block(f'p{i}', 'para', 'text' * 850) for i in range(6)]
    blocks += [Block(f't1r{i}c1p0', 'cell', 'cell' * 700, table='t1', row=i, col=1) for i in range(1, 4)]
    blocks += [Block('p6', 'para', 'last')]
    doc = Document('docx', blocks)
    ctx = Context(doc, Opinion('o1', 'Change just one term.'))
    tools = Tools(ctx)
    for start in real_run.read_starts(doc):
        got = ctx.read.copy()
        tools.read({'from': start})
        assert got < ctx.read
    assert ctx.read == {b.id for b in blocks}


def test_budget_shared_and_start_gate(tmp_path):
    budget = real_run.Ledger(2.5, tmp_path / '장부.json')
    assert isinstance(budget, Budget)
    assert real_run.minimum_usd(5) == Decimal('1.05')
    budget.hold(1.4)
    with pytest.raises(BudgetExceeded):
        budget.hold(1.2)
    budget.settle(1.4, 1.4)
    assert real_run.can_start(budget, 5)
    assert not real_run.can_start(budget, 6)
    assert Budget(2.5, budget.path).spent == 1.4


def test_no_gold_numbers_citations_and_verified_calculation(tmp_path):
    doc = Document('docx', [Block('p0', 'para', 'Observed 13 and 9 (Choi, 2022).')])
    case = Case(tmp_path / 'source.docx', doc, '1. Derive the gap.', None)
    events = [{'type': 'step', 'opinion': 'o1', 'step': {'calls': [
        {'tool': 'calc', 'result': 'calc1: 13-9 = 4'},
        {'tool': 'calc', 'result': '계산할 수 없는 식입니다.'},
    ]}}]
    edits = [{'block_id': 'p0', 'old': 'Observed', 'new': 'Observed 4; 9981 (Fictitious, 2049) [91]'}]
    hits = real_run.unsupported(case, SimpleNamespace(items={}), events, [(['o1'], edits)], {})
    seen = {(x['kind'], x['token']) for x in hits}
    assert {('숫자', '9981'), ('인용', 'fictitious 2049'), ('인용', '[91]')} <= seen
    assert ('숫자', '4') not in seen
    assert compute({'op': 'difference', 'inputs': [
        {'use': None, 'old': '13%', 'value': '13'}, {'use': None, 'old': '9%', 'value': '9'},
    ]}) == Decimal('4')


def test_no_gold_mock_uses_product_flow_and_writes_zero_cost(tmp_path, monkeypatch):
    src = joined_word(tmp_path)
    case = Case(src, read_docx(src), '1. 원자료를 다시 확인해 주세요.', None)
    out = tmp_path / 'output'
    out.mkdir()
    monkeypatch.setattr(real_free, 'pages', lambda *args: 1)
    ledger = real_run.Ledger(0, out / '장부.json')
    got = real_run.run_case(case, real_run.RealFake(case), ledger, out, 1, [], True)
    assert got['status'] == '완료' and got['actual_opinions'] == got['expected_opinions'] == 1
    assert got['file']['approved_only'] and got['file']['rejected_text']
    assert not got['unsolved'] and got['grade'] is None and got['cost']['usd'] == 0
