import base64
import http.client
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import docx
import pytest
from samples import survey
from test_docx import add_part, p, r
from test_flow import fresh
from test_pipeline import FEEDBACK, Scripted, src, text_of  # noqa: F401

from doejipi import flow
from doejipi import server as S
from doejipi.docx_read import read_docx
from doejipi.models import OpenAIModel, Reply
from doejipi.review import Objection
from doejipi.schema import FIX, DocComment, Edit, Opinion, Result, Source, Submission, Unread


class Both(Scripted):
    """풀 때는 정해 둔 제출을 하고, 검토할 때는 원고를 본 뒤 지적이 없다고 한다."""

    def complete(self, system, messages):
        if not system.startswith("너는 검토자다"):
            return super().complete(system, messages)
        last, answered = messages[-1]["content"], any("<검토할 답>" in m["content"] for m in messages)
        looking = len(messages) == 1 or "<검토할 답>" in last
        end = {"note": "", "objections": []} if answered else {"note": "", "ways": ["의견대로 고칩니다."], "basis": None}
        return Reply(json.dumps({"note": "", "calls": [{"tool": "outline", "args": {}}]} if looking else end), cost=0.01)


@pytest.fixture
def web(monkeypatch, src):  # noqa: F811
    monkeypatch.setattr(S, "OpenAIModel", lambda name, budget, key=None: Both(read_docx(src)))
    app = S.App("gpt-test")
    srv = S.serve(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def call(method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        c.request(method, path, json.dumps(body) if body is not None else None, {"X-Doejipi": "1", **headers})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if "json" in r.headers["Content-Type"] else data), r.headers

    yield app, call
    srv.shutdown()
    srv.server_close()
    app.close()


def upload(src, **kw):  # noqa: F811
    return {"name": "원고.docx", "file": base64.b64encode(src.read_bytes()).decode(), "feedback": FEEDBACK, "consent": True, **kw}


def finish(call, run_id, after=0):
    events = []
    while True:
        _, got, _ = call("GET", f"/api/runs/{run_id}/events?after={after}")
        events += got["events"]
        after = got["next"]
        if not got["busy"] and not got["events"]:
            return events


def latest(events):
    """의견마다 마지막 결과."""
    return {e["result"]["id"]: e["result"] for e in events if e["type"] == "result"}


def test_같은_작업의_재시도는_같은_예산을_쓴다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    budgets = []

    def connect(name, budget):
        budgets.append(budget)
        return Both(read_docx(src))

    monkeypatch.setattr(S, "connect", connect)
    status, made, _ = call("POST", "/api/runs", upload(src))
    assert status == 201
    run_id = made["id"]
    after = len(finish(call, run_id))
    assert call("POST", f"/api/runs/{run_id}/say", {"opinion": "o1", "by": "returned", "text": "다시 봐 주세요."})[0] == 202
    assert finish(call, run_id, after)[-1]["type"] == "idle"
    assert len(budgets) == 4 and all(b is budgets[0] for b in budgets)


def test_올리고_승인하고_받고_지운다(web, src):  # noqa: F811
    app, call = web
    status, made, _ = call("POST", "/api/runs", upload(src))
    assert status == 201
    events = finish(call, made["id"])
    assert events[0]["type"] == "document" and events[0]["reviewer"] == "fake" and events[-1]["type"] == "idle"
    got, settled = latest(events), events[-2]
    fix, student = got["o1"], got["o2"]
    assert fix["status"] == "fix" and fix["edits"][0]["sources"][0]["where"].startswith("표 1.")
    assert {s["answer"] for s in fix["spots"]} == {"keep"} and student["todos"]
    assert fix["reviewed"] and fix["version"] == 1 and student["reanalysis"] and not fix["reanalysis"]
    assert settled["type"] == "settled" and settled["order"] == ["o2", "o1"] and settled["cost"] > 0
    assert [(x["before"], x["after"]) for x in settled["links"]] == [("o2", "o1")]

    base = f"/api/runs/{made['id']}"
    assert call("GET", base + "/files/revised")[0] == 404
    assert call("POST", base + "/finalize", {"approved": {"o2": 1}})[0] == 409  # 학생이 할 일은 승인할 수 없다
    assert call("POST", base + "/finalize", {"approved": {"o1": 9}})[0] == 409  # 보지 않은 판은 승인할 수 없다
    assert call("POST", base + "/finalize", {"approved": ["o1"]})[0] == 400
    assert call("POST", base + "/finalize", {"approved": {"o1": 1}})[1]["edits"] == 2
    for kind in ("revised", "report", "resume"):
        status, data, headers = call("GET", f"{base}/files/{kind}")
        assert status == 200 and data[:2] == b"PK" and "filename*=UTF-8" in headers["Content-Disposition"]

    home = app.runs[made["id"]].home
    assert home.exists() and call("DELETE", base)[0] == 200
    assert not home.exists() and call("GET", base + "/events")[0] == 404


def test_답을_받아_이어서_풀고_다시_계산한_값을_넣는다(web, src):  # noqa: F811
    app, call = web
    base = f"/api/runs/{call('POST', '/api/runs', upload(src))[1]['id']}"
    run = app.runs[base.rsplit("/", 1)[1]]
    after = len(finish(call, run.id))
    assert call("POST", base + "/say", {"opinion": "o1", "by": "returned", "text": " "})[0] == 400
    assert call("POST", base + "/say", {"opinion": "o9", "by": "returned", "text": "x"})[0] == 409
    assert call("POST", base + "/say", {"opinion": "o1", "by": "returned", "text": "다시 봐 주세요."})[0] == 202
    events = finish(call, run.id, after)
    assert latest(events)["o1"]["version"] == 2 and latest(events)["o1"]["answers"] == [{"by": "returned", "text": "다시 봐 주세요.", "about": "o1", "values": []}]
    after += len(events)

    assert call("GET", base + "/sheet?opinion=o1")[0] == 409
    rows = call("GET", base + "/sheet?opinion=o2")[1]["rows"]
    assert rows[0]["is_count"] and rows[0]["old"] == "118" and any(r["derived"] for r in rows)
    values = fresh(run.flow, "o2")
    status, got, _ = call("POST", base + "/recount", {"opinion": "o2", "values": {**values, rows[0]["id"]: "백"}})
    assert status == 422 and list(got["rows"]) == [rows[0]["id"]]
    assert call("POST", base + "/recount", {"opinion": "o2", "values": {**values, rows[0]["id"]: "117"}})[0] == 409  # 합계가 맞지 않는다
    assert call("POST", base + "/recount", {"opinion": "o2", "values": values})[0] == 202
    events = finish(call, run.id, after)
    got = latest(events)["o2"]
    assert got["status"] == "fix" and got["recounted"] and got["reanalysis"] is False
    kinds = {s["kind"] for e in got["edits"] for s in e["sources"]}
    assert kinds == {"answer", "calc"} and {s["where"] for e in got["edits"] for s in e["sources"]} == {"학생이 알려 준 값", "계산"}
    assert call("GET", base + "/sheet?opinion=o2")[1]["rows"] == rows  # 값을 고쳐 넣을 수 있게 처음 표를 다시 준다


def test_이어하기_파일로_다시_연다(web, src):  # noqa: F811
    app, call = web
    run_id = call("POST", "/api/runs", upload(src))[1]["id"]
    first = finish(call, run_id)
    data = call("GET", f"/api/runs/{run_id}/files/resume")[1]
    call("DELETE", f"/api/runs/{run_id}")
    body = {"file": base64.b64encode(data).decode()}
    assert call("POST", "/api/runs/open", body)[0] == 400  # 다시 보내는 데에도 동의가 있어야 한다
    status, made, _ = call("POST", "/api/runs/open", {**body, "consent": True})
    again = finish(call, made["id"])
    assert status == 201 and again[0]["document"]["name"] == "원고.docx" and latest(again) == latest(first)
    assert call("POST", f"/api/runs/{made['id']}/finalize", {"approved": {"o1": 1}})[1]["edits"] == 2
    left = len(list(app.home.iterdir()))
    status, got, _ = call("POST", "/api/runs/open", {"file": base64.b64encode(b"PK").decode(), "consent": True})
    assert status == 409 and "이어하기 파일을 읽지 못했습니다" in got["error"] and len(list(app.home.iterdir())) == left


def test_처리하는_동안에는_다른_일을_받지_않는다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    gate, real = threading.Event(), Both.complete
    monkeypatch.setattr(Both, "complete", lambda self, system, messages: gate.wait(10) and real(self, system, messages))
    base = f"/api/runs/{call('POST', '/api/runs', upload(src))[1]['id']}"
    try:
        for what, body in (("retry", {"opinion": "o1"}), ("finalize", {"approved": {}})):
            assert call("POST", f"{base}/{what}", body)[0] == 409
        assert call("GET", base + "/files/resume")[0] == 409
    finally:
        gate.set()
    finish(call, base.rsplit("/", 1)[1])


@pytest.fixture
def recorded_example(web, src, tmp_path, monkeypatch):  # noqa: F811
    """현재 지시문으로 만든 가짜 답을 실제 녹화·재생 경로로 돌린다."""
    example = tmp_path / "example"
    (example / "replies").mkdir(parents=True)
    (example / "캡스톤_보고서.docx").write_bytes(src.read_bytes())
    (example / "피드백.txt").write_text(FEEDBACK, "utf-8")
    recorder = S.App("gpt-test", record=example / "replies")
    run = recorder.start(upload(src, name="캡스톤_보고서.docx"))
    while run.busy:
        time.sleep(0.02)
    script = {"o1": {"by": "returned", "text": "다시 봐 주세요."}, "o2": {"values": fresh(run.flow, "o2")}}
    run.flow.say(recorder.team(run), "o1", **script["o1"])
    run.flow.recount(recorder.team(run), "o2", script["o2"]["values"])
    want = {i: x.result.submission.to_dict() for i, x in run.flow.items.items()}
    recorder.close()
    (example / "script.json").write_text(json.dumps(script), "utf-8")
    (example / "replies" / "setup.json").write_text(json.dumps({"model": "fake", "reviewer": "fake", "lessons": []}), "utf-8")
    monkeypatch.setattr(S, "EXAMPLE", example)
    return script, want


def test_예시가_차면_쉬는_것_중_가장_오래_손대지_않은_예시를_지운다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    monkeypatch.setattr(S.Flow, "run", lambda *_: None)

    def start(body):
        status, got, _ = call("POST", "/api/runs", body)
        assert status == 201
        assert finish(call, got["id"])[-1]["type"] == "idle"
        return app.runs[got["id"]]

    live = start(upload(src))
    examples = [start({"example": True}) for _ in range(S.MAX_REPLAYS)]
    assert list(app.runs.values()) == [live, *examples]
    with examples[0].quiet():  # 첫 예시가 작업 중이면 쉬는 예시 중 마지막 요청이 가장 이른 것은 두 번째다.
        new = start({"example": True})
    removed = examples[1]
    assert list(app.runs.values()) == [live, examples[0], *examples[2:], new]
    assert removed.deleted and not removed.home.exists()
    assert call("GET", f"/api/runs/{removed.id}/events")[:2] == (404, {"error": "이미 지웠거나 없는 원고입니다."})
    start({"example": True})
    assert examples[0].deleted and not examples[0].home.exists()


def test_첫_예시를_다시_조회하면_두_번째_예시를_지운다(web, monkeypatch):
    app, call = web
    monkeypatch.setattr(S, "MAX_REPLAYS", 3)
    monkeypatch.setattr(S.Flow, "run", lambda *_: None)

    def start():
        status, got, _ = call("POST", "/api/runs", {"example": True})
        assert status == 201
        assert finish(call, got["id"])[-1]["type"] == "idle"
        return got["id"]

    first, second, third = [start() for _ in range(S.MAX_REPLAYS)]
    assert call("GET", f"/api/runs/{first}/events")[0] == 200
    new = start()
    assert set(app.runs) == {first, third, new}
    assert call("GET", f"/api/runs/{second}/events")[0] == 404


def test_예시를_동시에_시작해도_상한을_넘지_않고_실제_원고는_두_개까지_받는다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    release = threading.Event()
    monkeypatch.setattr(S, "MAX_REPLAYS", 3)
    monkeypatch.setattr(S.Flow, "run", lambda *_: release.wait(20))
    ready = threading.Barrier(6)

    def start(_):
        ready.wait(5)
        return call("POST", "/api/runs", {"example": True})[:2]

    try:
        with ThreadPoolExecutor(max_workers=ready.parties) as pool:
            responses = list(pool.map(start, range(ready.parties)))
        assert sorted(status for status, _ in responses) == [201] * 3 + [429] * 3
        assert all(body == {"error": S.ALL_BUSY} for status, body in responses if status == 429)
        assert len(app.runs) == len(list(app.home.iterdir())) == S.MAX_REPLAYS
        # 최근 조회 여부와 무관하게 모두 작업 중이면 자리를 내주지 않는다.
        first = next(iter(app.runs))
        assert call("GET", f"/api/runs/{first}/events")[0] == 200
        assert call("POST", "/api/runs", {"example": True})[:2] == (429, {"error": S.ALL_BUSY})
        assert [call("POST", "/api/runs", upload(src))[0] for _ in range(3)] == [201, 201, 429]
        assert sum(run.replay for run in app.runs.values()) == S.MAX_REPLAYS
    finally:
        release.set()
        for run in app.runs.values():
            finish(call, run.id)


def test_예시는_준비한_답으로만_이어진다(web, recorded_example, monkeypatch):
    """저장한 답을 되돌려 보여 주는 예시: 처음부터, 돌려보내기, 다시 계산한 값, 파일까지."""
    script, want = recorded_example
    monkeypatch.setattr(Both, "complete", lambda *_: pytest.fail("예시는 모델을 부르지 않는다"))

    app, call = web
    app.pace = 0
    assert call("GET", "/api/state")[1]["example"]["script"] == script
    base = f"/api/runs/{call('POST', '/api/runs', {'example': True})[1]['id']}"
    run_id = base.rsplit("/", 1)[1]
    assert finish(call, run_id)[0]["replay"]
    status, got, _ = call("POST", base + "/say", {"opinion": "o1", "by": "returned", "text": "다른 말"})
    assert status == 409 and "준비한 답" in got["error"]
    for what, body in (("say", {"opinion": "o1", **script["o1"]}), ("recount", {"opinion": "o2", **script["o2"]})):
        assert call("POST", f"{base}/{what}", body)[0] == 202
        assert finish(call, run_id)[-1]["type"] == "idle"
    assert {i: x.result.submission.to_dict() for i, x in app.runs[run_id].flow.items.items()} == want


def test_예시의_과정을_건너뛰어도_기록과_답이_같다(web, src, recorded_example, monkeypatch):  # noqa: F811
    app, call = web
    app.pace = 0
    run_id = call("POST", "/api/runs", {"example": True})[1]["id"]
    whole = finish(call, run_id)
    app.pace = 1000  # 건너뛰지 않으면 끝나지 않는다
    monkeypatch.setattr(S, "LONGEST", 1000)
    run_id = call("POST", "/api/runs", {"example": True})[1]["id"]
    assert call("POST", f"/api/runs/{run_id}/skip", {})[0] == 202
    fast = finish(call, run_id)
    assert latest(fast) == latest(whole) and sum(e["type"] == "step" for e in fast) == sum(e["type"] == "step" for e in whole) > 0
    run_id = call("POST", "/api/runs", upload(src))[1]["id"]
    assert call("POST", f"/api/runs/{run_id}/skip", {})[0] == 409
    finish(call, run_id)
    run_id = call("POST", "/api/runs", {"example": True})[1]["id"]
    assert call("DELETE", f"/api/runs/{run_id}")[0] == 200 and run_id not in app.runs  # 보다가 나가면 기다림도 끝난다


def test_동의와_형식을_확인한다(web, src):  # noqa: F811
    _, call = web
    for body, text in ((upload(src, consent=False), "동의"), (upload(src, name="원고.hwp"), "워드"), (upload(src, file="!!"), "받지 못했습니다"), (upload(src, file=base64.b64encode(b"x").decode()), "열 수 없습니다"), (upload(src, feedback=" "), "피드백")):
        status, got, _ = call("POST", "/api/runs", body)
        assert status == 400 and text in got["error"]


@pytest.mark.parametrize(("extension", "extra"), [
    ("PDF", " PDF는 워드 원본을 올려 주세요."),
    ("hwp", " 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요."),
    ("hwpx", " 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요."),
    ("txt", ""),
])
def test_파일_확장자에_맞춰_안내한다(web, src, extension, extra):  # noqa: F811
    _, call = web
    status, got, _ = call("POST", "/api/runs", upload(src, name=f"원고.{extension}"))
    assert status == 400 and got["error"] == "워드 파일(.docx)만 받습니다." + extra


@pytest.mark.parametrize("where", ["empty", "header", "table", "footnote"])
def test_본문_표_각주에_읽을_글이_있어야_접수한다(web, tmp_path, monkeypatch, where):
    app, call = web
    path = tmp_path / "원고.docx"
    word = docx.Document()
    word.add_paragraph("  \t \n")
    if where == "header":
        word.sections[0].header.paragraphs[0].text = "머리글은 본문이 아닙니다."
    if where == "table":
        word.add_table(rows=1, cols=1).cell(0, 0).text = "표로 쓴 원고"
    if where == "footnote":
        ref = docx.oxml.OxmlElement("w:footnoteReference")
        ref.set(docx.oxml.ns.qn("w:id"), "2")
        word.add_paragraph().add_run()._r.append(ref)
    word.save(path)
    if where == "footnote":
        add_part(path, "footnotes.xml", ("footnotes", f'<w:footnote w:id="2">{p(r("각주로 쓴 원고"))}</w:footnote>'), "footnotes", "footnotes")
    if where in {"empty", "header"}:
        monkeypatch.setattr(app, "team", lambda *_: pytest.fail("모델 준비 전에 멈춰야 한다"))
    status, got, _ = call("POST", "/api/runs", upload(path))
    if where in {"empty", "header"}:
        assert status == 400 and got["error"] == "원고에 글이 없습니다. 내용이 들어 있는 워드 파일을 올려 주세요."
        assert not app.runs and not list(app.home.iterdir())
    else:
        assert status == 201
        assert any(e["type"] == "opinions" for e in finish(call, got["id"]))


def test_다른_사이트와_다른_파일은_막는다(web):
    _, call = web
    assert call("GET", "/api/state", Host="evil.example")[0] == 403
    assert call("POST", "/api/runs", {}, **{"X-Doejipi": "0"})[0] == 403
    assert call("GET", "/../pyproject.toml")[0] == 404
    assert call("GET", "/")[0] == 200


def test_설정의_피드백_글자_상한을_서버도_지킨다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    status, config, _ = call("GET", "/config")
    assert status == 200 and config["max_feedback_chars"] == 5000 and config["max_opinions"] == 20
    assert call("GET", "/api/config")[1] == config
    with monkeypatch.context() as m:
        m.setattr(app, "team", lambda *_: pytest.fail("길면 모델 준비 전에 멈춘다"))
        status, got, _ = call("POST", "/api/runs", upload(src, feedback="📌" * 5001))
        assert status == 400 and got["error"] == "피드백이 5,000자를 넘습니다. 나눠서 올려 주세요."
        assert not app.runs and not list(app.home.iterdir())
    status, got, _ = call("POST", "/api/runs", upload(src, feedback="가" * 4999 + "📌"))
    assert status == 201
    finish(call, got["id"])


def test_키는_서버의_것만_쓰고_밖으로_내보내지_않는다(web, src, monkeypatch, capfd):  # noqa: F811
    app, call = web
    secret, sent, made = "sk-server-secret", "sk-from-browser", []
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setattr(S, "OpenAIModel", lambda *a, **kw: made.append((a, kw)) or Both(read_docx(src)))
    state = call("GET", "/api/state")[1]
    assert state["needs_key"] is False
    run_id = call("POST", "/api/runs", upload(src, key=sent))[1]["id"]
    seen = [json.dumps([state, finish(call, run_id)], ensure_ascii=False).encode()]
    assert made and all(len(a) == 2 and not kw for a, kw in made)  # 이름과 금액 상한만 넘긴다
    call("POST", f"/api/runs/{run_id}/finalize", {"approved": {"o1": 1}})
    for kind in ("revised", "report", "resume"):
        z = zipfile.ZipFile(io.BytesIO(call("GET", f"/api/runs/{run_id}/files/{kind}")[1]))
        seen += [z.read(n) for n in z.namelist()]
        if kind == "resume":
            inner = zipfile.ZipFile(io.BytesIO(z.read("원고.docx")))
            seen += [inner.read(n) for n in inner.namelist()]
    monkeypatch.setattr(S, "read_docx", lambda _: 1 / 0)
    seen.append(json.dumps(call("POST", "/api/runs", upload(src, key=sent))[1]).encode())
    seen += [f.read_bytes() for f in app.home.rglob("*") if f.is_file()] + ["".join(capfd.readouterr()).encode()]
    assert not [x for x in seen if secret.encode() in x or sent.encode() in x]


def test_서버에_키가_없으면_예시만_된다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    monkeypatch.setattr(S, "OpenAIModel", OpenAIModel)
    monkeypatch.setattr(app, "model", S.MODEL)
    monkeypatch.setattr(app, "reviewer", S.MODEL)
    for value in (None, " "):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False) if value is None else monkeypatch.setenv("OPENAI_API_KEY", value)
        assert call("GET", "/api/state")[1]["needs_key"] is True
        status, got, _ = call("POST", "/api/runs", upload(src, key="sk-from-browser"))
        assert status == 400 and "서버에 OpenAI API 키가 설정되어 있지 않습니다" in got["error"]
    assert list(app.home.iterdir()) == [] and call("POST", "/api/runs", {"example": True})[0] == 201


