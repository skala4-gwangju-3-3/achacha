import base64
import io
import shutil
import subprocess
import zipfile
from datetime import datetime

import pytest
from docx import Document as Docx
from lxml import etree

from doejipi.docx_read import (
    DocxReadError,
    Package,
    TrackedChangesError,
    W,
    format_number,
    read_docx,
    scan,
)
from doejipi.docx_write import DocxWriteError, accept_all, reject_all, write_tracked
from doejipi.schema import Edit

NS = " ".join(
    f'xmlns:{k}="{v}"'
    for k, v in {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        "v": "urn:schemas-microsoft-com:vml",
    }.items()
)
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def r(text, rpr=""):
    return f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def p(*inner):
    return "<w:p>" + "".join(inner) + "</w:p>"


def fld(kind):
    return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'


def field(code, result):
    return fld("begin") + f"<w:r><w:instrText> {code} </w:instrText></w:r>" + fld("separate") + result + fld("end")


def link(text):
    line = '<w:u w:val="single"/>'  # 파이썬 3.11은 f-문자열 안에 역슬래시를 받지 않는다
    return f'<w:hyperlink w:anchor="x">{r(text, line)}</w:hyperlink>'


def frag(d, xml):
    for el in etree.fromstring(f"<x {NS}>{xml}</x>"):
        d.element.body.sectPr.addprevious(el)


def make(tmp_path, xml="", build=None, name="src.docx"):
    d = Docx()
    if xml:
        frag(d, xml)
    if build:
        build(d)
    path = tmp_path / name
    d.save(path)
    return path


def add_part(path, name, root, rel, content_type):
    """python-docx가 만들지 않는 부분(각주 등)을 압축 파일에 끼워 넣는다."""
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files[f"word/{name}"] = f"<w:{root[0]} {NS}>{root[1]}</w:{root[0]}>".encode()
    files["word/_rels/document.xml.rels"] = files["word/_rels/document.xml.rels"].replace(
        b"</Relationships>",
        f'<Relationship Id="rId9{rel}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        f'relationships/{rel}" Target="{name}"/></Relationships>'.encode(),
    )
    files["[Content_Types].xml"] = files["[Content_Types].xml"].replace(
        b"</Types>",
        f'<Override PartName="/word/{name}" ContentType="application/vnd.openxmlformats-officedocument.'
        f'wordprocessingml.{content_type}+xml"/></Types>'.encode(),
    )
    with zipfile.ZipFile(path, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)


def look(path):
    """모든 문단의 글자와 서식."""
    out = {}
    for para in scan(Package(path)).paras:
        cells = []
        for c, a in zip(para.chars, para.atoms):
            rpr = a.run.find(W + "rPr")
            fmt = () if rpr is None else tuple((e.tag, tuple(e.attrib.items()) if e.tag != W + "rPrChange" else ()) for e in rpr.iter())  # 기록 번호는 쪼갤 때 새로 준다
            cells.append((c, fmt))
        out[para.id] = cells
    return out


def bold(cells):
    return [any(tag == W + "b" for tag, _ in fmt) for _, fmt in cells]


def texts(path):
    return {b.id: b.text for b in read_docx(path).blocks}


def edit(doc, block_id, old, new, nth=0, at=None):
    text = doc.get(block_id).text
    start = at
    if start is None:
        start = -1
        for _ in range(nth + 1):
            start = text.index(old, start + 1)
    return Edit(block_id, start, start + len(old), old, new)


def roundtrip(tmp_path, src, edits, notes=()):
    out, acc, rej = (tmp_path / n for n in ("out.docx", "acc.docx", "rej.docx"))
    write_tracked(src, out, read_docx(src), edits, notes, when=datetime(2026, 12, 25, 10, 0))
    accept_all(out, acc)
    reject_all(out, rej)
    assert look(rej) == look(src)  # 모두 거부하면 글자와 서식이 원본 그대로
    assert [(b.id, b.text, b.kind) for b in read_docx(rej).blocks] == [
        (b.id, b.text, b.kind) for b in read_docx(src).blocks
    ]
    return out, acc


def tracked_text(path, tag):
    root = Package(path).xml("word/document.xml")
    return ["".join(t.text for t in e.iter(W + "t", W + "delText")) for e in root.iter(W + tag)]


# ---- 쓰기 ------------------------------------------------------------------


def test_split_runs_number(tmp_path):
    src = make(tmp_path, p(r("1", "<w:b/>"), r("20명"), r("이다")))
    doc = read_docx(src)
    assert doc.get("p0").text == "120명이다"
    out, acc = roundtrip(tmp_path, src, [edit(doc, "p0", "120", "118")])
    assert tracked_text(out, "del") == ["1", "20"]
    assert tracked_text(out, "ins") == ["118"]
    assert texts(acc)["p0"] == "118명이다"
    assert bold(look(acc)["p0"]) == [True, True, True, False, False, False]
    with pytest.raises(TrackedChangesError):
        read_docx(out)


def test_many_edits_in_one_paragraph(tmp_path):
    src = make(tmp_path, p(r("처음 ", "<w:b/>"), r("중간 글자 "), r("마지막", "<w:i/>")))
    doc = read_docx(src)
    text = doc.get("p0").text
    edits = [
        Edit("p0", len(text), len(text), "", " 끝."),
        Edit("p0", 0, 0, "", "[앞]"),
        edit(doc, "p0", "처음", "첫"),
        edit(doc, "p0", "글자 ", ""),  # 삭제
        edit(doc, "p0", "마", "\t마\n"),
        Edit("p0", text.index("간") + 1, text.index("간") + 1, "", "쯤"),
    ]
    out, acc = roundtrip(tmp_path, src, edits)
    assert texts(acc)["p0"] == "[앞]첫 중간쯤 \t마\n지막 끝."
    cells = look(acc)["p0"]
    assert bold(cells)[:5] == [True, True, True, True, True]  # [앞]첫 + 공백
    assert [f for c, f in cells if c == "끝"][0] == [f for c, f in cells if c == "막"][0]


