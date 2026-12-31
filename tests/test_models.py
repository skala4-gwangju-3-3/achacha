"""구독 CLI를 부르는 부분. 진짜 CLI 대신 가짜 실행 파일을 쓴다."""

import base64
import json
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError

import pytest

from doejipi.models import Budget, BudgetExceeded, ClaudeCLI, CodexCLI, LimitReached, LoginNeeded, ModelError, ModelTimeout, OpenAIModel, Refused, cli_error

ASK = [{"role": "user", "content": "질문"}]
CLAUDE_OK = {"is_error": False, "result": '{"a": 1}', "total_cost_usd": 0.5, "modelUsage": {"claude-opus-5-6[1m]": {}}, "usage": {"input_tokens": 1, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 3, "output_tokens": 4}}
CODEX_OK = [{"type": "item.completed", "item": {"type": "agent_message", "text": '{"a": 1}'}}, {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 5}}]


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """이름과 셸 내용을 주면 PATH 맨 앞에 가짜 CLI를 놓는다. 받은 인자, 환경, 입력은 seen에 남는다."""
    seen = tmp_path / "seen"
    seen.mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "bin").mkdir()

    def put(name, body):
        path = tmp_path / "bin" / name
        path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{seen}/args"\nenv > "{seen}/env"\ncat > "{seen}/stdin"\n[ -n "$CODEX_HOME" ] && cp "$CODEX_HOME/models.json" "{seen}/" && ls -l "$CODEX_HOME" > "{seen}/home"\n{body}\n', "utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return seen

    return put


def say(*lines):
    return "cat <<'END'\n" + "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\nEND"


def login(folder, hours=100):
    body = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + hours * 3600}).encode()).decode().rstrip("=")
    folder.mkdir(exist_ok=True)
    (folder / "auth.json").write_text(json.dumps({"tokens": {"access_token": f"x.{body}.x", "refresh_token": "비밀"}}), "utf-8")
    return folder / "auth.json"


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return login(tmp_path / "codex")


