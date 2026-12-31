"""공개 실제 원고의 읽기·변경 추적을 모델 없이 측정한다. 반드시 Python -I로 실행."""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import groupby
from pathlib import Path
from time import monotonic
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    if not sys.flags.isolated:
        raise SystemExit("python -I로 실행하세요.")
    sys.path.insert(0, str(ROOT))

from lxml import etree

from doejipi.docx_read import MAX_UNZIPPED, M, W, DocxReadError, Package, TrackedChangesError, parse_xml, read_docx, scan
from doejipi.docx_write import DocxWriteError, accept_all, reject_all, write_tracked
from doejipi.pipeline import place
from doejipi.schema import Edit

TOKENS = re.compile(r"[^\W_]+", re.UNICODE)
WORD = re.compile(r"[가-힣]{2,}|[A-Za-zÀ-ÿ]{3,}|\d+(?:[.,]\d+)*")
REV = {W + "ins", W + "del"}
LO_SETTINGS = '''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>'''


def dump(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def external(path):
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(ROOT):
        raise ValueError("실제 자료와 출력은 저장소 밖에 두세요.")
    return resolved


def files(folder, only=(), *, feedback=False):
    folder = external(folder)
    rows = {p.name: p / "원고.docx" for p in sorted(folder.iterdir()) if p.is_dir() and p.name.isdecimal()
            and (not feedback or (p / "피드백.txt").is_file())}
    selected = {key for key in rows if not only or key in only}
    if set(only) - selected or not selected:
        raise ValueError(f"원고 폴더를 찾을 수 없습니다: {set(only) - selected or folder}")
    for key in sorted(selected):
        if not rows[key].resolve().is_relative_to(folder):
            raise ValueError(f"원고 경로가 입력 폴더 밖을 가리킵니다: {key}")
    return {key: rows[key] for key in sorted(selected)}


def output_folder(path, inputs):
    out = external(path)
    if out.is_relative_to(inputs.resolve()) or inputs.resolve().is_relative_to(out):
        raise ValueError("출력은 원고 폴더와 겹치지 않는 새 폴더여야 합니다.")
    out.mkdir(parents=True, exist_ok=True)
    mark = out / ".실행"
    mark.touch(exist_ok=False)
    if any(p != mark for p in out.iterdir()):
        mark.unlink()
        raise ValueError("출력에는 비어 있는 폴더를 지정하세요.")
    return out


def zip_parts(src):
    """ZIP CRC와 모든 OOXML XML/관계를 검증. 비교용 바이트는 풀어 쓰지 않는다."""
    with ZipFile(src) as z:
        infos = z.infolist()
        if sum(x.file_size for x in infos) > MAX_UNZIPPED:
            raise ValueError("압축 해제 상한을 넘었습니다")
        if len({x.filename for x in infos}) != len(infos):
            raise ValueError("ZIP에 중복된 부품 이름이 있습니다")
        parts = {x.filename: z.read(x) for x in infos}  # 읽을 때 CRC 확인
    roots = {n: parse_xml(b) for n, b in parts.items() if n.lower().endswith((".xml", ".rels"))}
    if any("vbaproject" in n.lower() or "vbadata" in n.lower() for n in parts):
        raise ValueError("매크로 부품이 있어 LibreOffice로 열지 않습니다")
    return parts, roots


def convert(src, folder, spec, extension, *, input_filter=None):
    """한 사용자 내 headless 변환을 직렬화하고 비어 있는 격리 프로필을 쓴다."""
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / f"{src.stem}.{extension}"
    if dst.exists():
        raise FileExistsError(dst)
    lock_path = Path.home() / ".cache" / "doejipi-real-lo.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        profile = Path(tmp) / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(LO_SETTINGS, encoding="utf-8")
        args = ["soffice", f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore"]
        if input_filter:
            args.append(f"--infilter={input_filter}")
        p = subprocess.run([*args, "--convert-to", spec, "--outdir", str(folder.resolve()), str(src.resolve())],
                           cwd=ROOT, check=False, capture_output=True, text=True, errors="replace", timeout=120)
        if p.returncode or not dst.is_file() or not dst.stat().st_size:
            raise ValueError(f"LibreOffice: {p.returncode}, {(p.stderr + p.stdout).strip()}")
    return dst


def pages(src, folder):
    pdf = convert(src, folder, "pdf:writer_pdf_Export", "pdf")
    info = subprocess.run(["pdfinfo", str(pdf)], cwd=ROOT, check=True, capture_output=True, text=True, timeout=30)
    page_count = re.search(r"^Pages:\s+(\d+)", info.stdout, re.M)
    if not page_count:
        raise ValueError("pdfinfo 출력에서 PDF 쪽 수를 찾지 못했습니다")
    return int(page_count[1])


def tokens(text):
    return Counter(TOKENS.findall(unicodedata.normalize("NFKC", text).casefold()))


def missing_text(doc, txt, pkg):
    """TXT 토큰 다중집합 기준. 순서 차이는 무시하되 반복량·텍스트 필터 한계는 드러낸다."""
    reference = tokens(txt)
    product = tokens("\n".join(f"{b.number} {b.text}" if b.number and b.kind != "footnote" else b.text for b in doc.blocks))
    gap = reference - product
    categories = defaultdict(Counter)
    for name in pkg.text_parts():
        root = pkg.xml(name)
        for category, nodes, tag in (
            ("textbox", (p for box in root.iter(W + "txbxContent") for p in box.iter(W + "p")), W + "t"),
            ("equation", root.iter(M + "oMath"), M + "t"),
            ("drawing", root.iter(W + "drawing", W + "pict"), "{http://schemas.openxmlformats.org/drawingml/2006/main}t"),
            ("header_footer", root.iter(W + "p") if root.tag in (W + "hdr", W + "ftr") else [], W + "t"),
        ):
            for node in nodes:
                categories[category].update(tokens("".join(x.text or "" for x in node.iter(tag))))
    classified = {}
    remaining = gap.copy()
    for category, words in categories.items():
        overlap = remaining & words
        remaining -= overlap
        if words:
            classified[category] = {"xml_tokens": words.total(), "in_lo_txt": (words & reference).total(),
                                    "matched_gap": overlap.total(), "examples": words.most_common(6)}
    return {"lo_tokens": reference.total(), "product_tokens": product.total(), "missing_tokens": gap.total(),
            "missing_ratio": gap.total() / reference.total() if reference else None,
            "category_candidates": classified, "unattributed_examples": remaining.most_common(18)}


def candidates(doc, scanner, limit=12):
    """원고에 있는 서로 다른 자리·특징을 우선. 필드/경계/각주 거절도 일부러 시도한다."""
    found = {}
    pool = defaultdict(list)
    for p in scanner.paras:
        b = doc.get(p.id)
        if b is None:
            continue
        for match in WORD.finditer(b.text):
            a, z = match.span()
            old = match[0]
            if (not b.editable and p.part not in {"footnote", "endnote"}) or any(i in p.hidden for i in range(a, z)):
                continue
            new = old[:-1] + ("항" if re.match(r"[가-힣]", old) else str((int(old[-1]) + 1) % 10) if old[-1].isascii() and old[-1].isdigit() else "x")
            if new == old:
                new = old[:-1] + ("목" if old[-1] == "항" else "y")
            atoms = p.atoms[a:z]
            scopes = [s.kind for atom in atoms for s in atom.scope]
            link_near = scopes or [s.kind for atom in p.atoms[max(0, a - 3):z + 3] for s in atom.scope]
            bold = any((v := atom.run.find(f"{W}rPr/{W}b")) is not None and v.get(W + "val") not in ("0", "false", "off") for atom in atoms)
            features = [
                "각주·미주" if not b.editable else None, "필드" if "field" in scopes else None,
                "링크 경계" if "link" in scopes and any("link" not in [s.kind for s in x.scope] for x in atoms) else None,
                "링크 주변" if "link" in link_near else None, "개체 경계" if any(a < x < z for x in p.barriers) else None,
                "표 칸" if b.table else "본문", "굵은 글" if bold else None,
                "여러 런" if len({t.run for t in atoms}) > 1 else None,
                "문단 처음" if not b.text[:a].strip() else None, "문단 끝" if not b.text[z:].strip(" .!?;:)]\n\t") else None,
                "숫자" if old[0].isdigit() else "한글" if re.match(r"[가-힣]", old) else "영문",
            ]
            edit = Edit(b.id, a, z, old, new)
            for f in filter(None, features):
                pool[f].append((f, edit, p))
    order = ("각주·미주", "필드", "링크 경계", "개체 경계", "여러 런", "굵은 글", "링크 주변", "표 칸", "문단 처음", "문단 끝", "숫자", "한글", "영문", "본문")
    def pick(candidates):
        for f, e, p in candidates:
            if p.id not in found:
                found[p.id] = (f, e, p)
                break
    for f in order:
        if len(found) < limit:
            pick(pool[f])
    for item in pool["본문"] + pool["표 칸"]:
        if len(found) == limit:
            break
        pick([item])
    return list(found.values())


def xml_text_parts(roots, names, *, excluded=False):
    """글상자/수식 등 비편집 글은 별도 검증. 모든 문서 이야기를 부품별로 유지한다."""
    def inside(n):
        return any(a.tag in {W + "txbxContent", W + "drawing", W + "pict", M + "oMath"} for a in n.iterancestors())
    def lines(root):
        tags = (W + "t", M + "t", "{http://schemas.openxmlformats.org/drawingml/2006/main}t")
        if excluded:
            return [n.text or "" for n in root.iter(*tags) if inside(n)]
        return ["".join(n.text or "" for n in p.iter(W + "t") if next(n.iterancestors(W + "p"), None) is p)
                for p in root.iter(W + "p")]
    return {name: lines(roots[name]) for name in names if name in roots}


def snap(doc):
    return {b.id: b.text for b in doc.blocks}


def expected_blocks(doc, edits):
    want = snap(doc)
    for bid, group in groupby(sorted(edits, key=lambda e: (e.block_id, e.start), reverse=True), key=lambda e: e.block_id):
        stop = len(want[bid])
        for e in group:
            if not 0 <= e.start <= e.end <= stop or want[bid][e.start:e.end] != e.old:
                raise ValueError(f"기대 수정 좌표/겹침: {bid} {e.start}:{e.end}")
            want[bid] = want[bid][:e.start] + e.new + want[bid][e.end:]
            stop = e.start
    return {b: t for b, t in want.items() if t.strip()}


def write_checks(src, changed, doc, edits, folder, origin_pages, original=None, *, layout=True):
    """각 파일의 실제 OOXML, 수락·거절, LO 조판을 독립적으로 확인한다."""
    old, old_xml = original if original is not None else zip_parts(src)
    new, new_xml = zip_parts(changed)
    pkg = Package(src)
    source_paras = {p.id: p for p in scan(pkg).paras}
    allowed_add = {n for n in new.keys() - old.keys() if re.fullmatch(r"word/comments\d*\.xml", n)}
    delta = {"removed": sorted(old.keys() - new.keys()), "added": sorted(new.keys() - old.keys()),
             "other_bytes_changed": sorted(n for n in old.keys() & new.keys() if old[n] != new[n]
                and n not in {pkg.main, *pkg.related("comments"), "[Content_Types].xml", pkg.rels_name(pkg.main)})}
    protected = {"styles": pkg.related("styles"), "numbering": pkg.related("numbering"),
                 "notes": pkg.related("footnotes") + pkg.related("endnotes"),
                 "media": [n for n in old if "/media/" in n], "relationships": [n for n in old if n.endswith(".rels")]}
    part_counts = {k: {"original": len(v), "revised_existing": sum(n in new for n in v)} for k, v in protected.items()}
    before_rels, after_rels = {}, {}
    for name in protected["relationships"]:
        before_rels[name] = Counter(tuple(sorted(x.attrib.items())) for x in old_xml[name])
        if name in new_xml:
            after_rels[name] = Counter(tuple(sorted(x.attrib.items())) for x in new_xml[name])
    protections_ok = not (delta["removed"] or set(delta["added"]) - allowed_add or delta["other_bytes_changed"]) and all(
        links <= after_rels.get(n, Counter()) for n, links in before_rels.items())
    wanted = Counter()
    for e in edits:
        if e.new:
            wanted["ins"] += 1
        p = source_paras[e.block_id]
        wanted["del"] += sum(1 for _ in groupby(p.atoms[e.start:e.end], key=lambda atom: atom.run))
    actual = Counter(node.tag.removeprefix(W) for root in new_xml.values() for node in root.iter(*REV))
    revision_ids = [n.get(W + "id") for root in new_xml.values() for n in root.iter(*REV)]
    yes, no = folder / "모두수락.docx", folder / "모두거절.docx"
    accept_all(changed, yes)
    reject_all(changed, no)
    yes_txt, no_txt = snap(read_docx(yes)), snap(read_docx(no))
    expect_txt, orig_txt = expected_blocks(doc, edits), snap(doc)
    _, yes_xml = zip_parts(yes)
    _, no_xml = zip_parts(no)
    baseline = xml_text_parts(old_xml, pkg.text_parts())
    immutable = xml_text_parts(old_xml, pkg.text_parts(), excluded=True)
    diffs = lambda left, right: [{"block": b, "expected": left.get(b), "actual": right.get(b)}
                                 for b in sorted(left.keys() | right.keys()) if left.get(b) != right.get(b)]
    ret = {"xml_zip": True, "rejected_text": no_txt == orig_txt and xml_text_parts(no_xml, pkg.text_parts()) == baseline,
           "accepted_text": yes_txt == expect_txt and xml_text_parts(yes_xml, pkg.text_parts(), excluded=True) == immutable,
           "reject_diffs": diffs(orig_txt, no_txt), "accept_diffs": diffs(expect_txt, yes_txt),
           "parts_ok": protections_ok, "part_counts": part_counts, "part_delta": delta,
           "revisions_ok": actual == wanted and None not in revision_ids and len(set(revision_ids)) == len(revision_ids),
           "revisions": {"actual": dict(actual), "expected": dict(wanted)}, "pages": None, "page_ok": None}
    if not layout:
        return ret
    try:
        ret["pages"] = pages(changed, folder)
        if origin_pages is not None:
            ret["page_ok"] = abs(ret["pages"] - origin_pages) <= 1
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        ret.update(page_ok=False, layout_error=str(e))
    if ret["page_ok"] is False and ret["pages"] is not None:
        # 같은 파일에서 추적 표시만 해소한 경우의 조판을 별도로 남긴다.
        ret["resolved_pages"] = {}
        for label, src in (("accepted", yes), ("rejected", no)):
            try:
                ret["resolved_pages"][label] = pages(src, folder)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                ret["resolved_pages"][label] = error(e)
    return ret


def error(exc):
    return {"type": type(exc).__name__, "message": str(exc)}


def measure(key, src, folder):
    folder.mkdir()
    row = {"id": key, "source": str(src), "status": "미측정", "pages": None, "failures": [], "probes": []}
    begin = monotonic()
    try:
        doc = read_docx(src)
    except DocxReadError as e:
        doc = None
        row.update(status="추적 변경 거절" if isinstance(e, TrackedChangesError) else "읽기 거절", read_error=error(e))
    finally:
        row["read_seconds"] = monotonic() - begin
    try:
        original = zip_parts(src)
        pkg = Package(src)
    except (OSError, ValueError, RuntimeError, BadZipFile) as e:
        row["failures"].append({"check": "원본 ZIP/XML", **error(e)})
        return row
    try:
        row["pages"] = pages(src, folder)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        row["failures"].append({"check": "원본 PDF 조판", **error(e)})
    if doc is None:
        return row
    scanner = scan(pkg)
    row.update(status="읽음", counts={"paragraphs": sum(b.editable and not b.table for b in doc.blocks),
               "tables": scanner.tables, "cells": len({(b.table, b.row, b.col) for b in doc.blocks if b.table}),
               "footnotes": len({p.id.rsplit("p", 1)[0] for p in scanner.paras if p.part == "footnote"}),
               "endnotes": len({p.id.rsplit("p", 1)[0] for p in scanner.paras if p.part == "endnote"}),
               "comments": len(doc.comments), "characters": sum(len(b.text) for b in doc.blocks)},
               unread=dict(Counter(x.kind for x in doc.unread)), unread_at=[asdict(x) for x in doc.unread])
    try:
        txt = convert(src, folder, "txt:Text (encoded):UTF8", "txt")
        row["coverage"] = missing_text(doc, txt.read_text(encoding="utf-8-sig"), pkg)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        row["failures"].append({"check": "LO TXT 대조", **error(e)})
    (folder / "블록.txt").write_text("\n\n".join(f"[{b.id}] {b.text}" for b in doc.blocks), encoding="utf-8")
    row["structure"] = dict(Counter(etree.QName(n).localname for root in original[1].values() for n in
                                   root.iter(*(W + x for x in ("bookmarkStart", "fldChar", "fldSimple", "sectPr", "drawing", "pict", "txbxContent")), M + "oMath")))
    ok, evidence = [], {}
    for category, edit, para in candidates(doc, scanner):
        bid = edit.block_id
        item = {"category": category, "edit": asdict(edit), "place": place(doc, bid)}
        row["probes"].append(item)
        evidence[bid] = para.el
        tmp = folder / "probe.docx"
        try:
            write_tracked(src, tmp, doc, [edit])  # 승인된 수정 → 변경 추적; 부당한 거절과 의도한 방어를 분리
        except DocxWriteError as e:
            item.update(status="거절", reason=str(e), expected=category in {"각주·미주", "필드", "링크 경계", "개체 경계"})
            item["xml"] = save_xml(folder, bid, para.el)
        else:
            item["status"] = "작성"
            ok.append(edit)
        finally:
            tmp.unlink(missing_ok=True)
    if not ok:
        row["failures"].append({"check": "쓰기", "message": "쓸 수 있었던 표본 없음"})
        return row
    changed = folder / "변경추적.docx"
    began = monotonic()
    try:
        write_tracked(src, changed, doc, ok)
        row["write_seconds"] = monotonic() - began
        row["write"] = result = write_checks(src, changed, doc, ok, folder, row["pages"], original)
        for k in ("rejected_text", "accepted_text", "parts_ok", "revisions_ok", "page_ok"):
            if result[k] is False:
                affected = {d["block"] for d in result["accept_diffs"] + result["reject_diffs"]} or {e.block_id for e in ok}
                row["failures"].append({"check": k, "xml": [save_xml(folder, b, evidence[b]) for b in sorted(affected & evidence.keys())]})
    except (OSError, ValueError, RuntimeError, BadZipFile, subprocess.SubprocessError) as e:
        row["failures"].append({"check": "일괄 쓰기/재열기", **error(e),
            "xml": [save_xml(folder, edit.block_id, evidence[edit.block_id]) for edit in ok]})
    return row


def save_xml(folder, bid, element):
    path = folder / f"{bid}.xml"
    path.write_bytes(etree.tostring(element, encoding="utf-8", pretty_print=True))
    return str(path)


def report(out, rows):
    dump(out / "결과_무료.json", rows)
    lines = ["# 실제 원고: 무과금 읽기·쓰기", "",
        "| 번호 | 읽기(초) | PDF 쪽 원→수정 | 문단/표/각주/메모 | 글자 | Unread | LO TXT 미대응 토큰 | 시도/작성 | 거절 복원/수락/부품/추적/쪽 |",
        "|---|---|---|---|---|---|---|---|---|"]
    def mark(v):
        return "✓" if v else "✗" if v is False else "–"
    for r in rows:
        s, w, cov = r.get("counts", {}), r.get("write", {}), r.get("coverage", {})
        ratio = f"{cov['missing_ratio']:.2%} ({cov['missing_tokens']}/{cov['lo_tokens']})" if cov.get("missing_ratio") is not None else "–"
        lines.append(f"| {r['id']} | {r['status']} {r.get('read_seconds', 0):.3f} | {r['pages'] or '–'}→{w.get('pages') or '–'} | "
            f"{'/'.join(str(s.get(x, '–')) for x in ('paragraphs','tables','footnotes','comments'))} | {s.get('characters', '–')} | "
            f"{r.get('unread', '–')} | {ratio} | {len(r['probes'])}/{sum(p['status'] == '작성' for p in r['probes'])} | "
            f"{'/'.join(mark(w.get(k)) for k in ('rejected_text','accepted_text','parts_ok','revisions_ok','page_ok'))} |")
    lines += ["", "미대응은 NFKC·대소문자 정규화한 LO TXT 토큰의 다중집합 차이입니다. 줄 분할, 자동 번호, 반복 머리글, LO TXT 자체가 내지 않는 수식·도형 등 때문에 원본 전체 누락률과 같지 않습니다. XML 후보 귀속은 JSON에 있습니다.", "", "## 개별 실패와 의도된 거절"]
    for row in rows:
        if err := row.get("read_error"):
            lines.append(f"- {row['id']} 읽기: {err['message']}")
        for f in row["failures"]:
            lines.append(f"- {row['id']} 실패: {f}")
        for p in row["probes"]:
            if p["status"] == "거절":
                e = p["edit"]
                lines.append(f"- {row['id']} {e['block_id']} {p['place']} ({p['category']}) {e['old']!r} → {e['new']!r}: {p['reason']} (`{p['xml']}`)")
    (out / "결과_무료.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args()
    try:
        docs = files(args.folder, args.only)
        out = output_folder(args.out, args.folder)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    rows = []
    for key, src in docs.items():
        try:
            row = measure(key, src, out / key)
        except Exception as e:
            row = {"id": key, "source": str(src), "status": "시험 오류", "pages": None, "probes": [], "failures": [error(e)]}
        rows.append(row)
        report(out, rows)
        print(f"{key} {row['status']} · 검사 실패 {len(row['failures'])}", flush=True)


if __name__ == "__main__":
    main()