def test_tables_sdt_tabs_and_notes(tmp_path):
    def build(d):
        t = d.add_table(rows=3, cols=3)
        t.cell(0, 0).merge(t.cell(0, 1)).text = "가로합침"
        t.cell(0, 2).text = "셋째"
        t.cell(1, 0).merge(t.cell(2, 0)).text = "세로합침"
        t.cell(2, 2).text = "마지막 30명"
        inner = t.cell(1, 1).add_table(rows=1, cols=1)
        inner.cell(0, 0).text = "안쪽 30명"
        d.add_table(rows=1, cols=1).cell(0, 0).text = "다음 표"

    sdt = p(r("앞 "), f"<w:sdt><w:sdtContent>{r('내용 30')}</w:sdtContent></w:sdt>",
            f"<w:smartTag>{r('태그')}</w:smartTag>", "<w:r><w:tab/><w:t>탭뒤</w:t><w:br/><w:t>줄</w:t></w:r>")
    block_sdt = f"<w:sdt><w:sdtContent>{p(r('감싼 문단'))}</w:sdtContent></w:sdt>"
    src = make(tmp_path, p() + sdt + block_sdt, build)
    doc = read_docx(src)
    got = {b.id: (b.text, b.table, b.row, b.col) for b in doc.blocks}
    assert got["p1"][0] == "앞 내용 30태그\t탭뒤\n줄"  # p0은 빈 문단이라 번호만 센다
    assert got["p2"][0] == "감싼 문단"
    assert got["t1r1c1p0"] == ("가로합침", "t1", 1, 1)
    assert got["t1r1c3p0"] == ("셋째", "t1", 1, 3)
    assert got["t1r2c1p0"] == ("세로합침", "t1", 2, 1)
    assert "t1r3c1p0" not in got
    assert got["t2r1c1p0"] == ("안쪽 30명", "t2", 1, 1)
    assert got["t3r1c1p0"] == ("다음 표", "t3", 1, 1)
    assert got["t1r3c3p0"][0] == "마지막 30명"
    assert all(b.kind == "cell" for b in doc.blocks if b.table)
    edits = [
        edit(doc, "p1", "30태그\t", "28태그 "),  # sdt, smartTag, 탭에 걸친다
        edit(doc, "t2r1c1p0", "30", "28"),
        edit(doc, "t1r3c3p0", "30", "28"),
    ]
    _, acc = roundtrip(tmp_path, src, edits)
    got = texts(acc)
    assert got["p1"] == "앞 내용 28태그 탭뒤\n줄"
    assert (got["t2r1c1p0"], got["t1r3c3p0"]) == ("안쪽 28명", "마지막 28명")


def test_hyperlink_and_field_boundaries(tmp_path):
    xml = (
        p(r("주소 "), link("example"), r(" 참고"))
        + p(r("앞 "), field("REF _Ref1", r("표 3")), r(" 뒤"))
        + p(link("처음링크"))
        + p(r("끝에 "), field("REF _Ref2", r("그림 1")))
    )
    src = make(tmp_path, xml)
    doc = read_docx(src)
    assert doc.get("p1").text == "앞 표 3 뒤"  # 필드 코드는 빠진다
    out = tmp_path / "out.docx"
    for bad in (edit(doc, "p0", "소 ex", "x"), edit(doc, "p1", "3 뒤", "x")):
        with pytest.raises(DocxWriteError, match="경계"):
            write_tracked(src, out, doc, [bad])
    with pytest.raises(DocxWriteError, match="다시 계산"):  # 필드 결과 안은 고치지 않는다
        write_tracked(src, out, doc, [edit(doc, "p1", "3", "4")])
    assert not out.exists()

    end_link, end_field = len("주소 example"), len("앞 표 3")
    edits = [
        Edit("p0", end_link, end_link, "", "(접속)"),
        edit(doc, "p0", "ample", "amples"),  # 링크 안에서만
        Edit("p1", end_field, end_field, "", "-1"),
        Edit("p2", 0, 0, "", "앞:"),
        Edit("p2", 4, 4, "", ":뒤"),
        Edit("p3", 7, 7, "", " 참조"),
    ]
    out, acc = roundtrip(tmp_path, src, edits)
    assert texts(acc) == {
        "p0": "주소 examples(접속) 참고",
        "p1": "앞 표 3-1 뒤",
        "p2": "앞:처음링크:뒤",
        "p3": "끝에 그림 1 참조",
    }
    # 경계에 넣은 글자는 링크와 필드 바깥에 있다
    scopes = {
        (para.id, c): len(a.scope)
        for para in scan(Package(acc)).paras
        for c, a in zip(para.chars, para.atoms)
    }
    assert [scopes[k] for k in (("p0", "접"), ("p1", "-"), ("p2", "앞"), ("p2", "뒤"), ("p3", "조"))] == [0] * 5
    assert scopes["p0", "s"] == 1 and scopes["p1", "3"] == 1
    # 링크 뒤에 붙인 글자는 앞 글자의 서식을 따르고, 링크 앞 글자는 첫 글자의 서식을 따른다
    cells = dict(look(acc)["p2"])
    assert cells["뒤"] == cells["크"]


