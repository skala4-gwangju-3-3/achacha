"""모델을 부르는 곳. 어느 모델이든 complete(system, messages) 하나로 쓴다."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Protocol

Message = dict[str, str]  # {"role": "user" | "assistant", "content": "..."}

# 100만 토큰당 달러. 2026-12-25 OpenAI 가격 페이지: 입력, 저장된 입력, 출력.
PRICES = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
}
CACHE_WRITE = 1.25  # 처음 저장되는 입력은 입력 단가의 1.25배


class ModelError(RuntimeError):
    """모델을 부르지 못했을 때. 문장은 화면에 그대로 보인다."""

    kind = "call"  # 모델이 틀린 것이 아니라 부르지 못한 이유. 비교할 때 따로 센다


class ModelTimeout(ModelError):
    kind = "timeout"


class LimitReached(ModelError):
    kind = "limit"  # 구독 사용량이나 요청 한도


class LoginNeeded(ModelError):
    kind = "login"


class Refused(ModelError):
    kind = "refused"  # 제공사의 안전 필터가 막음. 사용자에게도 답이 가지 않는다


class BudgetExceeded(ModelError):
    pass


@dataclass
class Usage:
    input: int = 0  # 저장된 입력을 포함한 전체 입력
    cached: int = 0
    cache_write: int = 0
    output: int = 0


@dataclass
class Reply:
    text: str
    usage: Usage = field(default_factory=Usage)
    seconds: float = 0.0
    cost: float = 0.0  # 달러. 구독으로 부르면 나간 돈이 아니라 같은 토큰의 API 정가
    replayed: bool = False


class Model(Protocol):
    name: str

    def complete(self, system: str, messages: list[Message]) -> Reply: ...


def cost_of(model: str, u: Usage) -> float:
    price_in, price_cached, price_out = PRICES[model]
    plain = max(0, u.input - u.cached - u.cache_write)
    return (plain * price_in + u.cached * price_cached + u.cache_write * price_in * CACHE_WRITE + u.output * price_out) / 1_000_000


class Budget:
    """쓴 돈을 파일에 쌓고, 다음 호출이 한도를 넘을 수 있으면 부르기 전에 멈춘다."""

    def __init__(self, limit: float, path: Path | None = None):
        self.limit, self.path = limit, path
        self._changed = threading.Condition()
        self._limit = Decimal(str(limit))
        self._spent = Decimal(0)
        self._blocked = False
        if path and path.exists():
            saved = json.loads(path.read_text("utf-8"), parse_float=Decimal)
            self._spent = Decimal(saved["spent"])
            self._blocked = saved.get("blocked", False)
        self._held = Decimal(0)
        self._owners: dict[int, Decimal] = {}

    @property
    def spent(self) -> float:
        return float(self._spent)

    def _over(self) -> BudgetExceeded:
        return BudgetExceeded(f"승인한 금액 {self.limit:.2f}달러를 넘을 수 있어 멈췄습니다. 지금까지 {self._spent:.4f}달러를 썼습니다.")

    def hold(self, worst: float, timeout: float = 360) -> None:
        amount = Decimal(str(worst))
        if not amount.is_finite() or amount < 0:
            raise ValueError("예약 금액은 0 이상이어야 합니다.")
        owner = threading.get_ident()
        with self._changed:
            # 같은 스레드가 들고 있는 예약은 기다리는 동안 반납할 수 없다.
            def impossible() -> bool:
                return self._blocked or self._spent + self._owners.get(owner, 0) + amount > self._limit

            ready = self._changed.wait_for(lambda: impossible() or self._spent + self._held + amount <= self._limit, timeout)
            if not ready:
                raise BudgetExceeded("다른 호출의 예산 정산을 기다리다 시간이 지났습니다.")
            if impossible():
                raise self._over()
            self._held += amount
            self._owners[owner] = self._owners.get(owner, 0) + amount

    def settle(self, worst: float, actual: float) -> None:
        amount, billed = Decimal(str(worst)), Decimal(str(actual))
        owner = threading.get_ident()
        with self._changed:
            owned = self._owners.get(owner, 0)
            if not amount.is_finite() or amount < 0 or amount > owned:
                raise ValueError("이 호출이 잡지 않은 금액은 정산할 수 없습니다.")
            if owned == amount:
                self._owners.pop(owner, None)
            else:
                self._owners[owner] = owned - amount
            self._held -= amount
            invalid = not billed.is_finite() or not 0 <= billed <= amount
            # 상한과 다른 사용량을 받으면 예약액을 차감하고 이후 호출을 막는다.
            self._spent += amount if invalid else billed
            self._blocked |= invalid
            try:
                if self.path:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"spent": self.spent, "limit": self.limit, "blocked": self._blocked}), "utf-8")
                    tmp.replace(self.path)
            finally:
                self._changed.notify_all()
            if invalid:
                raise BudgetExceeded("모델이 예약한 금액을 벗어난 사용량을 알려 추가 호출을 멈췄습니다.")


EFFORT = "medium"  # 비교할 때와 실제로 쓸 때의 생각 강도를 같게 둔다


class OpenAIModel:
    url = "https://api.openai.com/v1/responses"

    def __init__(self, name: str, budget: Budget, key: str | None = None, max_output: int = 16_000, timeout: int = 300):
        if name not in PRICES:
            raise ModelError(f"단가를 모르는 모델이라 부르지 않습니다: {name}")
        self.name, self.budget = name, budget
        self._key = (key or os.environ.get("OPENAI_API_KEY", "")).strip()
        if not self._key:
            raise ModelError("서버에 OpenAI API 키가 설정되어 있지 않습니다. 예시는 키 없이 볼 수 있습니다.")
        if not re.fullmatch(r"[!-~]+", self._key):  # 그대로 보내면 파이썬의 오류 글에 키가 실린다
            raise ModelError("서버에 설정한 OpenAI API 키에 쓸 수 없는 글자가 있습니다.")
        self.max_output, self.timeout = max_output, timeout

    @property
    def settings(self) -> dict:
        return {"max_output": self.max_output, "effort": EFFORT}

    def complete(self, system: str, messages: list[Message]) -> Reply:
        body = json.dumps(
            {
                "model": self.name,
                "instructions": system,
                "input": messages,
                "reasoning": {"effort": EFFORT},
                "text": {"format": {"type": "json_object"}},
                "max_output_tokens": self.max_output,
                "store": False,
            },
            ensure_ascii=False,
        ).encode()
        # 한글·이모지는 글자 하나가 여러 토큰이 될 수 있다. 요청 바이트와 모델의 포맷 여유분을 잡는다.
        tokens = len(body) + 1024
        worst = cost_of(self.name, Usage(input=tokens, cache_write=tokens, output=self.max_output))
        began = time.monotonic()
        for attempt in range(4):
            self.budget.hold(worst, timeout=max(360, self.timeout + 60))
            actual = worst  # 사용량을 확인할 수 없으면 예약액을 쓴 것으로 센다.
            try:
                req = urllib.request.Request(self.url, body, {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.load(r)
                if not data.get("usage"):
                    raise ModelError("모델이 사용량을 알려 주지 않아 호출을 마치지 못했습니다.")
                usage = _openai_usage(data)
                actual = cost_of(self.name, usage)
                return Reply(_openai_text(data), usage, time.monotonic() - began, actual)
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500 and e.code != 408:
                    actual = 0.0  # 요청이 거절되어 모델이 응답을 만들지 않았다.
                if e.code not in (408, 409, 429, 500, 502, 503, 504) or attempt == 3:
                    raise ModelError(_http_message(e)) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 3:
                    raise ModelError("OpenAI에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from None
            finally:
                self.budget.settle(worst, actual)
            time.sleep(2 * 3**attempt)
        raise AssertionError("닿지 않는 곳")


def _openai_usage(data: dict) -> Usage:
    u = data.get("usage") or {}
    d = u.get("input_tokens_details") or {}
    return Usage(u.get("input_tokens", 0), d.get("cached_tokens", 0), d.get("cache_write_tokens", 0), u.get("output_tokens", 0))


def _openai_text(data: dict) -> str:
    return "".join(c.get("text", "") for item in data.get("output", []) if item.get("type") == "message" for c in item.get("content", []) if c.get("type") == "output_text")


def _http_message(e: urllib.error.HTTPError) -> str:
    if e.code == 401:
        return "서버에 설정한 OpenAI API 키가 맞지 않습니다."
    if e.code == 429:
        return "OpenAI 사용 한도에 걸렸습니다. 잠시 뒤 다시 하거나 요금 한도를 확인해 주세요."
    try:
        code = json.load(e).get("error", {}).get("code")
    except (ValueError, AttributeError):
        code = None
    return f"OpenAI가 요청을 받지 않았습니다(HTTP {e.code}{', ' + str(code) if code else ''})."


# --- 구독 CLI. 두 CLI의 조건을 맞춘다: 같은 생각 강도, 같은 시간 제한, 도구 없음, 개인 지침 없음 ---

CLI_RETRIES = 4  # CLI가 안에서 끊긴 요청을 다시 보내는 횟수. Codex의 기본값에 맞춘다
_LIMIT = re.compile(r"(usage|session|weekly|rate|spend|request|opus|sonnet)[ _-]?limit|hit your|limit reached|quota|too many requests|\b429\b|out of credits", re.I)
_LOGIN = re.compile(r"\b401\b|unauthori[sz]ed|log ?in|authenticat|refresh token|access token|token (has )?expired", re.I)


_REFUSED = re.compile(r"flagged|(usage|content) policy|safety (reasons|system)", re.I)


def cli_error(who: str, detail: str) -> ModelError:
    detail = re.sub(r"\s+", " ", detail).strip()[-300:]
    if _REFUSED.search(detail):
        return Refused(f"{who}가 요청을 받지 않았습니다: {detail}")
    if _LIMIT.search(detail):
        return LimitReached(f"{who}의 구독 사용 한도에 걸렸습니다: {detail}")
    if _LOGIN.search(detail):
        return LoginNeeded(f"{who}의 로그인을 확인해 주세요: {detail}")
    return ModelError(f"{who} 오류: {detail or '이유를 알리지 않고 끝났습니다.'}")


def _clean_env(keep: tuple[str, ...] = ()) -> dict[str, str]:
    """유료 API 키, 다른 서버 주소, 다른 세션의 설정이 섞이지 않게 뺀다."""
    return {k: v for k, v in os.environ.items() if k in keep or not k.startswith(("ANTHROPIC_", "OPENAI_", "CLAUDE", "CODEX_", "MAX_THINKING"))}


_LIVE: set[subprocess.Popen] = set()


def _kill(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def stop_all() -> None:
    """돌고 있는 CLI를 모두 끈다. 실행기를 중간에 끊을 때 CLI만 남아 사용량을 쓰지 않게 한다."""
    for p in list(_LIVE):
        _kill(p)


def _run_cli(who: str, cmd: list[str], prompt: str, timeout: float, env: dict[str, str], cwd: Path) -> tuple[str, str]:
    """시간이 넘으면 CLI가 띄운 자식까지 끈다. 자식이 남으면 출력이 닫히지 않아 끝없이 기다리게 된다."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env, cwd=cwd, start_new_session=True)
    except FileNotFoundError:
        raise ModelError(f"{who}가 설치되어 있지 않습니다.") from None
    _LIVE.add(p)
    try:
        return p.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ModelTimeout(f"{who}가 {timeout:.0f}초 안에 답하지 않았습니다.") from None
    finally:
        _LIVE.discard(p)
        if p.poll() is None:
            _kill(p)
            p.wait()