def test_너무_큰_파일은_받을_수_있는_크기를_알린다(web):
    _, call = web
    assert call("GET", "/api/state")[1]["max_mb"] == S.MAX_MB
    status, got, _ = call("POST", "/api/runs", **{"Content-Length": str(S.MAX_UPLOAD * 2)})
    assert status == 413 and f"{S.MAX_MB}MB까지" in got["error"]


def test_요청에_들어오는_실제_원고_바이트의_상한도_지킨다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    data = src.read_bytes()
    monkeypatch.setattr(S, "MAX_UPLOAD", len(data))
    huge = base64.b64encode(data + b"x").decode()
    status, got, _ = call("POST", "/api/runs", upload(src, file=huge))
    assert status == 413 and got["error"] == "파일이 너무 큽니다. 50MB까지 받습니다."
    assert not app.runs and not list(app.home.iterdir())
    status, got, _ = call("POST", "/api/runs", upload(src))
    assert status == 201
    finish(call, got["id"])


def test_압축을_풀면_너무_큰_이어하기_파일은_열지_않는다(web, src, monkeypatch):  # noqa: F811
    _, call = web
    run_id = call("POST", "/api/runs", upload(src))[1]["id"]
    finish(call, run_id)
    data = call("GET", f"/api/runs/{run_id}/files/resume")[1]
    monkeypatch.setattr(flow, "MAX_UNZIPPED", 1000)
    assert call("POST", "/api/runs/open", {"file": base64.b64encode(data).decode(), "consent": True})[0] == 409