def test_refused_edits_make_no_file(tmp_path):
    ref = '<w:r><w:footnoteReference w:id="2"/></w:r>'
    src = make(tmp_path, p(r("참여자 120"), ref, r("명이다")), lambda d: setattr(
        d.sections[0].header.paragraphs[0], "text", "머리글 2026"))
    doc = read_docx(src)
    out = tmp_path / "out.docx"
    out.write_bytes(b"old")
    cases = {
        "다릅니다": [Edit("p0", 0, 3, "없는말", "x")],
        "고치지 않습니다": [edit(doc, "hd1p0", "2026", "2027")],
        "겹칩니다": [edit(doc, "p0", "참여자", "대상"), edit(doc, "p0", "자 1", "x")],
        "사이에 두고": [edit(doc, "p0", "120명", "118명")],
        "없는 자리": [Edit("p9", 0, 0, "", "x")],
        "벗어납니다": [Edit("p0", -1, -1, "120", "118")],
        "제어 문자": [edit(doc, "p0", "120", "1\x0018")],
    }
    for reason, edits in cases.items():
        good = edit(doc, "p0", "이다", "였다")
        with pytest.raises(DocxWriteError, match=reason):
            write_tracked(src, out, doc, [good, *edits])
    with pytest.raises(DocxWriteError, match="메모"):
        write_tracked(src, out, doc, [], [("p9", "없는 자리")])
    with pytest.raises(DocxWriteError, match="원본"):
        write_tracked(src, src, doc, [])
    assert out.read_bytes() == b"old"
    assert sorted(x.name for x in tmp_path.iterdir()) == ["out.docx", "src.docx"]


def test_other_parts_are_byte_identical(tmp_path):
    src = make(tmp_path, p(r("값 120")), lambda d: d.add_picture(io.BytesIO(PNG)))
    before = src.read_bytes()
    doc = read_docx(src)
    out = tmp_path / "out.docx"
    write_tracked(src, out, doc, [edit(doc, "p0", "120", "118")])
    assert src.read_bytes() == before
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        assert a.namelist() == b.namelist()
        assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["word/document.xml"]
    noted = tmp_path / "noted.docx"
    write_tracked(src, noted, doc, [], [("p0", "확인해 주세요")])
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(noted) as b:
        assert set(b.namelist()) - set(a.namelist()) == {"word/comments.xml"}
        assert {n for n in a.namelist() if a.read(n) != b.read(n)} == {
            "word/document.xml",
            "word/_rels/document.xml.rels",
            "[Content_Types].xml",
        }


# ---- 메모 ------------------------------------------------------------------


def test_read_and_add_comments(tmp_path):
    def build(d):
        para = d.add_paragraph()
        para.add_run("대상은 ")
        d.add_comment(para.add_run("120명"), "인원을 확인하세요", author="교수")
        para.add_run("이다")

    cross = (
        p(r("첫 문단 "), '<w:commentRangeStart w:id="7"/>', r("여기부터"))
        + p(r("여기까지"), '<w:commentRangeEnd w:id="7"/><w:r><w:commentReference w:id="7"/></w:r>')
    )
    src = make(tmp_path, cross, build)
    with zipfile.ZipFile(src) as z:
        part = etree.fromstring(z.read("word/comments.xml"))
    extra = etree.fromstring(f'<w:comment {NS} w:id="7" w:author="교수">{p(r("두 문단 메모"))}</w:comment>')
    part.append(extra)
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["word/comments.xml"] = etree.tostring(part)
    with zipfile.ZipFile(src, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)

    doc = read_docx(src)
    got = {c.text: (c.author, c.block_id, c.start, c.end) for c in doc.comments}
    assert got["인원을 확인하세요"] == ("교수", "p2", 4, 8)
    assert got["두 문단 메모"] == ("교수", "p0", 5, 9)

    out, acc = roundtrip(tmp_path, src, [edit(doc, "p2", "120", "118")],
                         [("p2", "118명으로 고쳤습니다.\n확인 부탁드립니다."), ("p2", "둘째 메모")])
    after = read_docx(acc)
    ids = [c.id for c in after.comments]
    assert len(ids) == len(set(ids)) == 4
    new = {c.text: (c.author, c.block_id, c.start, c.end) for c in after.comments}
    assert new["118명으로 고쳤습니다.\n확인 부탁드립니다."] == ("아차차(학생 승인)", "p2", 0, len("대상은 118명이다"))
    assert new["인원을 확인하세요"][1] == "p2"
    root = Package(out).xml("word/document.xml")
    used = [e.get(W + "id") for e in root.iter(W + "ins", W + "del")]
    assert not set(used) & set(ids)


def test_first_comment_in_document(tmp_path):
    src = make(tmp_path, p(r("본문")))
    out = tmp_path / "out.docx"
    write_tracked(src, out, read_docx(src), [], [("p0", "메모")])
    assert [(c.text, c.block_id, c.start, c.end) for c in read_docx(out).comments] == [("메모", "p0", 0, 2)]
    assert len(list(Docx(out).comments)) == 1  # python-docx도 읽는다


# ---- 읽기 ------------------------------------------------------------------


def test_headings_sections_captions(tmp_path):
    def build(d):
        d.add_heading("논문 제목", 0)
        for line in [
            "국문초록", "요약 글이다.", "Ⅰ. 서론", "1. 연구의 필요성", "1. 연구 대상은 대학생으로 한다.",
            "2. 설문지는 온라인으로 배포하여 회수하였으며 불성실 응답을 제외하였다", "Ⅱ. 방법", "2.1 연구 방법",
            "3. 5 이상이다.", "표 1. 일반적 특성", "<표 2>", "[그림 2] 연구모형", "표 1에서 보듯이 차이가 있었다.",
            "목차 줄\t3", "참고문헌",
        ]:
            d.add_paragraph(line)
        d.add_heading("스타일 제목", 2)
        d.add_paragraph("그림설명", style="Caption")
        para = d.add_paragraph("개요 수준 제목이다")
        para._p.get_or_add_pPr().append(etree.fromstring(f'<w:outlineLvl {NS} w:val="0"/>'))

    doc = read_docx(make(tmp_path, build=build))
    by = {b.text: b for b in doc.blocks}
    headings = [b.text for b in doc.blocks if b.kind == "heading"]
    assert headings == [
        "논문 제목", "국문초록", "Ⅰ. 서론", "1. 연구의 필요성", "Ⅱ. 방법", "2.1 연구 방법",
        "참고문헌", "스타일 제목", "개요 수준 제목이다",
    ]
    assert [b.text for b in doc.blocks if b.kind == "caption"] == [
        "표 1. 일반적 특성", "<표 2>", "[그림 2] 연구모형", "그림설명",
    ]
    assert by["요약 글이다."].section == ("논문 제목", "국문초록")
    assert by["1. 연구 대상은 대학생으로 한다."].section == ("논문 제목", "Ⅰ. 서론", "1. 연구의 필요성")
    assert by["표 1. 일반적 특성"].section == ("논문 제목", "Ⅱ. 방법", "2.1 연구 방법")


