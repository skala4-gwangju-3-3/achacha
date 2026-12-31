"""고칠 곳을 워드의 변경 내용 추적(w:del, w:ins)과 메모로 써 넣는다."""

from __future__ import annotations

import copy
import itertools
import os
import posixpath
import re
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from lxml import etree

from .docx_read import (
    RELS,
    Package,
    Para,
    Scanner,
    W,
    is_page_break,
    note_numbers,
    scan,
)
from .schema import Document, Edit

COMMENTS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
COMMENTS_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class DocxWriteError(ValueError):
    """고칠 수 없는 요청. 하나라도 있으면 파일을 만들지 않는다."""


def _el(tag: str, **attrs) -> etree._Element:
    return etree.Element(W + tag, {W + k: str(v) for k, v in attrs.items()})


def _text(tag: str, value: str) -> etree._Element:
    e = _el(tag)
    e.text = value
    e.set(XML_SPACE, "preserve")
    return e


def _run(source: etree._Element, children) -> etree._Element:
    """source와 같은 서식의 run."""
    r = etree.Element(W + "r", dict(source.attrib))
    rpr = source.find(W + "rPr")
    if rpr is not None:
        r.append(copy.deepcopy(rpr))
    r.extend(children)
    return r


def _new_run(source: etree._Element, text: str, drop_style: bool) -> etree._Element:
    children = []
    for piece in re.split("([\t\n])", text):
        if piece == "\t":
            children.append(_el("tab"))
        elif piece == "\n":
            children.append(_el("br"))
        elif piece:
            children.append(_text("t", piece))
    r = _run(source, children)
    for old in r.findall(f"{W}rPr/{W}rPrChange"):  # 새 글자에는 서식을 바꾼 기록이 없다
        old.getparent().remove(old)
    if drop_style:  # 하이퍼링크 밖에 넣는 글자가 링크처럼 보이지 않게
        for style in r.findall(f"{W}rPr/{W}rStyle"):
            style.getparent().remove(style)
    return r


def _wrap(tag: str, child, meta) -> etree._Element:
    ids, author, date = meta
    e = _el(tag, id=next(ids), author=author, date=date)
    e.append(child)
    return e


# ---- 검사와 계획 ------------------------------------------------------------


def _check(edit: Edit, doc: Document, para: Para | None) -> str | None:
    """거절 이유. 통과하면 None."""
    block = doc.get(edit.block_id)
    if block is None or para is None:
        return "원고에 없는 자리입니다"
    if not block.editable or para.part != "body":
        return "각주, 머리글, 바닥글은 고치지 않습니다"
    if block.text != para.text:
        return "읽어 둔 문서와 원본 파일의 글이 다릅니다"
    if not 0 <= edit.start <= edit.end <= len(para.text):
        return "글자 위치가 문단을 벗어납니다"
    if para.text[edit.start : edit.end] != edit.old:
        return f"그 자리의 글자는 '{para.text[edit.start:edit.end]}'라서 '{edit.old}'와 다릅니다"
    if ILLEGAL.search(edit.new) or "\r" in edit.new:
        return "새 글에 워드에 넣을 수 없는 제어 문자가 있습니다"
    atoms = para.atoms[edit.start : edit.end]
    around = atoms or para.atoms[max(edit.start - 1, 0) : edit.start + 1]
    if around and (atoms or len(around) == 2) and any(s.kind == "field" for s in around[0].scope if all(s in a.scope for a in around)):
        return "자동 번호, 상호 참조, 차례 안의 글자라 워드가 다시 계산하면 사라집니다. 워드에서 직접 고쳐야 합니다"
    if atoms:
        if any(a.scope != atoms[0].scope for a in atoms):
            return "하이퍼링크나 필드(자동 번호, 상호 참조 등)의 경계를 걸칩니다"
        if any(a.child is not a.el for a in atoms):
            return "덧말이나 특수 문자 개체 안의 글자는 고치지 않습니다"
        if any(is_page_break(a.el) for a in atoms):
            return "쪽 나누기나 단 나누기가 들어 있습니다. 지워지지 않게 그 앞과 뒤를 나눠서 고쳐야 합니다"
        if any(edit.start < b < edit.end for b in para.barriers):
            return "각주 번호, 그림, 수식을 사이에 두고 있습니다. 나눠서 고쳐야 합니다"
    return None


