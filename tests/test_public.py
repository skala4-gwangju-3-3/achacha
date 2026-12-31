"""공개 서버일 때만 달라지는 것: 받는 주소, 한도, 안내."""

import base64
import http.client
import io
import json
import threading
import time
import zipfile

import pytest
from test_pipeline import FEEDBACK, src  # noqa: F401
from test_server import Both

from doejipi import server as S
from doejipi.docx_read import read_docx

HOST = "achacha.example"


@pytest.fixture
def public(monkeypatch):
    for name in ("VERCEL_PROJECT_PRODUCTION_URL", "ACHACHA_BUDGET", "ACHACHA_TOTAL_BUDGET", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ACHACHA_PUBLIC", "1")
    monkeypatch.setenv("ACHACHA_HOSTS", f" {HOST}, second.example ")
    monkeypatch.setenv("VERCEL_URL", "one-deploy.vercel.app")
    app = S.public_app()
    srv = S.serve(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
        c.request(method, path, json.dumps(body) if body is not None else None, {"Host": HOST, "X-Doejipi": "1", **headers})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data) if "/json" in r.headers["Content-Type"] else data

    call.port = srv.server_address[1]
    yield app, call
    srv.shutdown()
    srv.server_close()
    app.close()


def test_알려_준_주소만_받는다(public):
    _, call = public
    for host in (HOST, "second.example", "one-deploy.vercel.app"):
        assert call("GET", "/", Host=host)[0] == 200
    for host in ("evil.example", f"{HOST}.evil.example", f"127.0.0.1:{call.port}", f"localhost:{call.port}", ""):
        assert call("GET", "/", Host=host)[0] == 403


def test_주소를_하나도_모르면_모두_막는다(public, monkeypatch):
    app, call = public
    monkeypatch.setattr(app, "hosts", frozenset())
    assert call("GET", "/")[0] == call("GET", "/", Host="")[0] == 403


def test_다른_사이트의_요청은_막는다(public):
    app, call = public
    for path in ("/api/runs", "/api/runs/now/finalize"):
        for origin in ("https://evil.example", f"http://{HOST}", "https://second.example", "null"):
            assert call("POST", path, {"example": True}, Origin=origin)[0] == 403
        assert call("POST", path, {"example": True}, Origin=f"https://{HOST}", **{"X-Doejipi": "0"})[0] == 403
    assert not list(app.home.iterdir())


def lines(call, path, body):
    status, data = call("POST", path, body, Origin=f"https://{HOST}")
    assert status == 200, data
    return [json.loads(x) for x in data.splitlines()]


def empty(app):
    """답을 다 보낸 바로 뒤에 지운다."""
    for _ in range(100):
        if not app.runs and not list(app.home.iterdir()):
            return
        time.sleep(0.05)
    pytest.fail("원고가 남아 있다")


def results(sent):
    return {e["result"]["id"]: e["result"] for got in sent for e in got["events"] if e["type"] == "result"}


def test_예시를_요청마다_다른_서버에서_이어도_파일까지_나온다(public):
    first, call = public
    sent = lines(call, "/api/runs", {"example": True})
    assert not sent[-1]["busy"] and sent[-1]["events"][-1]["type"] == "idle"
    seen, state = results(sent), sent[-1]["state"]
    for i, given in first._example()["script"].items():
        first.close()  # 앞의 요청을 받은 서버에는 아무것도 남아 있지 않다
        first.home.mkdir()
        what = "recount" if "values" in given else "say"
        if "values" in given:
            assert lines(call, "/api/runs/now/sheet", {"example": True, "file": state, "opinion": i})[0]["rows"]
        sent = lines(call, f"/api/runs/now/{what}", {"example": True, "file": state, "opinion": i, **given})
        assert sent[-1]["events"][-1]["type"] == "idle", sent[-1]["events"][-1]
        seen, state = {**seen, **results(sent)}, sent[-1]["state"]
    approved = {i: r["version"] for i, r in seen.items() if r["status"] in ("fix", "already")}
    made = lines(call, "/api/runs/now/finalize", {"example": True, "file": state, "approved": approved})[0]
    assert made["edits"] > 0
    for data in made["files"].values():
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(data))) as z:
            assert z.testzip() is None and "word/document.xml" in z.namelist()
    empty(first)


