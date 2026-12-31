"""에이전트가 쓰는 도구: 차례 보기, 읽기, 찾기, 계산하기."""

from __future__ import annotations

import ast
import json
from decimal import Decimal, DivisionByZero, InvalidOperation
from typing import Any

from .coverage import search_keys, section_path
from .find import Number, find_spots, numbers, quoted
from .schema import FIX, Block, Document, SchemaError, Source, parse_submission
from .verify import (
    CONSTANTS,
    CalcProblem,
    Calculation,
    Context,
    evaluate,
    measure,
    source_problem,
)

PAGE = 9000  # 도구가 한 번에 돌려주는 글자 수


def parse_json(text: str) -> Any:
    """앞뒤에 다른 글이 붙어 있어도 첫 JSON 객체를 읽는다."""
    start = text.find("{")
    if start < 0:
        raise SchemaError("JSON 객체가 없습니다")
    try:
        return json.JSONDecoder(strict=False).raw_decode(text[start:])[0]
    except ValueError as e:
        raise SchemaError(f"JSON을 읽지 못했습니다: {e}") from None


def _line(b: Block) -> str:
    """글과 그 자리의 종류. 자동 번호는 글에 없으므로 따로 적는다. 붙여 적으면 모델이 old에 번호까지 옮긴다."""
    marks = [{"heading": "제목", "caption": "표·그림 제목", "footnote": "각주", "header": "머리글"}.get(b.kind, "")]
    if b.number:
        marks.append(f"번호 {b.number}" if b.kind == "footnote" else f"자동 번호 {b.number}")
    if b.rows > 1:
        marks.append(f"아래로 {b.rows}행 합침")
    mark = ", ".join(m for m in marks if m)
    return f"[{b.id}]{f' ({mark})' if mark else ''} {b.text}"


def _section(doc: Document, name: str) -> list[Block]:
    """제목 아래의 글. 제목은 자동 번호까지 적어도, 번호를 빼고 적어도 된다."""
    bare = {b.title: b.text.strip() for b in doc.blocks if b.kind == "heading"}
    steps = name.split(" > ")

    def under(b: Block) -> bool:
        names = [(s, bare.get(s, s)) for s in section_path(b)]
        return any(name in n for n in names) or len(steps) == len(names) and all(x in n for x, n in zip(steps, names))

    return [b for b in doc.blocks if under(b) or (name == "맨 앞" and not b.section)]


def _table_lines(doc: Document, table: str) -> list[str]:
    rows: dict[int, list[str]] = {}
    for b in doc.table(table):
        rows.setdefault(b.row or 0, []).append(_line(b))
    return [f"표 {table}", *(" | ".join(r) for r in rows.values())]