def _common(a: tuple, b: tuple) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] is b[n]:
        n += 1
    return n


def _insert_point(para: Para, pos: int):
    """삽입할 자리: ('after'|'before', 글자 번호 또는 XML 요소, 그 자리를 감싸는 경계들).

    하이퍼링크나 필드의 끝에서는 그 바깥에 넣는다.
    """
    prev = pos - 1 if pos > 0 else None
    nxt = pos if pos < len(para.atoms) else None
    left = para.atoms[prev].scope if prev is not None else para.head
    right = para.atoms[nxt].scope if nxt is not None else para.tail
    n = _common(left, right)
    if prev is not None and len(left) == n:
        return "after", prev, left
    if nxt is not None and len(right) == n:
        return "before", nxt, right
    if prev is not None:
        return "after", left[n].last, left[:n]
    return "before", right[n].first, right[:n]


def _apply(para: Para, edits: list[Edit], meta) -> str | None:
    """문단 하나의 수정을 한꺼번에 반영한다. 글자 번호는 모두 원본 기준이다."""
    deleted: set[int] = set()
    before: dict[int, list] = {}
    after: dict[int, list] = {}
    outside = []  # (side, XML 요소, w:ins)
    for e in edits:
        deleted.update(range(e.start, e.end))
        if not e.new:
            continue
        if e.start < e.end:  # 바꾸기: 지운 글자 뒤에, 지워지는 첫 글자의 서식으로
            atom = para.atoms[e.start]
            side, at, scope = "after", e.end - 1, atom.scope
        else:  # 삽입: 바로 앞 글자의 서식으로
            atom = para.atoms[max(e.start - 1, 0)]
            side, at, scope = _insert_point(para, e.start)
        drop = any(s.kind == "link" for s in atom.scope[_common(atom.scope, scope) :])
        ins = _wrap("ins", _new_run(atom.run, e.new, drop), meta)
        if isinstance(at, int):
            a = para.atoms[at]
            other = at + 1 if side == "after" else at - 1
            if a.child is not a.el and 0 <= other < len(para.atoms) and para.atoms[other].child is a.child:
                return "덧말이나 특수 문자 개체 안에는 글자를 넣을 수 없습니다"
            (after if side == "after" else before).setdefault(at, []).append(ins)
        else:
            if at is None or para.el not in at.iterancestors():
                return "여러 문단에 걸친 필드의 경계에는 글자를 넣을 수 없습니다"
            outside.append((side, at, ins))

    for i, a in enumerate(para.atoms):  # 문단 가운데의 쪽 나누기는 앞뒤에 글이 있어야 다시 읽어도 같은 글이다
        if is_page_break(a.el):
            left = any(j not in deleted for j in range(i)) or any(e.new for e in edits if e.end <= i)
            right = any(j not in deleted for j in range(i + 1, len(para.atoms))) or any(e.new for e in edits if e.start > i)
            if not left or not right:
                return "쪽 나누기 앞이나 뒤의 글을 모두 지울 수 없습니다. 워드에서 직접 지워야 합니다"

    for side, element, ins in outside:  # run을 다시 짜기 전에 형제로 붙인다
        (element.addnext if side == "after" else element.addprevious)(ins)

    touched = deleted | set(before) | set(after)
    runs = dict.fromkeys(para.atoms[i].run for i in sorted(touched))
    by_child: dict = {}
    for i, a in enumerate(para.atoms):
        if a.run in runs:
            by_child.setdefault(a.child, []).append(i)
    for run in runs:
        _rebuild(run, by_child, para, deleted, before, after, meta)
    return None


