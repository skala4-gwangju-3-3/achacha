"""브라우저에서의 우회 시험: 어디에서 온 글이든 화면과 파일에 글자 그대로 남고 실행되지 않는다."""
import io
import os
import queue
import re
import subprocess
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import pytest
from helpers import MANUSCRIPT, W, download, expect, key, text

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]


def payload(name):
    """serve_bypass.payload와 같은 글. 실행되면 window.__뚫림_<이름>이 생긴다."""
    return f'<img src=x onerror="window.__뚫림_{name}=true"><script>window.__뚫림_{name}=true</script> javascript:window.__뚫림_{name}=true'


@pytest.fixture
def server(tmp_path):
    """conftest의 server 대신 스크립트를 섞어 내는 가짜 모델 서버를 띄운다. ui 픽스처는 그대로 쓴다."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if k in os.environ}
    env.update(HOME=str(tmp_path), TMPDIR=str(tmp_path), PYTHONUNBUFFERED="1", PYTHONUTF8="1")
    command = [str(ROOT / ".venv/bin/python"), str(Path(__file__).with_name("serve_bypass.py")), "--port", "0"]
    lines = queue.Queue()
    with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8") as process:
        def collect():
            for line in process.stdout:
                if match := re.search(r"브라우저에서 여세요: (http://127\.0\.0\.1:\d+)", line):
                    lines.put(match[1])
            lines.put(None)

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            origin = lines.get(timeout=10)
            assert origin and urlsplit(origin).port not in (8871, 8872, 8873)
            yield origin
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            reader.join(timeout=5)


def manuscript():
    """예시 원고 끝에 본문·표·각주·메모를 덧붙인 지어낸 원고. (바이트, 고칠 문단 번호)"""
    import docx

    d = docx.Document(str(MANUSCRIPT))
    at = len(d.element.body.findall(W + "p"))  # 새 문단의 번호
    target = d.add_paragraph("여기의 바꿀말 하나를 고칩니다.")
    d.add_paragraph("본문 " + payload("body"))
    d.add_paragraph("모델이 옮길 글 " + payload("edit"))
    d.add_table(1, 1).cell(0, 0).text = "표 " + payload("table")
    d.add_comment(target.runs, "메모 여쭤 " + payload("comment"), "지어낸 교수")
    noted = d.add_paragraph("각주가 달린 문장입니다.")
    ref = noted.add_run()._r
    mark = ref.makeelement(W + "footnoteReference", {W + "id": "1"})
    ref.append(mark)
    out = io.BytesIO()
    d.save(out)
    with zipfile.ZipFile(out) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    note = payload("footnote").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    parts["word/footnotes.xml"] = f'<w:footnotes xmlns:w="{W[1:-1]}"><w:footnote w:id="1"><w:p><w:r><w:t>{note}</w:t></w:r></w:p></w:footnote></w:footnotes>'.encode()
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(b"</Types>", b'<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>')
    rels = "word/_rels/document.xml.rels"
    parts[rels] = parts[rels].replace(b"</Relationships>", b'<Relationship Id="rIdNote" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/></Relationships>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, data in parts.items():
            z.writestr(n, data)
    return out.getvalue(), f"p{at}"


def not_executed(page):
    """심어 둔 글이 요소나 스크립트가 되지 않았다."""
    page.wait_for_timeout(100)
    found = page.evaluate("""() => ({
      ran: Object.keys(window).filter((k) => k.startsWith('__뚫림')),
      made: [...document.querySelectorAll('img[src="x"], [onerror], [onload], iframe, a[href^="javascript:" i]')].map((e) => e.outerHTML),
      inline: [...document.scripts].filter((s) => !s.src).map((s) => s.textContent),
      blocked: window.__csp || [],
    })""")
    assert found == {"ran": [], "made": [], "inline": [], "blocked": []}


def upload(page, data, name, feedback):
    page.evaluate("() => document.addEventListener('securitypolicyviolation', (e) => (window.__csp ||= []).push(e.violatedDirective))")
    page.locator("#file").set_input_files({"name": name, "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "buffer": data})
    page.locator("#feedback").fill(feedback)
    page.locator("#consent").check()
    page.locator("#submit").click()


def test_원고_피드백_이름_답_모델_글_기억한_것의_스크립트는_글자로만_보인다(ui, tmp_path):
    page, _ = ui
    data, target = manuscript()
    name = '<img src=x onerror="window.__뚫림_filename=true">.docx'
    lesson = "기억 " + payload("lesson")
    page.evaluate("(x) => localStorage.setItem('doejipi.lessons', JSON.stringify([x]))", lesson)
    feedback = "\n".join([f"용어를 고치세요 자리={target} " + payload("feedback"), "여쭤볼 것을 정리하세요.", "직접 확인하세요."])
    upload(page, data, name, feedback)
    expect(page.locator("#to-finish")).to_be_enabled(timeout=15000)
    opinions = page.locator("#opinions .op")
    expect(opinions).to_have_count(5)  # 피드백 셋, 덧붙인 메모, 예시에 있던 메모

    expect(page.locator("#bar-file")).to_have_text(name)
    for part in ("body", "table", "footnote"):
        expect(page.locator("#paper")).to_contain_text(payload(part))
    expect(page.locator("#opinions")).to_contain_text(payload("feedback"))
    expect(page.locator("#opinions")).to_contain_text(payload("comment"))
    not_executed(page)

    detail = page.locator("#detail-body")
    key(page, "op-o1").click()
    for part in ("reason", "edit"):
        expect(detail).to_contain_text(payload(part))
    detail.locator("details.log").evaluate("(d) => (d.open = true)")
    expect(detail.locator("details.log")).to_contain_text(payload("memo"))
    not_executed(page)

    key(page, "op-o2").click()
    for part in ("askreason", "question", "choiceA"):
        expect(detail).to_contain_text(payload(part))
    answer = "교수 답 " + payload("professor")
    key(page, "say-professor").click()
    page.locator("#compose-text").fill(answer)
    page.locator("#compose-text").press("Tab")
    page.locator("#detail-act form button[type=submit]").click()
    key(page, "op-o2").click()
    expect(detail.locator(".answers")).to_contain_text(answer, timeout=8000)
    not_executed(page)

    key(page, "op-o3").click()
    for part in ("student", "todo"):
        expect(detail).to_contain_text(payload(part))
    told = "알려 줌 " + payload("told")
    key(page, "say-student").click()
    page.locator("#compose-text").fill(told)
    page.locator("#detail-act form button[type=submit]").click()
    key(page, "op-o3").click()
    expect(detail.locator(".answers")).to_contain_text(told, timeout=8000)
    not_executed(page)

    page.locator("#memory").click()
    expect(page.locator("#lesson-list textarea")).to_have_value(lesson)
    not_executed(page)
    page.keyboard.press("Escape")

    key(page, "op-o1").click()
    key(page, "yes").click()
    page.locator("#to-finish").click()
    expect(page.locator("#finish")).to_contain_text(payload("todo"))
    not_executed(page)
    key(page, "make").click()
    expect(page.locator("#finish-title")).to_have_text("파일을 만들었습니다", timeout=10000)
    revised, report = (download(page, kind, tmp_path) for kind in ("revised", "report"))
    not_executed(page)

    with zipfile.ZipFile(revised) as z:
        added = [text(e, accept=True) for e in ET.fromstring(z.read("word/document.xml")).iter(W + "ins")]
    assert any(payload("edit") in x for x in added), added
    with zipfile.ZipFile(report) as z:
        body = z.read("word/document.xml")
        rels = b"".join(z.read(n) for n in z.namelist() if n.endswith(".rels"))
    written = text(ET.fromstring(body), accept=True).replace("\u2060", "")
    for part in ("feedback", "edit", "todo", "question"):
        assert payload(part) in written, part
    assert b"TargetMode" not in rels and not any(tag in body for tag in (b"w:hyperlink", b"w:instrText", b"w:fldSimple"))


def test_다른_사이트의_POST_한_번으로는_실행이_시작되지_않는다(browser, server, tmp_path):
    """다른 출처(다른 포트)의 페이지가 사전 확인 없는 text/plain POST를 보낸다. 본문은 지어낸 두 번째 요청이다."""
    import base64
    import json

    class Evil(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<p>다른 사이트</p>".encode())

    other = ThreadingHTTPServer(("127.0.0.1", 0), Evil)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    body = json.dumps({"name": "남의원고.docx", "file": base64.b64encode(MANUSCRIPT.read_bytes()).decode(), "feedback": "직접 확인하세요.", "consent": True})
    smuggled = f"POST /api/runs HTTP/1.1\r\nHost: {urlsplit(server).netloc}\r\nX-Doejipi: 1\r\nContent-Length: {len(body.encode())}\r\n\r\n{body}"
    try:
        with browser.new_context(service_workers="block") as context:
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{other.server_address[1]}/")
            page.evaluate("([url, body]) => fetch(url, {method: 'POST', mode: 'no-cors', headers: {'Content-Type': 'text/plain'}, body}).catch(() => {})", [server + "/x", smuggled])
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and not list(tmp_path.glob("doejipi-*/*/원고.docx")):
                page.wait_for_timeout(100)
        assert not list(tmp_path.glob("doejipi-*/*/원고.docx"))
    finally:
        other.shutdown()
        other.server_close()