def test_footnotes_headers_and_unread(tmp_path):
    textbox = "<w:txbxContent>" + p(r("글상자 안")) + "</w:txbxContent>"
    box = (
        '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline>'
        '<wp:extent cx="914400" cy="457200"/><wp:docPr id="99" name="tb"/><a:graphic>'
        '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp>'
        '<wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="457200"/></a:xfrm>'
        f'<a:prstGeom prst="rect"/></wps:spPr><wps:txbx>{textbox}</wps:txbx><wps:bodyPr/></wps:wsp>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice><mc:Fallback><w:pict>"
        f'<v:shape style="width:72pt;height:36pt"><v:textbox>{textbox}</v:textbox></v:shape>'
        "</w:pict></mc:Fallback></mc:AlternateContent></w:r>"
    )
    math = "<m:oMath><m:r><m:t>x=1</m:t></m:r></m:oMath>"
    fallback = (
        '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:sym w:font="x" w:char="0041"/></mc:Choice>'
        "<mc:Fallback><w:t>B</w:t></mc:Fallback></mc:AlternateContent></w:r>"
    )

    def build(d):
        d.add_picture(io.BytesIO(PNG))
        d.sections[0].header.paragraphs[0].text = "머리글"
        d.sections[0].footer.paragraphs[0].text = "바닥글"

    ref = '<w:r><w:footnoteReference w:id="2"/></w:r>'
    src = make(tmp_path, p(r("글상자 문단"), box) + p(r("식 "), math, r(" 끝"), ref, fallback), build)
    note = '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
    note += f'<w:footnote w:id="2">{p("<w:r><w:footnoteRef/></w:r>", r("각주 글"))}</w:footnote>'
    add_part(src, "footnotes.xml", ("footnotes", note), "footnotes", "footnotes")
    add_part(src, "endnotes.xml", ("endnotes", f'<w:endnote w:id="3">{p(r("미주 글"))}</w:endnote>'),
             "endnotes", "endnotes")

    doc = read_docx(src)
    got = {b.id: (b.text, b.kind, b.editable) for b in doc.blocks}
    assert got["p0"] == ("글상자 문단", "para", True)
    assert got["p1"] == ("식  끝B", "para", True)
    assert got["fn2p0"] == ("각주 글", "footnote", False)
    assert got["en3p0"] == ("미주 글", "footnote", False)
    assert got["hd1p0"] == ("머리글", "header", False)
    assert got["ft1p0"] == ("바닥글", "header", False)
    assert "글상자 안" not in "".join(b.text for b in doc.blocks)
    # 그림만 있는 문단(p2)은 바로 앞 Block을 가리킨다. 대체 표현(Fallback)은 두 번 세지 않는다
    assert [(u.kind, u.near) for u in doc.unread] == [("textbox", "p0"), ("equation", "p1"), ("image", "p1")]

    out, acc = roundtrip(tmp_path, src, [edit(doc, "p1", "끝", "마침"), edit(doc, "p0", "문단", "단락")],
                         [("fn2p0", "각주 확인")])
    assert texts(acc)["p1"] == "식  마침B"
    assert [u.kind for u in read_docx(acc).unread] == ["textbox", "equation", "image"]
    with pytest.raises(DocxWriteError, match="특수 문자"):
        write_tracked(src, out, doc, [edit(doc, "p1", "B", "C")])


def test_tracked_changes_are_refused(tmp_path):
    for i, tag in enumerate(("ins", "del", "moveFrom", "moveTo")):
        src = make(tmp_path, p(f'<w:{tag} w:id="1" w:author="a">{r("x")}</w:{tag}>'), name=f"{i}.docx")
        with pytest.raises(TrackedChangesError, match="메모는 그대로"):
            read_docx(src)


def test_ole_header_has_its_own_message(tmp_path):
    path = tmp_path / "암호.docx"
    path.write_bytes(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1"))
    with pytest.raises(DocxReadError) as got:
        read_docx(path)
    assert str(got.value) == "암호가 걸려 있거나 옛 워드 형식(.doc)입니다. 워드에서 암호를 풀고 .docx로 저장한 뒤 다시 올려 주세요."


def test_broken_files(tmp_path):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip")
    with pytest.raises(DocxReadError, match="워드 파일"):
        read_docx(bad)
    with pytest.raises(DocxReadError):
        read_docx(tmp_path / "none.docx")
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("hello.txt", "x")
    with pytest.raises(DocxReadError):
        read_docx(bad)

    src = make(tmp_path, p(r("본문")))
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n) for n in z.namelist()}

    def repack(**changed):
        with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as z:
            for n, data in {**files, **changed}.items():
                z.writestr(n, data)

    secret = tmp_path / "secret.txt"
    secret.write_text("비밀")
    xxe = (
        f'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY e SYSTEM "file://{secret}">]>'
        f"<w:document {NS}><w:body><w:p><w:r><w:t>&e;</w:t></w:r></w:p></w:body></w:document>"
    ).encode()
    for data in (xxe, b"<broken", "<a/>".encode()):
        repack(**{"word/document.xml": data})
        with pytest.raises(DocxReadError):
            read_docx(bad)
    repack(**{"word/media/big.bin": b"\0" * (201 * 1024 * 1024)})
    with pytest.raises(DocxReadError, match="200MB"):
        read_docx(bad)