class Tools:
    def __init__(self, ctx: Context):
        self.ctx, self.doc = ctx, ctx.doc

    def run(self, tool: str, args: dict[str, Any]) -> str:
        if tool not in ("outline", "read", "find", "count", "calc"):
            return f"{tool}라는 도구는 없습니다. outline, read, find, count, calc, submit 가운데 고르세요."
        try:
            return getattr(self, tool)(args)
        except SchemaError as e:
            return f"형식 오류: {e}"
        except (TypeError, ValueError, AttributeError, KeyError, ArithmeticError, RecursionError):  # 도구 하나 때문에 전체가 멈추지 않게 한다
            return f"형식 오류: {tool}에 넣은 args의 모양이 다릅니다. 도구 설명의 예와 같은 모양으로 다시 넣으세요."

    def outline(self, _: dict[str, Any]) -> str:
        out, seen = [], set()
        for b in self.doc.blocks:
            if b.table and b.table not in seen:
                seen.add(b.table)
                out.append(f"  표 {b.table}: 첫 행 {' | '.join(c.text for c in self.doc.table(b.table) if c.row == 1)}")
            elif b.kind == "heading":
                out.append(f"{'  ' * (len(b.section) - 1)}{_line(b)}")
            elif b.kind == "caption":
                out.append("  " + _line(b))
        notes = [b.id for b in self.doc.blocks if b.kind in ("footnote", "header")]
        if notes:
            out.append(f"각주와 머리글: {', '.join(notes[:40])}")
        if self.doc.unread:
            names = {"image": "그림", "textbox": "글상자", "equation": "수식", "hidden": "숨긴 글자"}
            out.append("읽지 못한 것: " + ", ".join(f"{names.get(u.kind, '개체')}({u.near} 근처)" for u in self.doc.unread[:20]))
        out.append(f"글은 모두 {sum(len(b.text) for b in self.doc.blocks):,}자다.")
        return "\n".join(out)

    def read(self, args: dict[str, Any]) -> str:
        doc, wanted, unknown = self.doc, [], []
        remaining = args.get("unread") is True
        if remaining:
            wanted = [b for i in self.ctx.pending_read if i not in self.ctx.read and (b := doc.get(i))]
            if not wanted:
                return "검사에서 더 읽으라고 한 자리 가운데 남은 곳은 없습니다."
        elif args.get("from"):
            at = next((i for i, b in enumerate(doc.blocks) if args["from"] in (b.id, b.table)), None)
            if at is None:
                return f"{args['from']}라는 자리는 없습니다."
            wanted = doc.blocks[at:]
        elif args.get("section"):
            name = str(args["section"]).strip()
            wanted = _section(doc, name)
            if not wanted:
                return f"「{name}」이라는 제목은 없습니다. outline에 나온 제목을 그대로 쓰세요."
        else:
            ids = args.get("ids")
            if not isinstance(ids, list) or not ids:
                return "ids, section, from 가운데 하나를 넣으세요."
            for i in map(str, ids):
                hit = [b for b in doc.blocks if i in (b.id, b.table)]
                wanted += hit
                unknown += [] if hit else [i]
        out: list[str] = [f"{i}라는 자리는 없습니다." for i in unknown]
        size, shown = 0, set()
        for b in wanted:
            if b.id in shown:
                continue
            group = doc.table(b.table) if b.table else [b]
            lines = _table_lines(doc, b.table) if b.table else [_line(b)]
            if size and size + sum(map(len, lines)) > PAGE:
                onward = '{"unread": true}' if remaining else f'{{"from": "{b.table or b.id}"}}'
                out.append(f'길어서 여기까지다. 이어서 읽으려면 read {onward}')
                break
            out += lines
            size += sum(map(len, lines))
            shown |= {g.id for g in group}
        self.ctx.read |= shown
        return "\n".join(out)

    def find(self, args: dict[str, Any]) -> str:
        changes = parse_submission({"decision": FIX, "reason": "찾기", "changes": args.get("changes")}).changes
        if not changes:
            return "changes에 찾을 것을 하나 이상 넣으세요."
        spots, excluded = find_spots(self.doc, changes)
        if len(spots) <= 80:
            self.ctx.searched = self.ctx.searched | search_keys(changes)
        out = []
        for s in spots:
            b = self.doc.get(s.block_id)
            assert b is not None
            kind = " (이 값으로 구한 비율일 수 있음)" if s.why == "ratio" else ""
            kind += " (따옴표로 옮긴 말. 남의 말이면 고치지 않는다)" if quoted(b.text, s.start, s.end) else ""
            text = b.text if len(b.text) < 200 else f"…{b.text[max(0, s.start - 80) : s.end + 80]}…"
            out.append(f"- {s.id} 「{s.text}」{kind}{'' if b.editable else ' (고칠 수 없는 자리)'}: {text}")
        out = [f"찾은 자리 {len(spots)}곳", *out[:80]]
        if excluded:
            out.append("뺀 자리: " + "; ".join(f"{x.block_id} 「{x.text}」 {x.why}" for x in excluded[:12]))
        return "\n".join(out)

    def count(self, args: dict[str, Any]) -> str:
        """표의 칸이나 문단을 코드가 센다. 아무 수나 만들지 못하게 같은 열의 칸이나 같은 종류의 문단만 받는다."""
        of, ids = str(args.get("of", "")).strip(), args.get("ids")
        if not of or not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            return "of에는 무엇을 세는지, ids에는 하나하나의 자리 번호를 넣으세요."
        found = [self.ctx.seen.get(i) for i in ids]
        unknown = [i for i, b in zip(ids, found) if b is None]
        if unknown:
            return f"{', '.join(unknown)}라는 자리는 없습니다. 표는 칸의 번호(t1r2c1p0)로 적으세요."
        twice = [i for i in dict.fromkeys(ids) if ids.count(i) > 1]
        if twice:
            return f"{', '.join(twice)}을(를) 두 번 넣었습니다. 한 번씩만 넣으세요."
        blocks = [b for b in found if b is not None]
        if any(not b.text.strip() or b.table and b.row == 1 for b in blocks):
            return "빈 칸이나 표의 머리행은 셀 수 없습니다."
        if len({(b.kind, b.table, b.col) for b in blocks}) > 1:
            return "한 표의 같은 열에 있는 칸끼리, 또는 같은 종류의 문단끼리만 셀 수 있습니다. 나누어 센 뒤 calc로 더하세요."
        cid = f"count{sum(k.startswith('count') for k in self.ctx.calcs) + 1}"
        self.ctx.calcs[cid] = Calculation(cid, str(len(blocks)), Decimal(len(blocks)), [Source("block", b.id, b.text) for b in blocks])
        return f"{cid}: {len(blocks)} ({of}: {', '.join(b.text[:20] for b in blocks)})"

    def calc(self, args: dict[str, Any]) -> str:
        expression = str(args.get("expression", "")).replace("×", "*").replace("÷", "/").replace(",", "")
        inputs = []
        for s in args.get("inputs") or []:
            if not isinstance(s, dict) or s.get("kind") not in ("block", "feedback", "calc", "answer"):
                return "inputs에는 kind(block, feedback, calc, answer), ref, value를 넣으세요."
            inputs.append(Source(s["kind"], str(s.get("ref", "")), str(s.get("value", ""))))
        try:
            tree = ast.parse(expression, mode="eval")
            result = evaluate(tree.body)
        except (SyntaxError, ValueError, DivisionByZero, InvalidOperation, RecursionError):
            return "계산할 수 없는 식입니다. 숫자와 + - * / 괄호만 쓰세요."
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                v = Decimal(str(node.value))
                mine = [(s, n.value) for s in inputs for n in numbers(s.value) if abs(n.value) == v]
                if not mine and v in CONSTANTS:
                    continue  # 써도 되는 자리인지는 measure가 본다
                signed = mine[0][1] if mine else v  # 음수의 출처도 찾는다
                problem = source_problem(self.ctx, Number(signed, None, 0, 0, str(node.value)), [s for s, _ in mine], any_unit=True)
                if problem:
                    return f"식에 쓴 {node.value}의 출처를 확인하지 못했습니다. {problem}"
        try:
            measure(self.ctx, expression, inputs)
        except CalcProblem as e:
            return f"식에 쓴 숫자의 출처를 확인하지 못했습니다. {e}"
        cid = f"calc{sum(k.startswith('calc') for k in self.ctx.calcs) + 1}"
        self.ctx.calcs[cid] = Calculation(cid, expression, result, inputs)
        return f"{cid}: {expression} = {result.quantize(Decimal('0.000001')).normalize():f}"

