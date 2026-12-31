"""브라우저와 서버를 시험마다 격리한다. 제품 요청은 가로채서 흉내 내지 않는다."""
import os
import queue
import re
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = (1512, 818)
PHONE = (390, 844)


def pytest_collection_modifyitems(config, items):
    # 기본 실행에서는 브라우저나 서버를 띄우지 않는다.
    if config.getoption("markexpr").strip() != "e2e":
        for item in items:
            if item.get_closest_marker("e2e"):
                item.add_marker(pytest.mark.skip(reason="브라우저 시험은 -m e2e로 실행합니다"))


@pytest.fixture
def server(request, tmp_path):
    mode = getattr(request, "param", "example")
    assert mode in {"example", "fake", "broken", "budget", "slow-result", "arithmetic"}
    python = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    if not python.is_file():
        pytest.fail("서버용 .venv가 없습니다. 저장소에서 uv sync를 먼저 실행하세요.")
    command = [str(python), "-m", "doejipi.server"] if mode == "example" else [
        str(python), str(Path(__file__).with_name("serve_fake.py")), mode,
    ]
    # 상속할 환경을 최소화한다. OPENAI_API_KEY나 프록시 등의 설정은 전달하지 않는다.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if k in os.environ}
    env.update(HOME=str(tmp_path), TMPDIR=str(tmp_path), PYTHONUNBUFFERED="1", PYTHONUTF8="1")
    lines = queue.Queue()
    with (tmp_path / "server.log").open("w", encoding="utf-8") as log, subprocess.Popen(
        [*command, "--port", "0"], cwd=ROOT, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
    ) as process:
        def collect():
            for line in process.stdout:
                log.write(line)
                log.flush()
                if match := re.search(r"브라우저에서 여세요: (http://127\.0\.0\.1:\d+)", line):
                    lines.put(match[1])
            lines.put(None)

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            try:
                origin = lines.get(timeout=10)
            except queue.Empty:
                origin = None
            assert origin, f"서버가 뜨지 않았습니다: {log.name}"
            assert urlsplit(origin).port not in (8871, 8872, 8873)
            yield origin
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            reader.join(timeout=5)
            process.stdout.close()


@pytest.fixture(scope="session")
def browser(request):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as runtime:
        if getattr(request, "param", None) == "webkit":
            if not Path(runtime.webkit.executable_path).is_file():
                pytest.skip("WebKit이 설치되지 않았습니다")
            browser = runtime.webkit.launch()
        else:
            browser = runtime.chromium.launch(args=[
                "--disable-background-networking",
                "--proxy-server=http://127.0.0.1:1",  # Chromium은 루프백만 프록시를 우회한다.
            ])
        yield browser
        browser.close()


# ResizeObserver만으로는 clientWidth 변화 없이 생기는 넘침을 못 본다.
# 화면마다 누적 최대값을 잡아, 마지막 화면에서 사라진 넘침도 실패시킨다.
OVERFLOW = """() => {
  const check = () => {
    const root = document.documentElement;
    if (root) window.__e2eOverflow = Math.max(window.__e2eOverflow || 0,
      root.scrollWidth - root.clientWidth, document.body?.scrollWidth - root.clientWidth || 0);
  };
  const watch = () => { check(); requestAnimationFrame(watch); };
  window.__e2eCheckOverflow = () => { check(); return window.__e2eOverflow || 0; };
  requestAnimationFrame(watch);
}"""


class Audit:
    def __init__(self, page, origin):
        self.page, self.origin = page, origin
        self.posts, self.external, self.bad, self.console, self.exceptions = [], [], [], [], []
        self.allowed, self.prior_overflow = [], []
        self.attach_routes(page)
        page.on("request", self.request)
        page.on("response", self.response)
        page.on("pageerror", lambda e: self.exceptions.append(e.stack or str(e)))
        page.on("console", lambda m: self.console.append(m) if m.type == "error" else None)
        page.add_init_script(f"({OVERFLOW})()")

    def attach_routes(self, page):
        def route(r):
            if self.local(r.request.url):
                r.continue_()
            else:
                self.external.append(r.request.url)
                r.abort()

        page.route("**/*", route)
        # WebSocket은 일반 HTTP 라우팅을 타지 않는다.
        if hasattr(page, "route_web_socket"):
            def websocket(ws):
                self.external.append(ws.url)
                ws.close()

            page.route_web_socket("**/*", websocket)

    def local(self, url):
        return urlsplit(url)[:2] == urlsplit(self.origin)[:2]

    def request(self, req):
        if not self.local(req.url):
            self.external.append(req.url)  # CSP나 리다이렉트로 라우트에 닿지 않는 요청도 센다.
        if req.method == "POST":
            self.posts.append(urlsplit(req.url).path)

    def response(self, res):
        if 400 <= res.status < 600:
            self.bad.append((res.request.method, res.url, res.status))

    def allow_upload_rejection(self):
        self.allowed.append(("POST", self.origin + "/api/runs", 400))

    def overflow(self):
        return self.page.evaluate("() => window.__e2eCheckOverflow()")

    def checkpoint(self):
        self.prior_overflow.append(self.overflow())

    def verify(self):
        assert not self.external, f"외부 요청: {sorted(set(self.external))}"
        assert not self.exceptions, f"처리되지 않은 예외: {self.exceptions}"
        assert sorted(self.bad) == sorted(self.allowed), f"4xx·5xx: {self.bad}, 허용: {self.allowed}"
        # 의도한 HTTP 거절 한 건에 대해 Chromium이 찍는 네트워크 진단만 허용한다.
        console = []
        allowed = [(url, status) for _, url, status in self.allowed]
        for message in self.console:
            diagnostic = re.fullmatch(r"Failed to load resource: the server responded with a status of (\d+) \(.*\)", message.text)
            key = (message.location["url"], int(diagnostic[1])) if diagnostic else None
            if key in allowed:
                allowed.remove(key)
            else:
                console.append((message.text, message.location))
        assert not console, f"콘솔 오류: {console}"
        assert not any([*self.prior_overflow, self.overflow()]), "문서에서 가로 넘침 발생"


@pytest.fixture
def ui(request, browser, server, tmp_path):
    width, height, motion = getattr(request, "param", (*DESKTOP, "reduce"))
    phone = (width, height) == PHONE
    with browser.new_context(
        viewport={"width": width, "height": height}, reduced_motion=motion,
        is_mobile=phone, has_touch=phone, service_workers="block", accept_downloads=True,
    ) as context:
        page = context.new_page()
        page.set_default_timeout(4000)
        audit = Audit(page, server)
        # 첫 팝업 요청에는 page.route가 적용되지 않으므로 문맥에도 같은 경계를 둔다.
        def block_popup(route):
            audit.external.append(f"뜻밖의 팝업 요청: {route.request.url}")
            route.abort()

        context.route("**/*", block_popup)
        page.goto(server, wait_until="load", timeout=10000)
        page.evaluate("() => document.fonts.ready.then(() => true)")
        yield page, audit
        try:
            # Playwright가 WebKit 촬영 직전에 <style>body {}</style>을 삽입한다.
            # CSP 오류를 거르지 않고 검사하려고 이 엔진의 콘솔 시험에서는 촬영하지 않는다.
            if browser.browser_type.name != "webkit":
                page.screenshot(path=tmp_path / "마지막.png", timeout=3000)
        finally:
            audit.verify()