def test_text_added_after_link_drops_link_style(tmp_path):
    blue = '<w:rStyle w:val="Hyperlink"/><w:b/>'
    styled = f'<w:hyperlink w:anchor="x">{r("링크", blue)}</w:hyperlink>'
    src = make(tmp_path, p(styled))
    _, acc = roundtrip(tmp_path, src, [Edit("p0", 2, 2, "", "뒤")])
    assert [tag.split("}")[1] for tag, _ in look(acc)["p0"][2][1]] == ["rPr", "b"]


# ---- 해결한 메모, 여러 문단에 걸친 메모, 손으로 친 목록, 서식 변경 ----------------

W14, W15 = "http://schemas.microsoft.com/office/word/2010/wordml", "http://schemas.microsoft.com/office/word/2012/wordml"


def with_threads(path, comments, extended):
    """comments: (번호, 글, 문단 번호들). extended: (마지막 문단 번호, 부모, done). 워드가 저장하는 구조 그대로다."""
    body = "".join(
        f'<w:comment w:id="{cid}" w:author="교수">' + "".join(f'<w:p w14:paraId="{pid}">{r(line)}</w:p>' for line, pid in zip(text.split("\n"), pids)) + "</w:comment>"
        for cid, text, pids in comments
    )
    rows = "".join(f'<w15:commentEx w15:paraId="{pid}"' + (f' w15:paraIdParent="{up}"' if up else "") + f' w15:done="{done}"/>' for pid, up, done in extended)
    add_part(path, "comments.xml", ("comments", body), "comments", "comments")
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["word/comments.xml"] = files["word/comments.xml"].replace(b"<w:comments ", f'<w:comments xmlns:w14="{W14}" '.encode(), 1)
    files["word/commentsExtended.xml"] = f'<w15:commentsEx xmlns:w15="{W15}">{rows}</w15:commentsEx>'.encode()
    files["word/_rels/document.xml.rels"] = files["word/_rels/document.xml.rels"].replace(
        b"</Relationships>",
        b'<Relationship Id="rId99" Type="http://schemas.microsoft.com/office/2011/relationships/commentsExtended" Target="commentsExtended.xml"/></Relationships>',
    )
    with zipfile.ZipFile(path, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)


def test_해결한_메모와_그_답글만_건너뛴다(tmp_path):
    marks = "".join(f'<w:commentRangeStart w:id="{i}"/>' for i in range(4)) + r("120명이다") + "".join(f'<w:commentRangeEnd w:id="{i}"/><w:r><w:commentReference w:id="{i}"/></w:r>' for i in range(4))
    src = make(tmp_path, p(marks))
    with_threads(
        src,
        [(0, "인원을 확인하세요\n둘째 줄", ["00000001", "00000002"]), (1, "고쳤습니다", ["00000003"]), (2, "용어를 통일하세요\n둘째 줄", ["00000004", "00000005"]), (3, "어느 용어인가요", ["00000006"])],
        [("00000002", None, 1), ("00000003", "00000002", 0), ("00000005", None, 0), ("00000006", "00000005", 0)],  # 메모마다 마지막 문단 번호만 적힌다
    )
    assert [(c.text.split("\n")[0], c.done) for c in read_docx(src).comments] == [("인원을 확인하세요", True), ("고쳤습니다", True), ("용어를 통일하세요", False), ("어느 용어인가요", False)]


def test_여러_문단에_걸친_메모의_끝을_안다(tmp_path):
    xml = p('<w:commentRangeStart w:id="7"/>', r("첫째")) + p(r("둘째")) + p(r("셋째"), '<w:commentRangeEnd w:id="7"/><w:r><w:commentReference w:id="7"/></w:r>') + p('<w:commentRangeStart w:id="8"/>', r("넷째"), '<w:commentRangeEnd w:id="8"/>')
    src = make(tmp_path, xml)
    with_threads(src, [(7, "세 문단을 지우세요", ["00000001"]), (8, "하나", ["00000002"])], [])
    assert [(c.block_id, c.start, c.end, c.until) for c in read_docx(src).comments] == [("p0", 0, 2, "p2"), ("p3", 0, 2, None)]


def test_손으로_친_번호_목록은_제목이_아니다(tmp_path):
    lines = ["1. 서론", "설문 문항은 다음과 같다.", "1. 성별", "2. 평균 3.84점", "3. 거주지를 물었다.", "본문이 이어진다.", "2. 결론", "끝이다."]
    doc = read_docx(make(tmp_path, "".join(p(r(x)) for x in lines)))
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["1. 서론", "2. 결론"]
    assert doc.get("p5").section == ("1. 서론",)


def test_서식만_바꾼_기록은_받고_글자를_지킨다(tmp_path):
    change = '<w:b/><w:rPrChange w:id="1" w:author="학생"><w:rPr/></w:rPrChange>'
    src = make(tmp_path, p('<w:pPr><w:jc w:val="center"/><w:pPrChange w:id="2" w:author="학생"><w:pPr/></w:pPrChange></w:pPr>', r("응답자 120명이다", change)))
    doc = read_docx(src)
    out, acc = roundtrip(tmp_path, src, [edit(doc, "p0", "120", "118")])
    assert texts(acc)["p0"] == "응답자 118명이다"
    root = Package(out).xml("word/document.xml")
    assert not [e for ins in root.iter(W + "ins") for e in ins.iter(W + "rPrChange")]
    ids = [e.get(W + "id") for e in root.iter() if e.tag in (W + "ins", W + "del", W + "rPrChange", W + "pPrChange")]
    assert len([e for e in root.iter(W + "rPrChange")]) == 3 and len(ids) == len(set(ids))


@pytest.mark.parametrize("tag", ["cellIns", "cellDel", "cellMerge"])
def test_표_칸을_넣거나_지운_기록은_거절한다(tmp_path, tag):
    src = make(tmp_path, f'<w:tbl><w:tr><w:tc><w:tcPr><w:{tag} w:id="1" w:author="학생"/></w:tcPr>{p(r("칸"))}</w:tc></w:tr></w:tbl>')
    with pytest.raises(TrackedChangesError):
        read_docx(src)