def test_포트가_차_있으면_다음_번호로_연다(web):
    app, _ = web
    first = S.serve(app, 0)
    port = first.server_address[1]
    second = S.serve(app, port, tries=20)
    assert second.server_address[1] > port
    first.server_close()
    second.server_close()


def test_자리_번호를_사람_말로_바꾼다():
    doc = survey()
    assert S.humanize(doc, "p10의 인원") == "3. 결론, 1번째 문단의 인원"
    assert S.humanize(doc, "t1의 합계") == "표 1. 응답자 특성 (N=118)의 합계"
    assert S.humanize(doc, "p<.001, p999") == "p<.001, p999"


def test_모델에게_시키는_말은_학생에게_보이지_않는다():
    doc = survey()
    said = "118은(는) 원고에 인원으로 적힌 적이 없는 값입니다. 인원만 바꾸지 말고 decision을 student로 내고, 할 일을 todos에 적으세요."
    assert S.plain(doc, said) == "118은(는) 원고에 인원으로 적힌 적이 없는 값입니다."
    missing = "아직 답하지 않은 자리가 있습니다. edits로 고치거나, spots에 keep과 이유를 적으세요.\n- p10:4-9 「표에 맞추세요」"
    assert S.plain(doc, missing) == "아직 답하지 않은 자리가 있습니다.\n3. 결론, 1번째 문단 「표에 맞추세요」"
    assert S.plain(doc, "연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") == "연결하지 못했습니다. 인터넷 연결을 확인해 주세요."
    assert S.plain(doc, "학생이 무엇을 해야 하는지 todos에 적으세요.") == "답이 검사 기준에 맞지 않았습니다."
    assert S._call_line(doc, {"tool": "review", "args": {}, "result": "확인한 지적 1개, 버린 지적 0개"})["text"] == "확인한 지적 1개, 버린 지적 0개"
    line = S._call_line(doc, {"tool": "submit", "args": {}, "result": f"검사에서 걸렸습니다.\n- {said}"})
    assert not line["ok"] and line["detail"] == ["118은(는) 원고에 인원으로 적힌 적이 없는 값입니다."]


