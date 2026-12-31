"""워드 원고를 schema.Document로 읽는다.

글자 모으기(scan)는 쓰기(docx_write)도 함께 쓴다. 글자 하나마다 어느 XML 요소의
몇 번째 글자인지(Atom) 남기기 때문이다.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from .schema import Block, DocComment, Document, Unread

HIDDEN = "hidden"  # Unread.kind. 글은 읽었지만 화면에 보이지 않는 글자
MAX_UNZIPPED = 200 * 1024 * 1024

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
W15 = "{http://schemas.microsoft.com/office/word/2012/wordml}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
VML = "{urn:schemas-microsoft-com:vml}"
OFFICE = "{urn:schemas-microsoft-com:office:office}"
RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

TRACKED_MESSAGE = (
    "이 원고에는 정리하지 않은 변경 내용 추적이 있습니다. 워드의 검토 탭에서 변경 내용을 "
    "모두 적용하거나 거부한 뒤 저장해 다시 올려 주세요. 메모는 그대로 두셔도 됩니다."
)
BROKEN_MESSAGE = (
    "워드 파일(.docx)을 열 수 없습니다. 파일이 깨졌거나 암호가 걸려 있거나 워드 형식이 "
    "아닙니다. 워드에서 열어 '다른 이름으로 저장'에서 .docx로 저장한 뒤 다시 올려 주세요."
)
OLE_MESSAGE = "암호가 걸려 있거나 옛 워드 형식(.doc)입니다. 워드에서 암호를 풀고 .docx로 저장한 뒤 다시 올려 주세요."


class DocxReadError(ValueError):
    """원고를 읽을 수 없을 때. 문장은 학생에게 그대로 보여 준다."""


class TrackedChangesError(DocxReadError):
    """변경 내용 추적이 남아 있는 원고."""


# ---- 압축 파일과 XML --------------------------------------------------------


def parse_xml(data: bytes) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as e:
        raise DocxReadError(BROKEN_MESSAGE) from e
    if root.getroottree().docinfo.doctype:  # 워드 파일에는 DTD가 없다. 외부 엔티티를 원천 차단
        raise DocxReadError(BROKEN_MESSAGE)
    return root


class Package:
    """docx 압축 파일 하나. files는 원본 바이트, xml()로 읽은 것만 파싱한다."""

    def __init__(self, path):
        try:
            with open(path, "rb") as file:
                if file.read(4) == b"\xd0\xcf\x11\xe0":
                    raise DocxReadError(OLE_MESSAGE)
                file.seek(0)
                with zipfile.ZipFile(file) as z:
                    infos = z.infolist()
                    if sum(i.file_size for i in infos) > MAX_UNZIPPED:
                        raise DocxReadError("압축을 풀면 200MB가 넘는 파일은 열지 않습니다. 그림 크기를 줄여 다시 올려 주세요.")
                    self.files = {i.filename: z.read(i) for i in infos}
        except DocxReadError:
            raise
        except Exception as e:  # BadZipFile, zlib.error, 암호, 없는 파일 등
            raise DocxReadError(BROKEN_MESSAGE) from e
        self._roots: dict[str, etree._Element] = {}
        main = [t for _, kind, t in self.rels("") if kind.endswith("/officeDocument")]
        if not main or main[0] not in self.files:
            raise DocxReadError(BROKEN_MESSAGE)
        self.main = main[0]
        if self.xml(self.main).tag != W + "document" or self.xml(self.main).find(W + "body") is None:
            raise DocxReadError(BROKEN_MESSAGE)

    def xml(self, name: str) -> etree._Element:
        if name not in self._roots:
            self._roots[name] = parse_xml(self.files[name])
        return self._roots[name]

    @staticmethod
    def rels_name(part: str) -> str:
        return posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")

    def rels(self, part: str) -> list[tuple[str, str, str]]:
        """(Id, Type, 압축 파일 안 경로). 외부 링크는 뺀다."""
        name = self.rels_name(part)
        if name not in self.files:
            return []
        out = []
        for r in self.xml(name).iter(RELS + "Relationship"):
            if r.get("TargetMode") == "External":
                continue
            target = r.get("Target", "")
            if target.startswith("/"):
                target = target[1:]
            else:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(part), target))
            out.append((r.get("Id", ""), r.get("Type", ""), target))
        return out

    def related(self, kind: str) -> list[str]:
        """본문에 딸린 부분들. kind: footnotes, header, comments ... 번호 순."""
        found = {t for _, k, t in self.rels(self.main) if k.endswith("/" + kind) and t in self.files}
        return sorted(found, key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)])

    def text_parts(self) -> list[str]:
        return [self.main] + [p for k in ("footnotes", "endnotes", "header", "footer") for p in self.related(k)]


# ---- 글자 모으기 ------------------------------------------------------------


@dataclass(eq=False)
class Scope:
    """넘으면 안 되는 경계: 하이퍼링크, 단순 필드, 복합 필드."""

    kind: str  # link | field
    first: etree._Element
    last: etree._Element | None
    result: bool = True  # 복합 필드가 지금 결과 부분인가


@dataclass(eq=False)
class Atom:
    """글자 하나가 있는 곳."""

    run: etree._Element
    child: etree._Element  # run의 바로 아래 요소
    el: etree._Element  # w:t, w:tab ... (child와 다르면 감싸진 글자라 고치지 않는다)
    offset: int  # el.text 안의 번호
    scope: tuple[Scope, ...]


@dataclass(eq=False)
class Para:
    id: str
    el: etree._Element
    part: str  # body | footnote | endnote | header | footer
    table: str | None = None
    row: int | None = None
    col: int | None = None
    chars: list[str] = field(default_factory=list)
    atoms: list[Atom] = field(default_factory=list)
    barriers: set[int] = field(default_factory=set)  # 각주 번호나 개체가 끼어 있는 글자 위치
    hidden: list[int] = field(default_factory=list)  # 화면에 보이지 않는 글자의 위치
    rows: int = 1  # 세로로 합친 칸이면 합친 행 수
    head: tuple[Scope, ...] = ()
    tail: tuple[Scope, ...] = ()

    @property
    def text(self) -> str:
        return "".join(self.chars)


def is_page_break(el: etree._Element) -> bool:
    """쪽 나누기나 단 나누기. 문단 앞뒤에 있으면 글자로 세지 않고, 가운데 있으면 줄바꿈 글자로 읽는다."""
    return el.tag == W + "br" and el.get(W + "type") in ("page", "column")


def _branch(alt: etree._Element) -> etree._Element:
    """mc:AlternateContent의 두 갈래 중 하나만 본다."""
    choice, fallback = alt.find(MC + "Choice"), alt.find(MC + "Fallback")
    if choice is None:
        return fallback if fallback is not None else alt
    if fallback is not None and next(choice.iter(W + "drawing", W + "pict", W + "object"), None) is None:
        return fallback  # 그림 문자처럼 대체 글자가 Fallback에 있는 경우
    return choice


class Scanner:
    def __init__(self):
        self.paras: list[Para] = []
        self.unread: list[tuple[str, str]] = []  # (kind, para id)
        self.segments: dict[str, list[tuple[str, int, int]]] = {}  # 메모 id -> (para, start, end)
        self.open: dict[str, int] = {}
        self.stack: list[Scope] = []
        self.para: Para | None = None
        self.tables = 0
        self.hidden_styles: set[str] = set()
        self.run, self.dim = None, False  # 마지막으로 읽은 글자 묶음과, 그것이 보이지 않는지
        self.breaks: list[tuple] = []  # 뒤에 글자가 나오면 줄바꿈 글자로 넣을 쪽 나누기
        self.refs: dict[str, tuple[str, bool]] = {}  # 각주 "fn2" -> (본문에서 부르는 문단, 번호 대신 기호를 쓰는가)

    def reset(self):
        self.stack, self.open = [], {}

    # -- 블록 --
    def blocks(self, el):
        """sdt 같은 겉싸개를 벗기며 블록 요소를 차례대로 낸다."""
        for ch in el:
            if ch.tag == W + "sdt":
                content = ch.find(W + "sdtContent")
                if content is not None:
                    yield from self.blocks(content)
            elif ch.tag in (W + "customXml", W + "smartTag"):
                yield from self.blocks(ch)
            elif ch.tag == MC + "AlternateContent":
                yield from self.blocks(_branch(ch))
            elif ch.tag in (W + "commentRangeStart", W + "commentRangeEnd"):
                self.mark(ch)
            else:
                yield ch

    def body(self, container, prefix="", table=None, row=None, col=None):
        n = 0
        for el in self.blocks(container):
            if el.tag == W + "p":
                self.paragraph(Para(f"{prefix}p{n}", el, "body", table, row, col))
                n += 1
            elif el.tag == W + "tbl":
                self.tbl(el)
            elif el.tag == W + "altChunk":
                self.unread.append(("other", f"{prefix}p{n}"))

    def tbl(self, tbl):
        self.tables += 1
        tid = f"t{self.tables}"
        r = 0
        top: dict[int, list[Para]] = {}  # 열마다, 아래로 합쳐질 수 있는 칸의 문단
        for tr in self.blocks(tbl):
            if tr.tag != W + "tr":
                continue
            r += 1
            before = tr.find(f"{W}trPr/{W}gridBefore")
            c = 1 + (int(before.get(W + "val", "0")) if before is not None else 0)
            for tc in self.blocks(tr):
                if tc.tag != W + "tc":
                    continue
                span = tc.find(f"{W}tcPr/{W}gridSpan")
                down, across = (m is not None and m.get(W + "val", "continue") == "continue" for m in (tc.find(f"{W}tcPr/{W}{k}") for k in ("vMerge", "hMerge")))
                if down:
                    for p in top.get(c, []):
                        p.rows = r - p.row + 1
                elif not across:
                    start = len(self.paras)
                    self.body(tc, f"{tid}r{r}c{c}", tid, r, c)
                    top[c] = [p for p in self.paras[start:] if p.table == tid]
                c += int(span.get(W + "val", "1")) if span is not None else 1

    def flat(self, el):
        """el 아래의 모든 문단 (각주, 머리글용)."""
        for ch in self.blocks(el):
            if ch.tag == W + "p":
                yield ch
            elif ch.tag in (W + "tbl", W + "tr", W + "tc"):
                yield from self.flat(ch)

    # -- 문단 안 --
    def paragraph(self, para: Para):
        self.para, self.breaks = para, []
        para.head = tuple(self.stack)
        self.inline(para.el)
        para.tail = tuple(self.stack)
        for cid, start in self.open.items():
            self.segments.setdefault(cid, []).append((para.id, start, len(para.chars)))
            self.open[cid] = 0
        self.paras.append(para)
        self.para = None

    def mark(self, el):
        cid = el.get(W + "id", "")
        pos = len(self.para.chars) if self.para else 0
        if el.tag == W + "commentRangeStart":
            self.open[cid] = pos
        elif el.tag == W + "commentRangeEnd":
            start = self.open.pop(cid, None)
            if start is not None and self.para:
                self.segments.setdefault(cid, []).append((self.para.id, start, pos))
        elif self.para and cid not in self.segments and cid not in self.open:  # 범위 없는 메모
            self.segments[cid] = [(self.para.id, pos, pos)]

    def inline(self, el):
        for ch in el:
            tag = ch.tag
            if tag == W + "r":
                for child in ch:
                    if child.tag != W + "rPr":
                        self.item(ch, child, child)
            elif tag in (W + "hyperlink", W + "fldSimple"):
                scope = Scope("link" if tag == W + "hyperlink" else "field", ch, ch)
                self.stack.append(scope)
                self.inline(ch)
                if scope in self.stack:
                    self.stack.remove(scope)
            elif tag == W + "sdt":
                content = ch.find(W + "sdtContent")
                if content is not None:
                    self.inline(content)
            elif tag in (W + "smartTag", W + "customXml", W + "dir", W + "bdo"):
                self.inline(ch)
            elif tag == MC + "AlternateContent":
                self.inline(_branch(ch))
            elif tag in (M + "oMath", M + "oMathPara"):
                count = 1 if tag == M + "oMath" else len(ch.findall(M + "oMath"))
                for _ in range(count):
                    self.object("equation")
            elif tag in (W + "commentRangeStart", W + "commentRangeEnd"):
                self.mark(ch)

    def object(self, kind):
        self.unread.append((kind, self.para.id))
        self.para.barriers.add(len(self.para.chars))

    def item(self, run, child, el):
        tag = el.tag
        if tag == W + "t":
            for i, c in enumerate(el.text or ""):
                self.char(c, run, child, el, i)
        elif tag in (W + "tab", W + "ptab"):
            self.char("\t", run, child, el)
        elif is_page_break(el):
            self.breaks.append((run, child, el))
        elif tag in (W + "br", W + "cr"):
            self.char("\n", run, child, el)
        elif tag == W + "noBreakHyphen":
            self.char("-", run, child, el)
        elif tag == W + "sym":
            try:
                c = chr(int(el.get(W + "char", ""), 16))
            except (ValueError, OverflowError):
                c = "\ufffd"
            self.char(c, run, child, el)
        elif tag == W + "fldChar":
            self.field_char(run, el.get(W + "fldCharType"))
        elif tag in (W + "drawing", W + "pict"):
            boxes = sum(1 for _ in el.iter(W + "txbxContent"))
            images = sum(1 for _ in el.iter(PIC + "pic", VML + "imagedata"))
            for kind in ["textbox"] * boxes + ["image"] * images or ["other"]:
                self.object(kind)
        elif tag == W + "object":
            ole = next(el.iter(OFFICE + "OLEObject"), None)
            equation = ole is not None and ole.get("ProgID", "").startswith("Equation")
            self.object("equation" if equation else "other")
        elif tag in (W + "footnoteReference", W + "endnoteReference"):
            self.para.barriers.add(len(self.para.chars))
            key = ("fn" if tag == W + "footnoteReference" else "en") + el.get(W + "id", "")
            self.refs.setdefault(key, (self.para.id, el.get(W + "customMarkFollows", "0") not in ("0", "false", "off")))
        elif tag == W + "commentReference":
            self.mark(el)
        elif tag == MC + "AlternateContent":
            for g in _branch(el):
                self.item(run, child, g)
        elif tag == W + "ruby":
            for r in el.findall(f"{W}rubyBase/{W}r"):
                for g in r:
                    if g.tag != W + "rPr":
                        self.item(run, child, g)

    def unseen(self, run) -> bool:
        """숨긴 글자, 2pt가 안 되는 글자, 표 밖의 흰 글자처럼 사람이 볼 수 없게 적은 글인가."""
        rpr, style = run.find(W + "rPr"), self.para.el.find(f"{W}pPr/{W}pStyle")
        used = {style.get(W + "val")} if style is not None else set()
        if rpr is None:
            return bool(used & self.hidden_styles)

        def val(tag):
            e = rpr.find(W + tag)
            return None if e is None else e.get(W + "val", "true")

        vanish, size = val("vanish"), val("sz") or ""
        if vanish is not None:
            return vanish not in ("0", "false", "off")
        white = (val("color") or "").upper() == "FFFFFF" and not self.para.table and val("highlight") is None and rpr.find(W + "shd") is None and self.para.el.find(f"{W}pPr/{W}shd") is None
        return bool((used | {val("rStyle")}) & self.hidden_styles) or white or (size.isdigit() and int(size) < 4)

    def field_char(self, run, kind):
        if kind == "begin":
            self.stack.append(Scope("field", run, None, result=False))
            return
        open_fields = [s for s in self.stack if s.kind == "field" and s.last is None]
        if not open_fields:
            return
        if kind == "separate":
            open_fields[-1].result = True
        elif kind == "end":
            open_fields[-1].last = run
            self.stack.remove(open_fields[-1])

    def char(self, c, run, child, el, offset=0):
        if all(s.result for s in self.stack):  # 필드 코드 부분은 보이지 않는다
            held, self.breaks = self.breaks, []
            for b in held if self.para.chars else ():
                self.char("\n", *b)
            if run is not self.run:
                self.run, self.dim = run, self.unseen(run)
            if self.dim:
                self.para.hidden.append(len(self.para.chars))
            self.para.chars.append(c)
            self.para.atoms.append(Atom(run, child, el, offset, tuple(self.stack)))


def scan(pkg: Package) -> Scanner:
    """본문, 각주, 미주, 머리글, 바닥글의 문단을 모두 모은다."""
    for name in pkg.text_parts():
        if next(pkg.xml(name).iter(*(W + t for t in ("ins", "del", "moveFrom", "moveTo", "cellIns", "cellDel", "cellMerge"))), None) is not None:
            raise TrackedChangesError(TRACKED_MESSAGE)
    s = Scanner()
    s.hidden_styles = {st.get(W + "styleId") for name in pkg.related("styles") for st in pkg.xml(name).findall(W + "style") if (v := st.find(f"{W}rPr/{W}vanish")) is not None and v.get(W + "val") not in ("0", "false", "off")}
    s.body(pkg.xml(pkg.main).find(W + "body"))
    for kind, prefix, tag in (("footnotes", "fn", W + "footnote"), ("endnotes", "en", W + "endnote")):
        for name in pkg.related(kind):
            for note in pkg.xml(name).findall(tag):
                if note.get(W + "type", "normal") != "normal":  # 구분선
                    continue
                s.reset()
                for i, p in enumerate(s.flat(note)):
                    s.paragraph(Para(f"{prefix}{note.get(W + 'id')}p{i}", p, kind[:-1]))
    for kind, prefix in (("header", "hd"), ("footer", "ft")):
        for n, name in enumerate(pkg.related(kind), 1):
            s.reset()
            for i, p in enumerate(s.flat(pkg.xml(name))):
                s.paragraph(Para(f"{prefix}{n}p{i}", p, kind))
    return s


# ---- 자동 번호 ---------------------------------------------------------------

_LETTERS = {
    "ganada": "가나다라마바사아자차카타파하",
    "chosung": "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ",
    "upperLetter": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "lowerLetter": "abcdefghijklmnopqrstuvwxyz",
}
_ENCLOSED = {"decimalEnclosedCircle": 0x2460, "decimalEnclosedCircleChinese": 0x2460, "decimalEnclosedParen": 0x2474, "decimalEnclosedFullstop": 0x2488}
_ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
_HANJA = ("chineseCounting", "chineseCountingThousand", "taiwaneseCounting", "taiwaneseCountingThousand", "japaneseCounting")


def format_number(n: int, fmt: str) -> str | None:
    """번호 n을 워드의 번호 형식으로. 모르는 형식이면 틀린 번호를 내지 않고 None."""
    if fmt in ("decimal", "decimalHalfWidth"):
        return str(n)
    if fmt == "decimalZero":
        return f"{n:02}"
    if fmt in ("decimalFullWidth", "decimalFullWidth2"):
        return str(n).translate({48 + i: 0xFF10 + i for i in range(10)})
    if fmt == "none":
        return ""
    if n < 1:
        return None
    if letters := _LETTERS.get(fmt):
        return letters[(n - 1) % len(letters)] * ((n - 1) // len(letters) + 1)
    if first := _ENCLOSED.get(fmt):
        return chr(first + n - 1) if n <= 20 else str(n)
    if fmt in ("upperRoman", "lowerRoman"):
        out = ""
        for value, sign in _ROMAN:
            out += sign * (n // value)
            n %= value
        return out if fmt == "upperRoman" else out.lower()
    if fmt in ("koreanDigital", "koreanDigital2", "ideographDigital"):
        return "".join(("영일이삼사오육칠팔구" if fmt == "koreanDigital" else "〇一二三四五六七八九")[int(d)] for d in str(n))
    if fmt == "koreanLegal" and n < 100:
        tens, ones = divmod(n, 10)
        return ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"][tens] + ["", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉"][ones]
    if (fmt == "koreanCounting" or fmt in _HANJA) and n < 100:
        digits, ten = (" 일이삼사오육칠팔구", "십") if fmt == "koreanCounting" else (" 一二三四五六七八九", "十")
        tens, ones = divmod(n, 10)
        return ((digits[tens] if tens > 1 else "") + ten if tens else "") + (digits[ones] if ones else "")
    return None


def _val(parent, tag: str) -> str | None:
    e = parent.find(W + tag) if parent is not None else None
    return None if e is None else e.get(W + "val")


def _int(value, default: int = 0) -> int:
    """번호 하나가 형식에 어긋났다고 원고 전체를 못 읽지는 않게 한다."""
    return int(value) if re.fullmatch(r"-?\d+", str(value)) else default


class Numbering:
    """워드가 자동으로 붙이는 번호. 문단을 앞에서부터 차례대로 넣어야 한다."""

    def __init__(self, pkg: Package):
        self.styles = {st.get(W + "styleId"): st for name in pkg.related("styles") for st in pkg.xml(name).findall(W + "style")}
        self.default = next((i for i, st in self.styles.items() if st.get(W + "type") == "paragraph" and st.get(W + "default") in ("1", "true")), None)
        roots = [pkg.xml(name) for name in pkg.related("numbering")]
        lists = {a.get(W + "abstractNumId"): a for root in roots for a in root.findall(W + "abstractNum")}
        named = {s: a for a in lists.values() if (s := _val(a, "styleLink"))}  # 목록 스타일로 이어진 정의
        self.nums = {}  # numId -> (번호를 함께 세는 묶음, 수준마다의 정의, 다시 시작할 번호)
        for num in (n for root in roots for n in root.findall(W + "num")):
            a = lists.get(_val(num, "abstractNumId"))
            a = named.get(_val(a, "numStyleLink"), a)
            if a is None:
                continue
            levels = {_int(x.get(W + "ilvl")): x for x in a.findall(W + "lvl")}
            restart = {}
            for o in num.findall(W + "lvlOverride"):
                at, own = _int(o.get(W + "ilvl")), o.find(W + "lvl")
                if own is not None:
                    levels[at] = own
                if start := _val(o, "startOverride"):
                    restart[at] = _int(start)
            self.nums[num.get(W + "numId")] = (a.get(W + "abstractNumId"), levels, restart)
        self.counts: dict[str, dict[int, int]] = {}
        self.used: set[str] = set()

    def _place(self, p) -> tuple[str | None, int]:
        """(numId, 수준). 문단에 적힌 것이 먼저고, 없으면 스타일을 거슬러 올라간다."""
        ppr = p.find(W + "pPr")
        own = ppr.find(W + "numPr") if ppr is not None else None
        num, level = _val(own, "numId"), _val(own, "ilvl")
        chain, sid = [], _val(ppr, "pStyle") or self.default
        while sid in self.styles and sid not in chain:
            chain.append(sid)
            sid = _val(self.styles[sid], "basedOn")
        by_style = [n for s in chain if (n := self.styles[s].find(f"{W}pPr/{W}numPr")) is not None]
        if num is None:
            num = next((v for n in by_style if (v := _val(n, "numId"))), None)
            linked = {_val(x, "pStyle"): i for i, x in self.nums[num][1].items()} if num in self.nums else {}
            if level is None:
                level = next((linked[s] for s in chain if s in linked), None)
        if level is None:
            level = next((v for n in by_style if (v := _val(n, "ilvl"))), "0")
        return num, _int(level)

    def next(self, p) -> str:
        """이 문단에 붙는 번호. 번호가 없거나 글머리표면 빈 글."""
        num, at = self._place(p)
        if num not in self.nums or at not in self.nums[num][1]:  # numId 0은 번호를 끈 문단
            return ""
        group, levels, restart = self.nums[num]
        counts = self.counts.setdefault(group, {})
        if num not in self.used:
            self.used.add(num)
            for i in restart:
                counts.pop(i, None)

        def start(i):
            return restart[i] if i in restart else _int(_val(levels.get(i), "start"))

        def form(i):  # 새 형식은 mc:AlternateContent로 감싸고 옛 형식을 뒤에 적는다
            found = [e.get(W + "val", "decimal") for e in levels[i].iter(W + "numFmt")] if i in levels else []
            return next((f for f in found if f != "custom"), "decimal")

        counts[at] = counts[at] + 1 if at in counts else start(at)
        for i in [i for i in counts if i > at]:
            after = _val(levels.get(i), "lvlRestart")
            if at < (_int(after) if after is not None else i):
                del counts[i]
        text = _val(levels[at], "lvlText") or ""
        if form(at) == "bullet":
            return ""
        legal = levels[at].find(W + "isLgl")
        plain = legal is not None and legal.get(W + "val") not in ("0", "false", "off")
        parts = {k: format_number(counts.get(int(k) - 1, start(int(k) - 1)), "decimal" if plain else form(int(k) - 1)) for k in re.findall(r"%([1-9])", text)}
        if None in parts.values():
            return ""
        text = re.sub(r"%([1-9])", lambda m: parts[m[1]], text).strip()
        return text if any(c.isalnum() for c in text) else ""


def note_numbers(pkg: Package, s: Scanner) -> dict[str, str]:
    """각주와 미주에 보이는 번호. {"fn2": "1"}. 쪽이나 구역마다 새로 세면 알 수 없어 비워 둔다."""
    out = {}
    for prefix, tag, fmt in (("fn", "footnotePr", "decimal"), ("en", "endnotePr", "lowerRoman")):
        props = [e for name in pkg.related("settings") for e in pkg.xml(name).findall(W + tag)]
        props += list(pkg.xml(pkg.main).iterfind(f".//{W}sectPr/{W}{tag}"))
        if any(_val(e, "numRestart") not in (None, "continuous") for e in props):
            continue
        fmt = next((v for e in reversed(props) if (v := _val(e, "numFmt"))), fmt)
        n = next((_int(v, 1) for e in props if (v := _val(e, "numStart"))), 1)
        for key, (_, custom) in s.refs.items():
            if key.startswith(prefix) and not custom:
                out[key] = format_number(n, fmt) or ""
                n += 1
    return out


# ---- 제목과 표 제목 ---------------------------------------------------------

CAPTION = re.compile(
    r"^[<〈\[【(]?\s*(?:표|그림|Table|TABLE|Figure|FIGURE|Fig\.)\s*\d+(?:[.\-–]\d+)*(?:\s*[.>〉\]】):]|\s|$)"
)
CHAPTER = re.compile(r"^(?:제\s*[0-9IVXⅠ-Ⅻ]+\s*장(?=$|[\s.:])|[Ⅰ-Ⅻ]+(?=[.\s])|[IVX]+\.\s)")
SECTION = re.compile(r"^제\s*\d+\s*절(?=$|[\s.:])")
DOTTED = re.compile(r"^([1-9]\d?(?:\.\d{1,2}){1,3})\.?\s+(?=[^\d\s])")
NUMBERED = re.compile(r"^[1-9]\d?\.\s*(?=[A-Za-z가-힣])")
SENTENCE_END = re.compile(r"(?:[.。?!,;:]|니다|한다|이다|였다|었다|았다|했다|된다|있다|없다|하다|되다|는다|니까|어요|아요|세요)$")
TOC_LINE = re.compile(r"(?:\t|…|(?:[·.‥․∙]\s?){3,})\s*[-–]?\s*(?:[\d#]+|[ivxlc]+)\s*[-–]?$")  # 쪽 번호로 끝나는 차례 줄
KEYWORDS = {
    "초록", "국문초록", "영문초록", "국문요약", "요약", "abstract", "목차", "서론", "결론",
    "논의", "연구방법", "연구결과", "참고문헌", "참고자료", "references", "부록",
}
_BOLD_OPENERS = {"introduction", "background", "overview", "method", "methods", "results", "discussion", "개요", "연구 배경"}
_BOLD_META = re.compile(r"^(?:corresponding author|(?:by|written by)\s|(?:authors?|affiliations?|keywords?|e-?mail|저자|소속|교신저자|주제어)\s*[:：])", re.I)
_BOLD_LIST = re.compile(r"^(?:[A-Za-z가-힣][.)]|[IVX]+\))\s")
_BOLD_STATEMENT = re.compile(r"^(?:I|we|you|he|she|they|it|this|that|these|those)\s", re.I)
_BOLD_QUESTION = re.compile(r"^(?:how|why|what|when|where|which|who)\s", re.I)
_CLOSERS = '"”’)]）』」'


def _styles(pkg: Package) -> dict[str, tuple[str, str | None, str | None]]:
    """styleId -> (이름, outlineLvl, basedOn)"""
    out = {}
    for name in pkg.related("styles"):
        for st in pkg.xml(name).findall(W + "style"):
            def val(path):
                e = st.find(path)
                return None if e is None else e.get(W + "val")

            out[st.get(W + "styleId")] = (
                (val(W + "name") or "").lower(),
                val(f"{W}pPr/{W}outlineLvl"),
                val(W + "basedOn"),
            )
    return out


def _style_info(p, styles) -> tuple[str, int | None]:
    """(문단 스타일 이름, 스타일이나 개요 수준이 말하는 제목 수준)"""
    ppr = p.find(W + "pPr")
    if ppr is None:
        return "", None
    ref = ppr.find(W + "pStyle")
    sid = ref.get(W + "val") if ref is not None else None
    own = styles.get(sid, ((sid or "").lower(), None, None))[0]
    outline = ppr.find(W + "outlineLvl")
    if outline is not None:
        n = int(outline.get(W + "val", "9"))
        return own, n + 1 if n < 9 else None
    seen = set()
    while sid and sid not in seen:
        seen.add(sid)
        name, level, parent = styles.get(sid, (sid.lower(), None, None))
        m = re.fullmatch(r"(?:heading|제목)\s*([1-9])", name)
        if m:
            return own, int(m[1])
        if name in ("title", "제목"):
            return own, 0
        if level is not None:
            return own, int(level) + 1 if int(level) < 9 else None
        sid = parent
    return own, None


def _guess_heading(t: str) -> tuple[str, int] | None:
    """스타일이 없는 문서에서 글 모양으로 제목을 짐작한다. (종류, 깊이)"""
    if len(t) > 45 or "\n" in t or SENTENCE_END.search(t):
        return None
    if CHAPTER.match(t):
        return "chapter", 1
    if SECTION.match(t):
        return "section", 1
    if m := DOTTED.match(t):
        return "number", m[1].count(".") + 1
    if NUMBERED.match(t):
        return "number", 1
    bare = re.sub(r"[\s<>\[\]〈〉【】()]", "", t).lower()
    if bare in KEYWORDS or re.fullmatch(r"부록[0-9a-z]?", bare):
        return "keyword", 1
    return None


def _classify(para: Para, t: str, styles) -> tuple[str, tuple[str, int] | None]:
    """t는 자동 번호를 붙인 글이다. 번호를 손으로 쳤을 때와 같게 본다."""
    name, level = _style_info(para.el, styles)
    if (name.startswith(("toc", "목차", "table of figures")) and name != "toc heading") or TOC_LINE.search(t):
        return "para", None
    if name in ("caption", "캡션") or len(t) <= 80 and CAPTION.match(t) and not re.search(r"(?:다|요)\.$", t):
        return "caption", None  # 표 제목 스타일에도 개요 수준이 있을 수 있어 제목보다 먼저 본다
    if level is not None:
        return "heading", ("style", level)
    guess = _guess_heading(t)
    return ("heading", guess) if guess else ("para", None)


def _direct_bold(rpr) -> bool:
    b = rpr.find(W + "b") if rpr is not None else None
    return b is not None and b.get(W + "val") not in ("0", "false", "off")


def _bold_candidate(para: Para, t: str, run_props, numbering: Numbering) -> bool:
    if len(t) > 100 or not t[0].isalpha() or any(c in t for c in "\t\r\n@,;") or para.hidden or para.barriers:
        return False
    if _BOLD_META.match(t) or _BOLD_LIST.match(t) or _BOLD_STATEMENT.match(t) or CAPTION.match(t.title()):
        return False
    end = t.rstrip(_CLOSERS)
    if end.endswith("?"):
        if not _BOLD_QUESTION.match(t):
            return False
    elif SENTENCE_END.search(end) or end[-1] in "…！？。，；：":
        return False
    props = para.el.find(W + "pPr")
    if props is not None and any(props.find(W + k) is not None for k in ("pStyle", "outlineLvl", "numPr")):
        return False
    if numbering._place(para.el)[0] not in (None, "0"):
        return False
    return not any(p.find(W + "vertAlign") is not None for p in run_props)  # 저자·소속 위첨자 등


def _add_bold_headings(rows, titles, numbering: Numbering) -> None:
    if sum(level[0] == "style" and level[1] > 0 for _, _, level in rows if level) >= 2:
        return
    prose, candidates = set(), set()
    for i, ((para, kind, _), t) in enumerate(zip(rows, titles)):
        if kind != "para" or para.part != "body":
            continue
        # 스캔된 글자의 run만 본다. 문단 기호나 빈 run의 굵기는 제목의 근거가 아니다.
        runs = {a.run for c, a in zip(para.chars, para.atoms) if not c.isspace()}
        props = [run.find(W + "rPr") for run in runs]
        if props and all(map(_direct_bold, props)):
            # 첫 본문 앞에서는 정형적인 시작 제목만 허용한다. 저자 이름도 짧고 굵을 수 있다.
            if (prose or t.casefold() in _BOLD_OPENERS) and _bold_candidate(para, t, props, numbering):
                candidates.add(i)
        elif t[0].isalpha() and not _BOLD_META.match(t) and (len(t) > 100 or SENTENCE_END.search(t.rstrip(_CLOSERS))):
            prose.add(i)
    follows = False
    for i in reversed(range(len(rows))):
        if i not in candidates:
            follows = i in prose
        elif follows:
            # 연달아 나온 제목도 바로 뒤 본문이 확인되면 살리되, 깊이는 추측하지 않는다.
            rows[i] = (rows[i][0], "heading", ("bold", 1))


# ---- 읽기 -------------------------------------------------------------------


def _build(pkg: Package, s: Scanner) -> list[Block]:
    styles, numbering, notes = _styles(pkg), Numbering(pkg), note_numbers(pkg, s)
    rows, numbers, titles = [], {}, []
    for para in s.paras:
        numbers[para.id] = number = numbering.next(para.el) if para.part == "body" else notes.get(para.id.rsplit("p", 1)[0], "")  # 빈 문단도 번호를 차지한다
        if not para.text.strip():
            level = _style_info(para.el, styles)[1] if number and para.part == "body" and not para.table else None
            if level is not None:  # "Appendix A"처럼 번호만 있는 제목. 고칠 글은 없지만 아래 글을 감싼다
                rows.append((para, "", ("style", level)))
                titles.append(number)
            continue
        level = None
        if para.part in ("footnote", "endnote"):
            kind = "footnote"
        elif para.part in ("header", "footer"):
            kind = "header"
        elif para.table:
            kind = "cell"
        else:
            kind, level = _classify(para, f"{number} {para.text.strip()}".strip(), styles)
        rows.append((para, kind, level))
        titles.append(f"{number} {para.text.strip()}".strip())
    # 손으로 친 긴 문장은 목록의 줄로 보지 않는다. 그 뒤에 이어지는 번호가 제목일 수 있다
    steps = [int(m[1]) if (len(t) <= 45 or numbers[row[0].id]) and (m := re.match(r"([1-9]\d?)\.(?!\d)", t)) and not row[0].table else None for row, t in zip(rows, titles)]
    for i, (para, _, level) in enumerate(rows):  # 번호가 바로 이어지는 줄은 제목이 아니라 손으로 친 목록이다
        near = {n - d for d, n in ((-1, steps[i - 1] if i else None), (1, steps[i + 1] if i + 1 < len(steps) else None)) if n}
        if level and level[0] == "number" and steps[i] and steps[i] in near:
            rows[i] = (para, "para", None)

    _add_bold_headings(rows, titles, numbering)
    guessed = {level[0] for _, _, level in rows if level}
    chapter, section = int("chapter" in guessed), int("section" in guessed)
    stack: list[tuple[int, str]] = []
    blocks = []
    for (para, kind, level), title in zip(rows, titles):
        if level:
            how, depth = level
            if how == "section":
                depth = 1 + chapter
            elif how == "number":
                depth += chapter + section
            while stack and stack[-1][0] >= depth:
                stack.pop()
        body = para.part == "body"
        if kind:
            around = tuple(t for _, t in stack) if body else ()
            blocks.append(Block(para.id, kind, para.text, around, body, para.table, para.row, para.col, numbers[para.id], para.rows))
        if level:
            stack.append((depth, title))
    return blocks


def _unread(s: Scanner, ids: set[str]) -> list[Unread]:
    """개체가 있는 문단이 비어 있으면 바로 앞(없으면 뒤) Block을 가리킨다."""
    order = [p.id for p in s.paras]
    out = []
    for kind, pid in s.unread:
        near = pid
        if pid not in ids:
            at = order.index(pid) if pid in order else len(order)
            around = order[:at][::-1] + order[at:]
            near = next((x for x in around if x in ids), pid)
        out.append(Unread(kind, near))
    return out


def _resolved(pkg: Package) -> set[str]:
    """워드에서 해결 표시한 메모와 그 답글의 문단 번호."""
    rows = [e for name in pkg.related("commentsExtended") for e in pkg.xml(name).findall(W15 + "commentEx")]
    done = {e.get(W15 + "paraId") for e in rows if e.get(W15 + "done") in ("1", "true")}
    return done | {e.get(W15 + "paraId") for e in rows if e.get(W15 + "paraIdParent") in done}


def _comments(pkg: Package, s: Scanner, ids: set[str]) -> list[DocComment]:
    out, resolved = [], _resolved(pkg)
    for name in pkg.related("comments"):
        for c in pkg.xml(name).findall(W + "comment"):
            reader = Scanner()
            for i, p in enumerate(reader.flat(c)):
                reader.paragraph(Para(str(i), p, "comment"))
            cid = c.get(W + "id", "")
            segs = [x for x in s.segments.get(cid, []) if x[0] in ids]
            full = [x for x in segs if x[2] > x[1]]
            at = next(iter(full or segs), (None, None, None))
            until = full[-1][0] if len(full) > 1 else None
            text = "\n".join(p.text for p in reader.paras).strip()
            done = any(p.get(W14 + "paraId") in resolved for p in c.iter(W + "p"))
            out.append(DocComment(cid, c.get(W + "author", ""), text, *at, until, done))
    return out


def read_docx(path) -> Document:
    try:
        pkg = Package(path)
        s = scan(pkg)
        blocks = _build(pkg, s)
        ids = {b.id for b in blocks}
        hidden = {p.id: p.hidden for p in s.paras if p.id in ids and any(p.chars[i].strip() for i in p.hidden)}
        unread = _unread(s, ids) + [Unread(HIDDEN, i) for i in hidden]
        doc = Document(Path(path).name, blocks, unread, _comments(pkg, s, ids))
        doc.hidden = hidden  # type: ignore[attr-defined]  # verify.visible이 읽는다
        return doc
    except DocxReadError:
        raise
    except Exception as e:  # 형식이 어긋난 XML
        raise DocxReadError(BROKEN_MESSAGE) from e