# ---- 자동 번호 ---------------------------------------------------------------


def lvl(i, text, fmt="decimal", start=1, more=""):
    return f'<w:lvl w:ilvl="{i}"><w:start w:val="{start}"/><w:numFmt w:val="{fmt}"/>{more}<w:lvlText w:val="{text}"/></w:lvl>'


def numbered(tmp_path, xml, abstracts, nums, styles=""):
    """numbering.xml을 통째로 바꾼 원고. abstracts: 번호 -> 수준들, nums: 번호 -> (abstract 번호, 덮어쓰기)"""
    src = make(tmp_path, xml)
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n) for n in z.namelist()}
    body = "".join(f'<w:abstractNum w:abstractNumId="{a}">{levels}</w:abstractNum>' for a, levels in abstracts.items())
    body += "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{a}"/>{over}</w:num>' for n, (a, over) in nums.items())
    files["word/numbering.xml"] = f"<w:numbering {NS}>{body}</w:numbering>".encode()
    files["word/styles.xml"] = files["word/styles.xml"].replace(b"</w:styles>", styles.encode() + b"</w:styles>")
    with zipfile.ZipFile(src, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return src


def item(text, num=None, level=None, style=None):
    ref = "" if num is None and level is None else "<w:numPr>" + (f'<w:ilvl w:val="{level}"/>' if level is not None else "") + (f'<w:numId w:val="{num}"/>' if num is not None else "") + "</w:numPr>"
    return p("<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + ref + "</w:pPr>", r(text) if text else "")


def titles(path):
    return [b.title for b in read_docx(path).blocks]


@pytest.mark.parametrize(
    "fmt, want",
    [
        ("decimal", {1: "1", 12: "12"}),
        ("ganada", {1: "가", 14: "하", 15: "가가"}),
        ("chosung", {1: "ㄱ", 14: "ㅎ"}),
        ("decimalEnclosedCircle", {1: "①", 20: "⑳", 21: "21"}),
        ("decimalEnclosedParen", {3: "⑶"}),
        ("upperRoman", {1: "I", 4: "IV", 9: "IX", 14: "XIV"}),
        ("lowerRoman", {3: "iii"}),
        ("upperLetter", {2: "B", 27: "AA"}),
        ("decimalZero", {3: "03"}),
        ("koreanDigital", {3: "삼", 10: "일영"}),
        ("koreanCounting", {3: "삼", 10: "십", 21: "이십일"}),
        ("koreanLegal", {1: "하나", 12: "열둘"}),
        ("chineseCounting", {2: "二", 11: "十一"}),
        ("chicago", {1: None}),
    ],
)
def test_번호_형식(fmt, want):
    assert {n: format_number(n, fmt) for n in want} == want


def test_스타일에_붙은_단계_번호와_제목(tmp_path):
    levels = lvl(0, "제%1장", more='<w:pStyle w:val="Heading1"/>') + lvl(1, "%1.%2", more='<w:pStyle w:val="Heading2"/>') + lvl(2, "%1.%2.%3")
    # 제목 2는 스타일에 numId만 있고 수준은 pStyle로 이어진다. 워드가 이렇게 저장한다
    styles = '<w:style w:type="paragraph" w:styleId="Mine"><w:name w:val="내 제목"/><w:basedOn w:val="Heading2"/></w:style>'
    xml = item("서론", style="Heading1") + item("연구 배경", style="Heading2") + p(r("배경 글이다.")) + item("", style="Heading2") + item("연구 목적", style="Mine")
    xml += item("번호 끈 제목", num=0, style="Heading2") + item("방법", style="Heading1") + item("연구 방법", style="Heading2") + p(r("방법 글이다."))
    src = numbered(tmp_path, xml, {1: levels}, {1: (1, "")}, styles)
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n) for n in z.namelist()}
    root = etree.fromstring(files["word/styles.xml"])
    for st in root.findall(W + "style"):
        if st.get(W + "styleId") in ("Heading1", "Heading2"):
            st.find(W + "pPr").append(etree.fromstring(f'<w:numPr {NS}><w:numId w:val="1"/></w:numPr>'))
    files["word/styles.xml"] = etree.tostring(root)
    with zipfile.ZipFile(src, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)

    doc = read_docx(src)
    # 빈 문단도 번호를 차지한다(1.2)
    assert [(b.number, b.text) for b in doc.blocks if b.kind == "heading"] == [("제1장", "서론"), ("1.1", "연구 배경"), ("1.3", "연구 목적"), ("", "번호 끈 제목"), ("제2장", "방법"), ("2.1", "연구 방법")]
    assert doc.get("p8").section == ("제2장 방법", "2.1 연구 방법")
    out, acc = roundtrip(tmp_path, src, [edit(doc, "p7", "연구", "분석")])  # 글자 위치에는 번호가 들어 있지 않다
    assert read_docx(acc).get("p7").title == "2.1 분석 방법"


def test_시작_번호와_다시_시작과_이어_세기(tmp_path):
    abstracts = {
        1: lvl(0, "%1.", "ganada") + lvl(1, "%2)") + lvl(2, "(%3)") + lvl(3, "%4", "decimalEnclosedCircle"),
        2: lvl(0, "%1.", "upperRoman", start=3) + lvl(1, "%2.", more='<w:lvlRestart w:val="0"/>') + lvl(2, "%1-%3", more="<w:isLgl/>"),
        3: lvl(0, "•", "bullet"),
        4: lvl(0, "%1장", "chicago"),
    }
    again = '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>'
    nums = {1: (1, ""), 2: (1, ""), 3: (1, again), 4: (2, ""), 5: (3, ""), 6: (4, "")}
    rows = [(1, 0, "가."), (1, 1, "1)"), (1, 2, "(1)"), (1, 3, "①"), (1, 3, "②"), (1, 1, "2)"), (1, 2, "(1)"), (2, 0, "나."), (3, 0, "가."), (3, 0, "나."),
            (4, 0, "III."), (4, 1, "1."), (4, 0, "IV."), (4, 1, "2."), (4, 2, "4-1"), (5, 0, ""), (6, 0, ""), (99, 0, "")]  # 모르는 형식은 틀린 번호 대신 비워 둔다
    src = numbered(tmp_path, "".join(item("글이다.", n, i) for n, i, _ in rows), abstracts, nums)
    assert [b.number for b in read_docx(src).blocks] == [want for *_, want in rows]