def test_내_원고는_동의와_상태가_있어야_이어_간다(public):
    app, call = public
    state = lines(call, "/api/runs", {"example": True})[-1]["state"]
    for body in ({"file": state}, {"file": "", "consent": True}, {"file": "AAAA", "consent": True}, {"example": True}):
        status, got = call("POST", "/api/runs/now/finalize", {"approved": {}, **body})
        assert status in (400, 409) and got["error"]
    assert call("POST", "/api/runs/now/nothing", {"example": True, "file": state})[0] == 404
    empty(app)


@pytest.mark.parametrize(("one", "total", "want"), [
    (None, None, (1.0, 3.0)), ("0.5", "2", (0.5, 2.0)), ("0", "0", (0.0, 0.0)),
    ("nan", "inf", (1.0, 3.0)), ("-1", "많이", (1.0, 3.0)), ("", " ", (1.0, 3.0)),
])
def test_한도를_환경변수로_받는다(monkeypatch, one, total, want):
    monkeypatch.setenv("ACHACHA_PUBLIC", "1")
    for name, value in (("ACHACHA_BUDGET", one), ("ACHACHA_TOTAL_BUDGET", total)):
        monkeypatch.delenv(name, raising=False) if value is None else monkeypatch.setenv(name, value)
    app = S.public_app()
    try:
        assert (app.budget, app.total.limit) == want
        assert app.total.spent_out == S.PUBLIC_SPENT
    finally:
        app.close()


def test_내_컴퓨터에서는_달라지지_않는다(monkeypatch):
    monkeypatch.delenv("ACHACHA_PUBLIC", raising=False)
    monkeypatch.setenv("ACHACHA_HOSTS", HOST)
    app = S.App("gpt-test")
    try:
        state = app.state()
        assert "public" not in state and state["max_mb"] == S.MAX_MB
        assert not app.hosts and app.total.spent_out == S.TOTAL_SPENT
    finally:
        app.close()


def test_공개_서버의_설정(public):
    _, call = public
    config = call("GET", "/api/config")[1]
    assert config["public"] is True and config["max_mb"] == S.PUBLIC_MB and config["needs_key"] is True


def test_내_원고도_이어서_풀고_쓴_금액을_이어_간다(public, src, monkeypatch):  # noqa: F811
    app, call = public
    monkeypatch.setattr(S, "OpenAIModel", lambda name, budget, key=None: Both(read_docx(src)))
    body = {"name": "원고.docx", "file": base64.b64encode(src.read_bytes()).decode(), "feedback": FEEDBACK, "consent": True}
    assert call("POST", "/api/runs", {**body, "consent": False})[0] == 400
    big = base64.b64encode(b"0" * (S.PUBLIC_MB * 1024 * 1024 + 1)).decode()
    status, got = call("POST", "/api/runs", {**body, "file": big})
    assert status == 413 and "3MB" in got["error"]
    sent = lines(call, "/api/runs", body)
    seen, state = results(sent), sent[-1]["state"]
    assert seen
    spent = json.loads(zipfile.ZipFile(io.BytesIO(base64.b64decode(state))).read("상태.json"))["cost"]
    assert spent > 0
    i = next(iter(seen))
    sent = lines(call, "/api/runs/now/say", {"file": state, "consent": True, "opinion": i, "by": "professor", "text": "표에 맞추세요."})
    again = json.loads(zipfile.ZipFile(io.BytesIO(base64.b64decode(sent[-1]["state"]))).read("상태.json"))
    assert results(sent)[i]["version"] > seen[i]["version"] and again["cost"] > spent
    opened = lines(call, "/api/runs/open", {"file": sent[-1]["state"], "consent": True})
    assert set(results(opened)) == set(seen) and opened[-1]["state"]
    empty(app)