def _rebuild(run, by_child, para, deleted, before, after, meta):
    """run 하나를 그대로 둘 조각, 지울 조각, 새로 넣을 조각으로 나눈다."""
    pieces: list[tuple[str, etree._Element]] = []
    for child in [c for c in run if c.tag != W + "rPr"]:
        idx = by_child.get(child)
        if not idx:
            pieces.append(("keep", child))
            continue
        whole = para.atoms[idx[0]].el is child and child.tag == W + "t"
        groups = [[idx[0]]]
        for i in idx[1:]:
            if whole and ((i in deleted) != (i - 1 in deleted) or i in before or i - 1 in after):
                groups.append([i])
            else:
                groups[-1].append(i)
        for g in groups:
            pieces += [("ins", x) for x in before.get(g[0], [])]
            gone = g[0] in deleted
            if whole and (len(groups) > 1 or gone):
                value = "".join(para.chars[i] for i in g)
                part = _text("delText" if gone else "t", value)
            else:
                part = child
            pieces.append(("del" if gone else "keep", part))
            pieces += [("ins", x) for x in after.get(g[-1], [])]

    new = []
    for kind, group in itertools.groupby(pieces, key=lambda p: p[0]):
        items = [p[1] for p in group]
        if kind == "ins":
            new += items
        else:
            r = _run(run, items)
            new.append(_wrap("del", r, meta) if kind == "del" else r)
    for copy_ in [c for e in new for c in e.iter(W + "rPrChange")][1:]:  # 나뉜 조각이 같은 기록 번호를 쓰지 않게
        copy_.set(W + "id", str(next(meta[0])))
    for e in new:
        run.addprevious(e)
    run.getparent().remove(run)


# ---- 메모 -------------------------------------------------------------------


def _anchor(para: Para, pkg: Package, s: Scanner, paras: dict[str, Para]) -> tuple[Para | None, str]:
    """메모를 달 본문 문단과, 어디 이야기인지 알리는 머리말.

    워드는 각주와 머리글 안의 메모를 허용하지 않고, 리브레오피스는 그런 파일을 열지 못한다.
    """
    if para.part == "body":
        return para, ""
    body = [p for p in s.paras if p.part == "body"]
    first = next((p for p in body if p.text.strip()), body[0] if body else None)
    if para.part in ("header", "footer"):
        return first, "머리글: " if para.part == "header" else "바닥글: "
    key, name = para.id.rsplit("p", 1)[0], "각주" if para.part == "footnote" else "미주"
    text = para.text.strip()
    number = note_numbers(pkg, s).get(key) or f"「{text[:20]}{'…' if len(text) > 20 else ''}」"
    return paras.get(s.refs[key][0]) if key in s.refs else first, f"{name} {number}: "