def test_번호를_자동으로_붙였어도_손으로_친_것과_같게_나눈다(tmp_path):
    abstracts = {1: lvl(0, "%1.") + lvl(1, "%1.%2"), 2: lvl(0, "표 %1."), 3: lvl(0, "%1.")}
    xml = item("연구의 필요성", 1, 0) + p(r("글이다.")) + item("연구 대상", 1, 1) + p(r("글이다.")) + item("응답자 특성", 2, 0)
    xml += item("설문을 온라인으로 배포하여 두 주 동안 모두 거두어들인 다음 불성실한 응답을 가려냈다", 3, 0) + item("성별", 3, 0) + item("연령", 3, 0)
    doc = read_docx(numbered(tmp_path, xml, abstracts, {1: (1, ""), 2: (2, ""), 3: (3, "")}))
    assert [(b.kind, b.title) for b in doc.blocks if b.kind != "para"] == [("heading", "1. 연구의 필요성"), ("heading", "1.1 연구 대상"), ("caption", "표 1. 응답자 특성")]
    assert doc.get("p3").section == ("1. 연구의 필요성", "1.1 연구 대상")


# ---- 제목, 표 제목, 차례 -------------------------------------------------------


def test_개요_수준이_있는_표_제목은_표_제목이다(tmp_path):
    level = '<w:pPr><w:outlineLvl w:val="5"/></w:pPr>'
    doc = read_docx(make(tmp_path, p('<w:pPr><w:outlineLvl w:val="0"/></w:pPr>', r("1장. 양식")) + p(level, r("표 1. 순서와 양식")) + p(r("글이다."))))
    assert [b.kind for b in doc.blocks] == ["heading", "caption", "para"]
    assert doc.get("p2").section == ("1장. 양식",)


@pytest.mark.parametrize("line", ["제 2 장 해결 방안\t#", "2.1. 목표\t #", "<표 1-1> 소제목\t 1", "표 2. 글꼴\t４", "[표 1-1] ………   10", "그림 1 심벌…3", "표 목차\tviii", "Ⅱ. 방법 . . . . . . 12", "Figure 2.1: Lion\t2 ", "1. 서론\t- 3 -"])
def test_쪽_번호로_끝나는_줄은_차례다(tmp_path, line):
    assert [b.kind for b in read_docx(make(tmp_path, p(r(line.replace("<", "&lt;"))))).blocks] == ["para"]


def test_긴_문장_다음에_이어지는_번호는_제목이다(tmp_path):
    lines = ["1. 학위논문은 한국어로 작성함을 원칙으로 하나 지도교수의 승인에 따라 영어로 작성할 수 있다.", "2. 논문양식", "표지는 아래를 따른다."]
    doc = read_docx(make(tmp_path, "".join(p(r(x)) for x in lines)))
    assert [b.kind for b in doc.blocks] == ["para", "heading", "para"]


def test_세로로_합친_칸은_행_수를_안다(tmp_path):
    def build(d):
        t = d.add_table(rows=4, cols=2)
        for i in range(4):
            t.cell(i, 1).text = f"값 {i}"
        t.cell(1, 0).merge(t.cell(3, 0)).text = "여백"

    assert {b.id: b.rows for b in read_docx(make(tmp_path, build=build)).blocks} == {"t1r1c2p0": 1, "t1r2c1p0": 3, "t1r2c2p0": 1, "t1r3c2p0": 1, "t1r4c2p0": 1}


# ---- 쪽 나누기 ----------------------------------------------------------------

PAGE = '<w:r><w:br w:type="page"/></w:r>'


def pages(path):
    return sum(e.get(W + "type") in ("page", "column") for e in Package(path).xml("word/document.xml").iter(W + "br"))


def test_문단을_통째로_바꿔도_앞뒤의_쪽_나누기는_남는다(tmp_path):
    src = make(tmp_path, p(PAGE, r("부록")) + p(r("끝 문단이다."), PAGE) + p('<w:r><w:br w:type="column"/><w:t>같은 묶음</w:t><w:br w:type="page"/></w:r>') + p(PAGE))
    doc = read_docx(src)
    assert [b.text for b in doc.blocks] == ["부록", "끝 문단이다.", "같은 묶음"]
    edits = [edit(doc, "p0", "부록", "부록 A"), edit(doc, "p1", "끝 문단이다.", "마지막이다."), edit(doc, "p2", "같은 묶음", "새 글"), Edit("p2", 0, 0, "", "앞 "), Edit("p2", 5, 5, "", " 뒤")]
    out, acc = roundtrip(tmp_path, src, edits)
    assert [b.text for b in read_docx(acc).blocks] == ["부록 A", "마지막이다.", "앞 새 글 뒤"]
    assert pages(src) == pages(acc) == 5


def test_문단_가운데의_쪽_나누기는_지우지_못한다(tmp_path):
    src = make(tmp_path, p(r("앞글이다."), PAGE, r("뒷글이다.")))
    doc = read_docx(src)
    assert doc.get("p0").text == "앞글이다.\n뒷글이다."  # 앞뒤 글이 붙지 않게 줄바꿈으로 읽는다
    out = tmp_path / "out.docx"
    for bad in ([edit(doc, "p0", doc.get("p0").text, "새 글")], [edit(doc, "p0", "\n", " ")], [edit(doc, "p0", "앞글이다.", "")], [edit(doc, "p0", "뒷글이다.", "")]):
        with pytest.raises(DocxWriteError, match="쪽 나누기"):
            write_tracked(src, out, doc, bad)
    assert not out.exists()
    out, acc = roundtrip(tmp_path, src, [edit(doc, "p0", "앞글", "첫 글"), edit(doc, "p0", "뒷글이다.", "다음이다.")])
    assert texts(acc)["p0"] == "첫 글이다.\n다음이다." and pages(acc) == 1


