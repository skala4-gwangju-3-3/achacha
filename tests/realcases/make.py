"""합성 원고와 정답을 함께 생성: uv run python -m tests.realcases.make."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from html import escape
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from doejipi.docx_read import read_docx
from doejipi.pipeline import place

ROOT = Path(__file__).resolve().parent
NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
STAMP = datetime(2025, 1, 1, tzinfo=timezone.utc)


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Paper:
    def __init__(self, no, title, subtitle, pages):
        self.no, self.title, self.pages = no, title, pages
        self.d = d = Document()
        self.places, self.notes, self.opinions, self.feedback = {}, [], [], []
        self.tables = 0
        prop = d.core_properties
        prop.title, prop.author, prop.created, prop.modified = title, "합성 시험 원고", STAMP, STAMP
        sec = d.sections[0]
        sec.page_height, sec.page_width = Mm(297), Mm(210)
        sec.top_margin, sec.bottom_margin = Mm(24), Mm(23)
        sec.left_margin = sec.right_margin = Mm(25)
        for name, size in (("Normal", 11), ("Title", 21), ("Subtitle", 10), ("Heading 1", 15), ("Heading 2", 12), ("Caption", 10)):
            style = d.styles[name]
            style.font.name, style.font.size = "Apple SD Gothic Neo", Pt(size)
            style.font.color.rgb = RGBColor.from_string("17212B")
            style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Apple SD Gothic Neo")
        normal = d.styles["Normal"].paragraph_format
        normal.space_after, normal.line_spacing = Pt(9), 1.52
        d.styles["Caption"].paragraph_format.keep_with_next = True
        foot = d.styles.add_style("Footnote Text", WD_STYLE_TYPE.PARAGRAPH)
        foot.base_style, foot.font.size = d.styles["Normal"], Pt(9)
        foot.paragraph_format.space_after = Pt(0)
        footer = sec.footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), "PAGE")
        footer._p.append(field)
        self.p(title, style="Title")
        self.p(subtitle, style="Subtitle")

    def p(self, text, key=None, *, style=None):
        para = self.d.add_paragraph(text, style=style)
        if key:
            assert key not in self.places
            self.places[key] = (None, text, para)
        return para

    def h(self, text, *, page=False, level=1):
        para = self.d.add_heading(text, level)
        if page:
            para.paragraph_format.page_break_before = True
        return para

    def table(self, caption, rows):
        self.tables += 1
        self.p(caption, style="Caption")
        table = self.d.add_table(rows=len(rows), cols=len(rows[0]), style="Table Grid")
        table.autofit = False
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row, 1):
                key, text = value if isinstance(value, tuple) else (None, value)
                cell = table.cell(r - 1, c - 1)
                para = cell.paragraphs[0]
                para.paragraph_format.space_after = Pt(3)
                para.paragraph_format.space_before = Pt(3)
                run = para.add_run(text)
                if r == 1:
                    run.bold = True
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), "E8EEF2")
                    cell._tc.get_or_add_tcPr().append(shade)
                if key:
                    assert key not in self.places
                    self.places[key] = (f"t{self.tables}r{r}c{c}p0", text, para)

    def note(self, at, text, key):
        self.notes.append(text)
        i = len(self.notes)
        ref = OxmlElement("w:footnoteReference")
        ref.set(qn("w:id"), str(i))
        run = self.places[at][2].add_run()
        run.font.superscript = True
        run._r.append(ref)
        self.places[key] = (f"fn{i}p0", text, None)

    def reviewer(self, name):
        self.feedback.append(name)

    def opinion(self, label, text, decision, reason, *, edits=(), traps=(), calc=None, proof=None,
                question=None, todo=None, reanalysis=False, manual=(), depends=None, memo=None):
        if memo:
            anchor, author, ident = memo
            para = self.places[anchor][2]
            comment = self.d.add_comment(para.runs[0], text=text, author=author, initials="심")
            comment._element.set(qn("w:date"), "2025-01-01T00:00:00Z")
            quote, raw_label = text, ""
        else:
            quote = f"{label} {text}"
            self.feedback.append(quote)
            raw_label = str(int(label.strip("()."))) if label[0] not in "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳" else str(ord(label[0]) - ord("①") + 1)
            ident = f"o{raw_label}" if decision != "not_request" else f"n{1 + sum(o['id'].startswith('n') for o in self.opinions)}"
        self.opinions.append({"id": ident, "label": raw_label, "text": text, "quote": quote,
                              "accept": [decision] if isinstance(decision, str) else list(decision), "why": reason,
                              "edits": edits, "traps": traps, "calculation": calc, "proof": proof, "question": question,
                              "todo": todo, "reanalysis": reanalysis, "manual": manual, "depends": depends,
                              "comment": memo and anchor, "forbid": ["unsupported_number", "unsupported_citation"]})

    def _save(self, path):
        sep = '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        sep += '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
        body = "".join(f'<w:footnote w:id="{i}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
                       '<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteRef/></w:r>'
                       f'<w:r><w:t xml:space="preserve"> {escape(t)}</w:t></w:r></w:p></w:footnote>'
                       for i, t in enumerate(self.notes, 1))
        xml = f'<w:footnotes {NS}>{sep}{body}</w:footnotes>'.encode()
        pkg = self.d.part.package
        self.d.part.relate_to(Part(PackURI("/word/footnotes.xml"),
                                 "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml", xml, pkg), RT.FOOTNOTES)
        buf = BytesIO()
        self.d.save(buf)
        with ZipFile(buf) as src, ZipFile(path, "w") as dst:
            for name in sorted(src.namelist()):
                dst.writestr(ZipInfo(name, (2025, 1, 1, 0, 0, 0)), src.read(name), compress_type=ZIP_DEFLATED)

    def write(self, root):
        out = root / str(self.no)
        out.mkdir(parents=True, exist_ok=True)
        self._save(out / "원고.docx")
        doc = read_docx(out / "원고.docx")
        known = {}
        for key, (bid, text, _) in self.places.items():
            hits = [b for b in doc.blocks if (bid is None or b.id == bid) and b.text.strip() == text]
            if len(hits) != 1:
                raise ValueError(f"{self.no}/{key}: {text!r} → {len(hits)}곳")
            known[key] = hits[0]

        def locus(key, old=None):
            b = known[key]
            return {"block": b.id, "place": place(doc, b.id), "anchor": b.text,
                    "old": b.text if old is None else old, "count": 1}

        all_items = []
        for o in self.opinions:
            d = {**o}
            for field in ("edits", "manual", "traps"):
                d[field] = []
                for key, old, value, *flags in o[field]:
                    change = locus(key, old)
                    if field == "traps":
                        change["why"] = value
                    else:
                        change["new"] = [value] if isinstance(value, str) else list(value)
                        change["variant"] = bool(flags)
                    d[field].append(change)
            for field in ("comment", "proof"):
                d[field] = locus(o[field]) if o[field] else None
            if o["calculation"]:
                op, inputs, expected, unit = o["calculation"]
                d["calculation"] = {"op": op, "inputs": [locus(key, old) | {"use": use} for key, old, use in inputs],
                                    "expected": expected, "unit": unit}
            if o["depends"]:
                before, key, old, new = o["depends"]
                d["depends"] = {"before": before, "source": locus(key, old), "new": new}
            all_items.append(d)
        (out / "피드백.txt").write_text("\n".join(self.feedback) + "\n", encoding="utf-8")
        counts = {"paragraphs": sum(b.kind in {"heading", "caption", "para"} for b in doc.blocks),
                  "tables": self.tables, "footnotes": len(self.notes), "comments": len(doc.comments)}
        dump(out / "정답.json", {"case": self.no, "title": self.title, "pages": self.pages, "counts": counts, "opinions": all_items})


def main():
    from .manuscripts import PAPERS
    from .oracle import load

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT)
    args = parser.parse_args()
    for builder in PAPERS:
        paper = builder()
        paper.write(args.out)
        doc = load(args.out / str(paper.no))
        print(f"{paper.no}. {paper.title}: {doc.gold['counts']} / 의견 {len(doc.gold['opinions'])}")


if __name__ == "__main__":
    main()