def test_클로드는_도구와_개인_지침_없이_정한_강도로_부른다(cli, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_EFFORT_LEVEL", "MAX_THINKING_TOKENS"):
        monkeypatch.setenv(k, "새면안됨")
    seen = cli("claude", say(CLAUDE_OK))
    r = ClaudeCLI("claude-opus-5-6").complete("지시문", ASK)
    args = (seen / "args").read_text("utf-8").split("\n")
    assert args[args.index("--tools") + 1] == "" and args[args.index("--setting-sources") + 1] == "" and args[args.index("--effort") + 1] == "medium"
    assert args[args.index("--system-prompt") + 1] == "지시문"
    env = (seen / "env").read_text("utf-8")
    assert "새면안됨" not in env and "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1" in env
    assert (r.usage.input, r.usage.cached, r.usage.output, r.cost) == (6, 2, 4, 0.5)


def test_코덱스는_도구_없는_모델_목록과_따로_둔_폴더로_부른다(cli, codex_home, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "새면안됨")
    monkeypatch.setenv("CODEX_API_KEY", "새면안됨")
    seen, before = cli("codex", say(*CODEX_OK)), codex_home.read_bytes()
    r = CodexCLI("gpt-6-luna").complete("지시문", ASK)
    card = json.loads((seen / "models.json").read_text("utf-8"))["models"][0]
    assert (card["slug"], card["base_instructions"], card["tool_mode"], card["multi_agent_version"]) == ("gpt-6-luna", "지시문", "direct", "disabled")
    assert card["experimental_supported_tools"] == [] and card["apply_patch_tool_type"] is None and card["shell_type"] == "disabled"
    env, args = (seen / "env").read_text("utf-8"), (seen / "args").read_text("utf-8")
    assert "새면안됨" not in env and f"CODEX_HOME={codex_home.parent}\n" not in env and "model_reasoning_effort=medium" in args
    assert (r.usage.input, r.usage.cached, r.usage.output) == (10, 4, 5)
    # 로그인은 링크로만 쓰고, 갱신은 막고, 원본은 그대로다
    assert f"auth.json -> {codex_home.resolve()}" in (seen / "home").read_text("utf-8")
    assert "CODEX_REFRESH_TOKEN_URL_OVERRIDE=http://127.0.0.1:9/" in env and codex_home.read_bytes() == before


def test_곧_만료될_로그인이면_부르기_전에_멈추고_값은_보이지_않는다(cli, codex_home):
    seen = cli("codex", say(*CODEX_OK))
    login(codex_home.parent, hours=0.1)
    with pytest.raises(LoginNeeded) as e:
        CodexCLI("gpt-6-luna").complete("지시문", ASK)
    assert not (seen / "args").exists() and "비밀" not in str(e.value)
    codex_home.unlink()
    with pytest.raises(LoginNeeded):
        CodexCLI("gpt-6-luna").complete("지시문", ASK)


def test_시간이_넘으면_CLI가_띄운_자식까지_끄고_바로_돌아온다(cli):
    cli("claude", "sleep 30 &\nsleep 30")
    began = time.monotonic()
    with pytest.raises(ModelTimeout):
        ClaudeCLI("claude-opus-5-6", timeout=1).complete("지시문", ASK)
    assert time.monotonic() - began < 10


@pytest.mark.parametrize(
    ("detail", "kind"),
    [
        ("You've hit your session limit · resets 3pm", LimitReached),
        ("You've hit your usage limit. Upgrade to Pro or try again in 2 hours", LimitReached),
        ("exceeded retry limit, last status: 429 Too Many Requests", LimitReached),
        ("Invalid authentication credentials · Please run /login", LoginNeeded),
        ("Your access token could not be refreshed", LoginNeeded),
        ("Invalid prompt: your prompt was flagged as potentially violating our usage policy.", Refused),
        ("stream disconnected before completion", ModelError),
        ("", ModelError),
    ],
)
def test_부르지_못한_이유를_가른다(detail, kind):
    assert type(cli_error("CLI", detail)) is kind


def test_한도와_빈_답과_다른_모델의_답은_모두_부르지_못한_것이다(cli, codex_home):
    cli("claude", say({"is_error": True, "result": "You've hit your weekly limit"}))
    with pytest.raises(LimitReached):
        ClaudeCLI("claude-opus-5-6").complete("지시문", ASK)
    cli("claude", say(CLAUDE_OK | {"result": ""}))
    with pytest.raises(ModelError):
        ClaudeCLI("claude-opus-5-6").complete("지시문", ASK)
    cli("claude", say(CLAUDE_OK))
    with pytest.raises(ModelError, match="다른 모델"):
        ClaudeCLI("claude-sonnet-5-6").complete("지시문", ASK)
    cli("codex", say({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}))
    with pytest.raises(LimitReached):
        CodexCLI("gpt-6-luna").complete("지시문", ASK)
    cli("codex", say(CODEX_OK[1]))
    with pytest.raises(ModelError):
        CodexCLI("gpt-6-luna").complete("지시문", ASK)


def test_키에_이상한_글자가_있어도_오류에_싣지_않는다(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", " sk-secret\n")
    assert OpenAIModel("gpt-6.1-terra", Budget(1))._key == "sk-secret"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret\nsk-other")
    with pytest.raises(ModelError) as e:
        OpenAIModel("gpt-6.1-terra", Budget(1))
    assert "secret" not in str(e.value) and "other" not in str(e.value)


def test_예산이_묶인_세_호출은_정산을_기다려_차례대로_끝난다(monkeypatch):
    budget = Budget(0.30)
    waiting, release = threading.Event(), threading.Event()
    active = set()
    wait = budget._changed.wait

    def observed_wait(timeout):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(budget._changed, "wait", observed_wait)

    def call(i):
        budget.hold(0.20, timeout=3)
        try:
            active.add(i)
            assert active == {i}
            assert budget.spent + float(budget._held) <= budget.limit
            assert release.wait(3)
            active.remove(i)
        finally:
            budget.settle(0.20, 0.03)
        return i

    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(call, i) for i in range(3)]
        try:
            assert waiting.wait(2)
        finally:
            release.set()
        assert [j.result(timeout=4) for j in jobs] == [0, 1, 2]
    assert budget.spent == 0.09 and budget._held == 0


def test_혼자서_예산을_넘는_호출은_기다리지_않는다(monkeypatch):
    budget = Budget(0.30)
    budget.hold(0.10)
    budget.settle(0.10, 0.10)
    monkeypatch.setattr(budget._changed, "wait", lambda *_: pytest.fail("정산을 기다리지 않는다"))
    with pytest.raises(BudgetExceeded, match="0.1000달러"):
        budget.hold(0.21)


def test_정산_뒤에_예산이_부족하면_멈추고_정산을_무한정_기다리지_않는다(monkeypatch):
    budget = Budget(0.30)
    budget.hold(0.20)
    waiting = threading.Event()
    wait = budget._changed.wait

    def observed_wait(timeout):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(budget._changed, "wait", observed_wait)
    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(BudgetExceeded, match="시간이 지났습니다"):
            pool.submit(budget.hold, 0.20, 0.01).result(timeout=2)
        waiting.clear()
        pending = pool.submit(budget.hold, 0.20, 3)
        try:
            assert waiting.wait(2)
        finally:
            budget.settle(0.20, 0.11)
        with pytest.raises(BudgetExceeded, match="0.1100달러"):
            pending.result(timeout=2)


def test_모델_호출에서_예외가_나도_예약을_푼다(monkeypatch):
    def reject(*args, **kwargs):
        raise HTTPError("https://example.invalid", 401, "no", None, None)

    monkeypatch.setattr("urllib.request.urlopen", reject)
    budget = Budget(0.10)
    with pytest.raises(ModelError, match="키가 맞지 않습니다"):
        OpenAIModel("gpt-6.1-terra", budget, key="fake-key").complete("지시문", ASK)
    assert budget.spent == 0 and budget._held == 0
    budget.hold(0.10)
    budget.settle(0.10, 0)


def test_예약보다_큰_사용량을_받으면_장부를_보호하고_추가_호출을_막는다(tmp_path):
    path = tmp_path / "spend.json"
    budget = Budget(0.30, path)
    budget.hold(0.20)
    with pytest.raises(BudgetExceeded, match="예약한 금액"):
        budget.settle(0.20, 0.31)
    assert budget.spent == 0.20 and budget._held == 0
    for same in (budget, Budget(0.30, path)):
        with pytest.raises(BudgetExceeded):
            same.hold(0.01)