# ---- 메모를 달 수 없는 자리 -----------------------------------------------------


def with_notes(tmp_path):
    """표, 표 안의 표, 각주, 미주, 머리글, 바닥글, 링크, 필드가 모두 있는 원고. 각주는 표 칸과 본문에서 부른다."""

    def ref(kind, i, more=""):
        return f'<w:r><w:{kind}Reference{more} w:id="{i}"/></w:r>'

    def build(d):
        t = d.add_table(rows=1, cols=2)
        t.cell(0, 0).text = "바깥 칸"
        t.cell(0, 1).add_table(rows=1, cols=1).cell(0, 0).text = "안쪽 칸"
        t.cell(0, 0).paragraphs[0]._p.append(etree.fromstring(f'<w:r {NS}><w:footnoteReference w:id="7"/></w:r>'))
        d.add_paragraph("끝")
        d.sections[0].header.paragraphs[0].text = "머리글 글"
        d.sections[0].footer.paragraphs[0].text = "바닥글 글"

    xml = p() + p(r("첫 문단")) + p(r("둘째"), ref("footnote", 5), r(" 문단"), ref("endnote", 2)) + p(link("링크"), field("PAGE", r("3")))
    src = make(tmp_path, xml, build)
    sep = '<w:{0} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{0}><w:{0} w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:{0}>'
    feet = "".join(f'<w:footnote w:id="{i}">{p("<w:r><w:footnoteRef/></w:r>", r(t))}{p(r("둘째 줄"))}</w:footnote>' for i, t in ((5, " 첫 각주"), (7, " 표의 각주"), (9, " 부르는 곳이 없는 각주")))
    add_part(src, "footnotes.xml", ("footnotes", sep.format("footnote") + feet), "footnotes", "footnotes")
    add_part(src, "endnotes.xml", ("endnotes", sep.format("endnote") + f'<w:endnote w:id="2">{p("<w:r><w:endnoteRef/></w:r>", r(" 미주"))}</w:endnote>'), "endnotes", "endnotes")
    return src


def test_각주와_머리글의_메모는_본문에_어디_이야기인지_적어_단다(tmp_path):
    src = with_notes(tmp_path)
    doc = read_docx(src)
    assert {b.id: b.number for b in doc.blocks if b.kind == "footnote"} == {"fn5p0": "1", "fn5p1": "1", "fn7p0": "2", "fn7p1": "2", "fn9p0": "", "fn9p1": "", "en2p0": "i"}
    places = ["fn5p0", "fn7p1", "fn9p0", "en2p0", "hd1p0", "ft1p0", "p2"]
    out, _ = roundtrip(tmp_path, src, [], [(i, f"메모 {i}") for i in places])
    got = {c.text: c.block_id for c in read_docx(out).comments}
    assert got == {
        "각주 1: 메모 fn5p0": "p2",
        "각주 2: 메모 fn7p1": "t1r1c1p0",
        "각주 「부르는 곳이 없는 각주」: 메모 fn9p0": "p1",
        "미주 i: 메모 en2p0": "p2",
        "머리글: 메모 hd1p0": "p1",
        "바닥글: 메모 ft1p0": "p1",
        "메모 p2": "p2",
    }
    with zipfile.ZipFile(out) as z:
        assert not [n for n in z.namelist() if n != "word/document.xml" and b"commentReference" in z.read(n)]


SOFFICE = shutil.which("soffice") or shutil.which("/Applications/LibreOffice.app/Contents/MacOS/soffice")


@pytest.mark.skipif(not SOFFICE, reason="LibreOffice가 없다")
def test_어떤_자리에_메모를_달아도_리브레오피스에서_열린다(tmp_path):
    src = with_notes(tmp_path)
    doc = read_docx(src)
    files = []
    for b in doc.blocks:
        files.append(tmp_path / f"{b.id}.docx")
        write_tracked(src, files[-1], doc, [], [(b.id, "확인해 주세요")])
    files.append(tmp_path / "all.docx")
    write_tracked(src, files[-1], doc, [edit(doc, "p1", "첫", "새")], [(b.id, "확인해 주세요\n둘째 줄") for b in doc.blocks])
    # 전용 프로필을 써서 사용자가 열어 둔 창과 설정을 건드리지 않는다
    cmd = [SOFFICE, "--headless", "--norestore", "--nologo", f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}", "--convert-to", "pdf", "--outdir", str(tmp_path / "pdf")]
    subprocess.run([*cmd, *map(str, files)], capture_output=True, timeout=300)
    assert {f.stem for f in (tmp_path / "pdf").iterdir()} == {f.stem for f in files}


def test_번호만_있는_제목도_아래_글을_감싼다(tmp_path):
    level = '<w:pPr><w:outlineLvl w:val="0"/><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>'
    src = numbered(tmp_path, p(level) + p(r("설문지를 붙인다.")), {1: lvl(0, "부록 %1", "upperLetter")}, {1: (1, "")})
    assert [(b.id, b.section) for b in read_docx(src).blocks] == [("p1", ("부록 A",))]


def test_번호_정의가_어긋나도_원고는_읽는다(tmp_path):
    broken = lvl(0, "%1.", start="x", more='<w:lvlRestart w:val=""/>') + '<w:lvl w:ilvl="q"/>'
    src = numbered(tmp_path, item("글이다.", 1, 0) + item("글이다.", 1, "z") + item("글이다.", 2, 0), {1: broken}, {1: (1, "<w:lvlOverride/>"), 2: (7, "")})
    assert [b.text for b in read_docx(src).blocks] == ["글이다."] * 3