def test_고칠_곳은_원고_순서로_보낸다():
    edits = [Edit("p10", 0, 1, "이", "그"), Edit("p1", 9, 10, "이", "그"), Edit("p1", 2, 3, "연", "조")]
    view = S.result_view(survey(), Result("o1", Submission(FIX, "이유", edits=edits), FIX))
    assert [(e["block"], e["start"]) for e in view["edits"]] == [("p1", 2), ("p1", 9), ("p10", 0)]


def test_남은_지적과_검토_전의_답을_보낸다():
    after, before = (Submission(FIX, "이유", edits=[Edit("p1", 9, 12, "120", new)]) for new in ("118", "117"))
    r = Result("o1", after, FIX, reviewed=True, before_review=before, doubts=[Objection("missed", "p10", "백이십 명", "결론도 고쳐야 합니다.")])
    view = S.result_view(survey(), r)
    assert view["revised"]["edits"][0]["new"] == "117" and view["doubts"][0]["where"] == "3. 결론, 1번째 문단"
    assert S.result_view(survey(), Result("o1", after, FIX, before_review=after))["revised"] is None


def test_글자_위치를_브라우저에_맞춘다():
    assert S._js("𝑛=120명", 2) == 3 and S._js("가=120명", 2) == 2 and S._js("가", None) is None