def _cli_prompt(messages: list[Message]) -> str:
    talk = "\n\n".join(f"<{m['role']}>\n{m['content']}\n</{m['role']}>" for m in messages)
    return f"{talk}\n\n위 대화에 이어질 assistant의 답을 JSON 객체 하나로만 쓴다."


class ClaudeCLI:
    """구독으로 쓰는 Claude CLI. 개발과 참고 비교에만 쓴다."""

    # 로그인은 macOS 열쇠고리를 CLI가 직접 다룬다. 파일을 건드리지 않는다
    ENV = {
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO": "1", "CLAUDE_CODE_DISABLE_CURRENT_DATE": "1",
        "CLAUDE_CODE_NO_MODEL_FALLBACK": "1", "CLAUDE_CODE_MAX_RETRIES": str(CLI_RETRIES),
    }

    def __init__(self, name: str, timeout: int = 600):
        self.name, self.timeout = name, timeout

    @property
    def settings(self) -> dict:
        return {"via": "claude-cli", "effort": EFFORT, "timeout": self.timeout}

    def complete(self, system: str, messages: list[Message]) -> Reply:
        env = _clean_env(("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN")) | self.ENV
        cmd = ["claude", "-p", "--model", self.name, "--effort", EFFORT, "--tools", "", "--disable-slash-commands", "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence", "--output-format", "json", "--system-prompt", system]
        began = time.monotonic()
        with tempfile.TemporaryDirectory() as empty:  # 다른 폴더의 설정과 안내문이 섞이지 않게 한다
            out, err = _run_cli("Claude CLI", cmd, _cli_prompt(messages), self.timeout, env, Path(empty))
        try:
            data = json.loads(out)
            data = data[-1] if isinstance(data, list) else data
        except ValueError:
            raise cli_error("Claude CLI", err or out) from None
        text = str(data.get("result") or "")
        if data.get("is_error") or not text:
            raise cli_error("Claude CLI", f"{data.get('api_error_status') or ''} {text or data.get('subtype') or err}")
        used = data.get("modelUsage") or {}
        if used and not any(k.startswith(self.name) for k in used):
            raise ModelError(f"Claude CLI가 다른 모델로 답했습니다: {', '.join(used)}")
        u = data.get("usage") or {}
        read, write = u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0)
        usage = Usage(u.get("input_tokens", 0) + read + write, read, write, u.get("output_tokens", 0))
        return Reply(text, usage, time.monotonic() - began, float(data.get("total_cost_usd") or 0))