def _xml_bytes(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _add_notes(pkg: Package, notes, meta, changed: dict[str, etree._Element]):
    ids, author, date = meta
    existing = pkg.related("comments")
    if existing:
        name = existing[0]
        comments = pkg.xml(name)
    else:
        base = posixpath.dirname(pkg.main)
        name = next(
            n for i in itertools.count() if (n := posixpath.join(base, f"comments{i or ''}.xml")) not in pkg.files
        )
        comments = etree.Element(W + "comments", nsmap={"w": W[1:-1]})
        rels_name = pkg.rels_name(pkg.main)
        if rels_name in pkg.files:
            rels = pkg.xml(rels_name)
        else:
            rels = etree.Element(RELS + "Relationships", nsmap={None: RELS[1:-1]})
        used = {r.get("Id") for r in rels}
        rid = next(f"rId{i}" for i in itertools.count(1) if f"rId{i}" not in used)
        etree.SubElement(rels, RELS + "Relationship", Id=rid, Type=COMMENTS_REL, Target=posixpath.relpath(name, base or "."))
        types = pkg.xml("[Content_Types].xml")
        etree.SubElement(types, f"{{{CONTENT_TYPES}}}Override", PartName="/" + name, ContentType=COMMENTS_TYPE)
        changed[rels_name] = rels
        changed["[Content_Types].xml"] = types

    for para, body in notes:
        cid = next(ids)
        comment = _el("comment", id=cid, author=author, date=date)
        for n, line in enumerate(body.replace("\r", "").split("\n")):
            p = etree.SubElement(comment, W + "p")
            if n == 0:
                etree.SubElement(etree.SubElement(p, W + "r"), W + "annotationRef")
            etree.SubElement(p, W + "r").append(_text("t", line))
        comments.append(comment)
        ppr = para.el.find(W + "pPr")
        para.el.insert(0 if ppr is None else 1, _el("commentRangeStart", id=cid))
        para.el.append(_el("commentRangeEnd", id=cid))
        ref = etree.SubElement(para.el, W + "r")
        ref.append(_el("commentReference", id=cid))
    changed[name] = comments


# ---- 저장 -------------------------------------------------------------------


def _save(pkg: Package, dst, changed: dict[str, etree._Element]):
    files = dict(pkg.files)
    files.update({name: _xml_bytes(root) for name, root in changed.items()})
    dst = Path(dst)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                z.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _not_same(src, dst):
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise DocxWriteError("원본 파일 위에는 쓰지 않습니다. 다른 이름을 정해 주세요")


def write_tracked(src, dst, doc: Document, edits, notes=(), author="아차차(학생 승인)", when=None) -> None:
    """src를 바탕으로 변경 내용 추적이 켜진 dst를 만든다. src는 바꾸지 않는다."""
    _not_same(src, dst)
    pkg = Package(src)
    s = scan(pkg)
    paras = {p.id: p for p in s.paras}
    problems = []

    by_block: dict[str, list[Edit]] = {}
    for e in sorted(edits, key=lambda e: (e.block_id, e.start, e.end)):
        reason = _check(e, doc, paras.get(e.block_id))
        if reason:
            problems.append(f"{e.block_id} '{e.old}' → '{e.new}': {reason}")
        elif e.old != e.new:
            group = by_block.setdefault(e.block_id, [])
            last = group[-1] if group else None
            if last and (e.start < last.end or (e.start, e.end) == (last.start, last.end)):
                problems.append(f"{e.block_id} '{e.old}' → '{e.new}': 다른 수정과 겹칩니다")
            else:
                group.append(e)

    noted = []
    for block_id, body in notes:
        para = paras.get(block_id)
        at, label = _anchor(para, pkg, s, paras) if para else (None, "")
        if doc.get(block_id) is None or at is None:
            problems.append(f"{block_id} 메모: 원고에 없는 자리입니다")
        elif not body.strip() or ILLEGAL.search(body.replace("\r", "")):
            problems.append(f"{block_id} 메모: 글이 비었거나 제어 문자가 있습니다")
        else:
            noted.append((at, label + body))
    if problems:
        raise DocxWriteError("\n".join(problems))

    used = [0]
    for name in pkg.text_parts() + pkg.related("comments"):
        used += [int(v) for v in pkg.xml(name).xpath("//@w:id", namespaces={"w": W[1:-1]}) if v.lstrip("-").isdigit()]
    date = (when or datetime.now()).strftime("%Y-%m-%dT%H:%M:%SZ")  # 워드처럼 현지 시각
    meta = (itertools.count(max(used) + 1), author, date)

    for block_id, group in by_block.items():
        reason = _apply(paras[block_id], group, meta)
        if reason:  # 메모리에서만 바꿨으므로 여기서 멈추면 파일은 생기지 않는다
            raise DocxWriteError(f"{block_id}: {reason}")

    touched = [paras[b] for b in by_block] + [p for p, _ in noted]
    roots = {p.el.getroottree().getroot() for p in touched}
    changed = {name: pkg.xml(name) for name in pkg.text_parts() if pkg.xml(name) in roots}
    if noted:
        _add_notes(pkg, noted, meta, changed)
    _save(pkg, dst, changed)


def _resolve(src, dst, remove: str, unwrap: str) -> None:
    _not_same(src, dst)
    pkg = Package(src)
    changed = {}
    for name in pkg.text_parts():
        root = pkg.xml(name)
        marks = [e for e in root.iter(W + "ins", W + "del") if e.getparent().tag not in (W + "rPr", W + "trPr")]
        for e in marks:
            if e.tag == W + remove:
                e.getparent().remove(e)
            elif e.tag == W + unwrap:
                for child in list(e):
                    e.addprevious(child)
                e.getparent().remove(e)
        if marks:
            for t in list(root.iter(W + "delText")):
                t.tag = W + "t"
            changed[name] = root
    _save(pkg, dst, changed)


def accept_all(src, dst) -> None:
    """우리가 만든 변경을 모두 수락한다."""
    _resolve(src, dst, remove="del", unwrap="ins")


def reject_all(src, dst) -> None:
    """우리가 만든 변경을 모두 거부한다."""
    _resolve(src, dst, remove="ins", unwrap="del")