def test_표_출처는_원문과_표제_번호를_남기고_값은_고친_뒤의_값이다():
    doc = survey()
    source = S._source_view(doc, Source("block", "t1r4c2p0", "113"), Result("o1", Submission(FIX, "표에 맞춤"), FIX))
    assert source == {"kind": "block", "block": "t1r4c2p0", "where": "표 1. 응답자 특성 (N=118), 4행 2열", "text": "118", "value": "113"}
    assert S.document_view(doc)["captions"] == {"t1": "p5", "t2": "p8"}


def test_해결한_메모와_읽지_못한_것을_알린다():
    doc = survey()
    doc.comments = [DocComment("1", "교수", "고치세요", "p1", 0, 2, done=True), DocComment("2", "교수", "확인하세요", "p3", 0, 2)]
    doc.unread = [Unread("image", "p1"), Unread("image", "p1"), Unread("textbox", "p3")]
    view = S.document_view(doc)
    assert view["resolved"] == 1 and [c["block"] for c in view["comments"]] == ["p3"]
    assert [(u["kind"], u["count"], len(u["near"])) for u in view["unread"]] == [("그림", 2, 1), ("글상자", 1, 1)]


def test_메모가_달린_자리를_알린다():
    doc = survey()
    assert S.memo_place(doc, Opinion("o1", "의견")) is None
    assert S.memo_place(doc, Opinion("o1", "의견", block_id="p3")) == "1. 연구 방법, 1번째 문단"
    assert S.memo_place(doc, Opinion("o1", "의견", block_id="p3", until="p4")) == "1. 연구 방법, 1번째 문단부터 1. 연구 방법, 2번째 문단까지"


