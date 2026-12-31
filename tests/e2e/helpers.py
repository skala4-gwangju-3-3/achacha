"""공통 화면 동작과 제품 코드에 의존하지 않는 DOCX 검사."""
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

MANUSCRIPT = Path(__file__).resolve().parents[2] / "example/캡스톤_보고서.docx"
ALIGN = "분석 인원이 표와 본문이 다릅니다. 표에 맞추세요."
TERM = "'웨이팅 시간'을 '대기 시간'으로 고치세요."
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def expect(locator):
    from playwright.sync_api import expect as playwright_expect

    return playwright_expect(locator)


def key(page, name):
    return page.locator(f'[data-key="{name}"]')


def opinion(page, number):
    return key(page, f"op-o{number}")


def settled(page, count=6, timeout=10000):
    expect(page.locator("#opinions .op")).to_have_count(count, timeout=timeout)
    expect(page.locator("#to-finish")).to_be_enabled(timeout=timeout)


def skip_example(page):
    page.locator("#example").click()
    page.locator("#skip").click()
    settled(page)


def approve_one(page, *, tap=False):
    yes = key(page, "yes")
    expect(yes).to_have_text("승인하기")
    (yes.tap if tap else yes.click)()
    expect(opinion(page, 1)).to_contain_text("승인함")


def erase(page):
    page.locator("#erase").click()
    dialog = page.locator("#leave")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="지우고 처음으로").click()
    expect(page.locator("#example")).to_be_visible()
    expect(page.locator("#work")).to_be_hidden()


def download(page, kind, destination, *, tap=False):
    link = key(page, f"file-{kind}")
    with page.expect_download(timeout=6000) as event:
        (link.tap if tap else link.click)()
    file = event.value
    path = destination / file.suggested_filename
    file.save_as(path)
    assert file.failure() is None and path.stat().st_size > 0
    return path


def finish_and_download(page, path, count, *, approved=1, tap=False):
    def click(locator):
        (locator.tap if tap else locator.click)()

    click(page.locator("#to-finish"))
    expect(page.locator("#finish-title")).to_have_text(f"의견 {count}개 가운데 {approved}개를 반영합니다")
    click(key(page, "make"))
    expect(page.locator("#finish-title")).to_have_text("파일을 만들었습니다", timeout=8000)
    return tuple(download(page, kind, path, tap=tap) for kind in ("revised", "report"))


def word_parts(file):
    with ZipFile(file) as z:
        assert z.testzip() is None
        assert "[Content_Types].xml" in z.namelist()
        parts = {n: ET.fromstring(z.read(n)) for n in z.namelist()
                 if re.fullmatch(r"word/(document|footnotes|endnotes|header\d+|footer\d+)\.xml", n)}
    assert parts["word/document.xml"].tag == W + "document"
    return parts


def text(node, accept):
    if node.tag == W + ("del" if accept else "ins"):
        return ""
    if node.tag in (W + "t", W + "delText"):
        return node.text or ""
    if node.tag in (W + "tab", W + "br", W + "cr"):
        return "\t" if node.tag == W + "tab" else "\n"
    return "".join(text(child, accept) for child in node)


def paragraphs(element, accept):
    return [text(p, accept) for p in element.iter(W + "p")]


def verify_word_files(revised, report, *, unapproved):
    assert revised.suffix == report.suffix == ".docx"
    assert revised.name.endswith("_수정본.docx") and report.name.endswith("_수정대조표.docx")
    original, changed = word_parts(MANUSCRIPT), word_parts(revised)
    assert changed.keys() == original.keys()
    revisions = [(n, x) for n, part in changed.items() for x in part.iter() if x.tag in (W + "ins", W + "del")]
    assert Counter(x.tag for _, x in revisions) == {W + "ins": 2, W + "del": 2}
    assert {x.get(W + "author") for _, x in revisions} == {"아차차(학생 승인)"}
    assert {n for n, _ in revisions} == {"word/document.xml"}
    for name, part in original.items():
        before = paragraphs(part, accept=True)
        assert paragraphs(changed[name], accept=False) == before, f"거절한 글이 원본과 다릅니다: {name}"
        expected = [p.replace("학생 120명을 분석", "학생 118명을 분석")
                      .replace("학생 백이십 명의 응답", "학생 백십팔 명의 응답") for p in before]
        if name == "word/document.xml":
            assert sum(a != b for a, b in zip(before, expected)) == 2
        assert paragraphs(changed[name], accept=True) == expected, f"승인한 두 고침 외 차이: {name}"
    report_doc = word_parts(report)["word/document.xml"]
    rows = [text(row, accept=True).replace("\u2060", "") for row in report_doc.iter(W + "tr")]
    assert any(ALIGN in row and "120명" in row and "118명" in row and "고침" in row for row in rows), rows
    assert any(unapproved in row and "수정안을 반영하지 않음" in row for row in rows), rows