class CodexCLI:
    """ChatGPT 구독으로 쓰는 Codex CLI. 모델을 비교할 때만 쓴다.

    CODEX_HOME을 따로 두어 개인 설정과 지침이 섞이지 않게 한다.
    로그인 파일은 링크만 걸고 읽기만 한다. 로그인 갱신은 막는다. 여러 개를 함께 돌리다 갱신이 겹치거나
    갱신하는 중에 꺼지면 사용자의 로그인이 풀릴 수 있기 때문이다. 갱신은 사용자가 쓰는 Codex에 맡긴다.
    """

    OFF = ("shell_tool", "unified_exec", "code_mode_host", "image_generation", "multi_agent", "apps", "plugins", "hooks", "skill_search", "sleep_tool", "view_image", "browser_use", "computer_use", "goals", "tool_suggest", "remote_plugin", "workspace_dependencies", "unbounded_connection_retries")
    SET = (
        f"model_reasoning_effort={EFFORT}", "project_doc_max_bytes=0", "web_search=disabled", "skills.include_instructions=false", "include_permissions_instructions=false", "include_apps_instructions=false",
        "include_environment_context=false", "tools.experimental_request_user_input.enabled=false", "analytics.enabled=false",
    )
    # 모델 목록에 도구가 붙어 있어 기능을 꺼도 남는다. 도구를 뺀 목록을 준다
    CARD = {
        "description": None, "default_reasoning_level": EFFORT, "supported_reasoning_levels": [{"effort": EFFORT, "description": ""}], "shell_type": "disabled", "visibility": "list", "supported_in_api": True, "priority": 1,
        "availability_nux": None, "upgrade": None, "include_apps_usage_instructions": False, "default_reasoning_summary": "none", "support_verbosity": False, "apply_patch_tool_type": None,
        "truncation_policy": {"mode": "tokens", "limit": 10000}, "context_window": 272000, "experimental_supported_tools": [], "input_modalities": ["text"], "use_responses_lite": False, "tool_mode": "direct", "multi_agent_version": "disabled",
    }
    NO_REFRESH = "http://127.0.0.1:9/"  # 아무도 듣지 않는 주소

    def __init__(self, name: str, timeout: int = 600):
        self.name, self.timeout = name, timeout

    @property
    def settings(self) -> dict:
        return {"via": "codex-cli", "effort": EFFORT, "timeout": self.timeout}

    def complete(self, system: str, messages: list[Message]) -> Reply:
        login = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
        _check_codex_login(login, self.timeout)
        began = time.monotonic()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home, empty = Path(tmp, "home"), Path(tmp, "empty")
            home.mkdir()
            empty.mkdir()
            (home / "auth.json").symlink_to(login.resolve())
            (home / "models.json").write_text(json.dumps({"models": [self.CARD | {"slug": self.name, "display_name": self.name, "base_instructions": system}]}), "utf-8")
            env = _clean_env() | {"CODEX_HOME": str(home), "HOME": str(home), "CODEX_REFRESH_TOKEN_URL_OVERRIDE": self.NO_REFRESH}
            cmd = ["codex", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-C", str(empty), "--json", "-m", self.name]
            for s in (f"model_catalog_json={home / 'models.json'}", *self.SET):
                cmd += ["-c", s]
            for f in self.OFF:
                cmd += ["--disable", f]
            out, err = _run_cli("Codex CLI", [*cmd, "-"], _cli_prompt(messages), self.timeout, env, empty)
        text, used, failed = "", None, ""
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "item.completed" and e["item"].get("type") == "agent_message":
                text = e["item"].get("text", "")
            elif e.get("type") == "turn.completed":
                used = e.get("usage") or {}
            elif e.get("type") in ("turn.failed", "error"):
                failed = str(e.get("error") or e.get("message"))
        if used is None or not text:
            raise cli_error("Codex CLI", failed or ("글이 없는 빈 답을 받았습니다." if used is not None else err or out))
        usage = Usage(used.get("input_tokens", 0), used.get("cached_input_tokens", 0), used.get("cache_write_input_tokens", 0), used.get("output_tokens", 0))
        return Reply(text, usage, time.monotonic() - began, cost_of(self.name, usage) if self.name in PRICES else 0.0)


def _check_codex_login(path: Path, need: float) -> None:
    """갱신을 막아 두었으므로, 이번 호출이 끝나기 전에 만료될 로그인이면 부르지 않는다. 값은 어디에도 남기지 않는다."""
    try:
        token = json.loads(path.read_text("utf-8"))["tokens"]["access_token"]
        body = token.split(".")[1]
        left = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"] - time.time()
    except FileNotFoundError:
        raise LoginNeeded("Codex CLI에 로그인되어 있지 않습니다.") from None
    except (ValueError, KeyError, TypeError, IndexError):
        raise LoginNeeded("Codex CLI의 ChatGPT 로그인을 읽지 못했습니다.") from None
    if left < need + 600:
        raise LoginNeeded("Codex 로그인이 곧 만료됩니다. 터미널에서 codex를 한 번 실행해 로그인을 갱신한 뒤 이어서 돌리세요.")


class Recorded:
    """모델의 답을 저장하고, 같은 요청이면 저장한 답을 쓴다.

    tag에 문제와 반복 번호를 넣어야 반복 실행이 서로의 답을 쓰지 않는다.
    inner가 없으면 재생만 한다.
    """

    def __init__(self, folder: Path, inner: Model | None = None, tag: str = "", name: str = ""):
        self.folder, self.inner, self.tag = folder, inner, tag
        self.name = inner.name if inner else name
        self.settings = getattr(inner, "settings", {})

    def _path(self, system: str, messages: list[Message]) -> Path:
        raw = json.dumps([self.name, self.tag, system, messages], ensure_ascii=False, sort_keys=True)
        return self.folder / f"{hashlib.sha256(raw.encode()).hexdigest()[:24]}.json"

    def complete(self, system: str, messages: list[Message]) -> Reply:
        path = self._path(system, messages)
        if path.exists():
            d = json.loads(path.read_text("utf-8"))["reply"]
            return Reply(d["text"], Usage(**d["usage"]), d["seconds"], d["cost"], replayed=True)
        if self.inner is None:
            raise ModelError("저장된 응답이 없습니다. 예시가 아닌 원고는 서버에 API 키를 설정해야 실행할 수 있습니다.")
        reply = self.inner.complete(system, messages)
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"model": self.name, "settings": self.settings, "tag": self.tag, "reply": asdict(reply)}, ensure_ascii=False), "utf-8")
        tmp.replace(path)
        return reply