def test_파일을_만드는_중에_지워도_남는_것이_없다(web, src, monkeypatch):  # noqa: F811
    app, call = web
    run_id = call("POST", "/api/runs", upload(src))[1]["id"]
    finish(call, run_id)
    run, began = app.runs[run_id], threading.Event()
    real = run.flow.finish

    def slow(*args):
        began.set()
        time.sleep(0.3)
        return real(*args)

    monkeypatch.setattr(run.flow, "finish", slow)
    made = threading.Thread(target=lambda: call("POST", f"/api/runs/{run_id}/finalize", {"approved": {"o1": 1}}))
    made.start()
    assert began.wait(5) and call("DELETE", f"/api/runs/{run_id}")[0] == 200
    made.join()
    assert not run.home.exists()
    with pytest.raises(S.Bad, match="이미 지웠거나"):
        run.finish({"o1": 1})
    assert not run.home.exists()


def test_뜻밖의_오류도_말로_알리고_원고를_남기지_않는다(web, src, monkeypatch):  # noqa: F811
    app, call = web

    def broken(_):
        raise RuntimeError("뜻밖의 오류")

    monkeypatch.setattr(S, "read_docx", broken)
    status, got, _ = call("POST", "/api/runs", upload(src))
    assert status == 500 and "다시 시도해 주세요" in got["error"] and "뜻밖" not in got["error"]
    assert list(app.home.iterdir()) == []


def test_고칠_의견이_없으면_이유를_알린다(web, src):  # noqa: F811
    _, call = web
    events = finish(call, call("POST", "/api/runs", upload(src, feedback="잘 썼습니다."))[1]["id"])
    assert events[-1] == {
        "type": "failed",
        "title": "고칠 의견을 찾지 못했습니다",
        "message": "붙여 넣은 글에서 원고를 고쳐 달라는 말을 찾지 못했습니다. 피드백을 다시 확인해 주세요.",
    }


@pytest.mark.skipif(os.name == "nt", reason="윈도우에는 이 신호가 없다")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_창을_그냥_닫아도_임시_폴더를_지운다(tmp_path, name):
    env = {**os.environ, "TMPDIR": str(tmp_path), "PYTHONUNBUFFERED": "1"}
    p = subprocess.Popen([sys.executable, "-m", "doejipi.server", "--port", "0"], cwd=S.ROOT, env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert "브라우저에서 여세요" in p.stdout.readline()
        assert list(tmp_path.glob("doejipi-*"))
        p.send_signal(getattr(signal, name))
        p.wait(10)
    finally:
        p.kill()
        p.stdout.close()
    assert not list(tmp_path.glob("doejipi-*"))


def test_화면이_찾는_자리가_모두_있다():
    html, js = ((S.WEB / f).read_text("utf-8") for f in ("index.html", "app.js"))
    ids = set(re.findall(r'id="([^"]+)"', html))
    assert set(re.findall(r'\$\("([^"]+)"\)', js)) - ids <= {"verdict"}  # 판정 줄은 그릴 때 생긴다
    assert {f"i-{x}" for x in re.findall(r'icon\("([^"]+)"\)', js)} <= ids


def test_화면에_의견대로_하는_길과_고른_근거를_보낸다():
    sub = Submission(FIX, "이유", ways=["표에 맞춥니다.", "p1에 맞춥니다."], basis=Source("block", "p3", "분석하였다"))
    view = S.result_view(survey(), Result("o1", sub, FIX))
    assert view["ways"][0] == "표에 맞춥니다." and "p1" not in view["ways"][1]
    assert view["basis"]["block"] == "p3" and view["basis"]["value"] == "분석하였다" and view["basis"]["where"]
    assert S.result_view(survey(), Result("o1", Submission(FIX, "이유"), FIX))["basis"] is None


def test_의견만_읽은_기록을_화면에_보인다():
    call = {"tool": "reading", "args": {"ways": ["표에 맞춥니다.", "p1에 맞춥니다."], "basis": None}, "result": "길 2가지"}
    line = S._call_line(survey(), call)
    assert "의견대로 하는 길: 2가지" in line["text"] and line["detail"][0] == "(1) 표에 맞춥니다." and "p1" not in line["detail"][1]
    one = S._call_line(survey(), {**call, "args": {"ways": ["표에 맞춥니다."], "basis": None}})
    assert "detail" not in one and "1가지" in one["text"]
