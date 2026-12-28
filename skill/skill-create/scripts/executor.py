#!/usr/bin/env python3
"""执行器抽象：通过任意命令行运行评估任务。纯标准库。

职责：把"任务文本 + 命令"变成一次运行记录（stdout/stderr/退出码/耗时/令牌数）。
任务支持通过 stdin 或 argv 传入，适配不同 agent CLI 的调用习惯：
- claude -p 从 stdin 读提示
- codex exec "prompt" 走 argv
"""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

_CLI_TOTAL_RE = re.compile(r"^[ \t]*total_tokens[ \t]*=[ \t]*(\d+)[ \t]*$", re.MULTILINE)


@dataclass
class RunResult:
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int
    tokens: int | None
    thinking: str | None = None
    execution_error: str | None = None


def parse_executor(value: str) -> list[str]:
    """把 --executor 字符串拆成命令列表。

    自己实现分词：Windows 路径反斜杠按字面保留，反斜杠+空格视为转义空格，
    支持单双引号分组。不用 shlex 是因为它会把 Windows 路径当转义吃掉。
    """
    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(value):
        ch = value[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < len(value) and value[i + 1] in ('"', "\\"):
                current.append(value[i + 1])
                i += 1
            else:
                current.append(ch)
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "\\" and i + 1 < len(value) and value[i + 1] == " ":
            current.append(" ")
            i += 1
        elif ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
        i += 1
    if current:
        tokens.append("".join(current))
    return tokens


def json_records(text: str):
    """Yield object records from line-oriented CLI output."""
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            yield record


def token_count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def sum_usage(usage, *keys: str) -> int | None:
    if not isinstance(usage, dict):
        return None
    counts = [token_count(usage.get(key)) for key in keys]
    return None if None in counts else sum(counts)


def extract_tokens(text: str) -> int | None:
    """Read complete totals reported by the CLI protocol or an explicit adapter."""
    records = list(json_records(text))
    turns = [record for record in records if record.get("type") == "turn.completed"]
    if turns:
        counts = [sum_usage(record.get("usage"), "input_tokens", "output_tokens") for record in turns]
        return None if None in counts else sum(counts)

    totals = [token_count(record["total_tokens"]) for record in records if "total_tokens" in record]
    totals.extend(int(value) for value in _CLI_TOTAL_RE.findall(text))
    return totals[0] if totals and all(value == totals[0] for value in totals) else None


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """尽力终止子进程及其后代进程（Windows 用 taskkill /T /F）。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_task(
    cmd: list[str],
    task: str,
    cwd: Path,
    timeout_s: int = 600,
    task_via: str = "stdin",
) -> RunResult:
    """执行命令并返回运行记录。

    task_via="stdin"：任务文本写入子进程 stdin（如 claude -p）。
    task_via="arg"：任务文本作为最后一个命令行参数（如 codex exec）。
    """
    if not cmd:
        raise ValueError("执行器命令为空")

    full_cmd = list(cmd)
    if task_via == "arg":
        full_cmd.append(task)
    elif task_via != "stdin":
        raise ValueError(f"不支持的 task_via: {task_via}")

    env = os.environ.copy()
    # 避免子进程是 Python 时按本地编码读取管道导致中文乱码
    env["PYTHONIOENCODING"] = "utf-8"

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            full_cmd,
            stdin=subprocess.PIPE if task_via == "stdin" else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(cwd),
            env=env,
        )
    except OSError as exc:
        ms = int((time.perf_counter() - start) * 1000)
        exit_code = 127 if isinstance(exc, FileNotFoundError) else 126
        return RunResult("", f"无法启动执行器: {exc}", exit_code, ms, None, execution_error="launch_failed")

    execution_error = None
    try:
        stdout, stderr = proc.communicate(
            input=task if task_via == "stdin" else None,
            timeout=timeout_s,
        )
        exit_code = proc.returncode
        stdout = stdout or ""
        stderr = stderr or ""
    except subprocess.TimeoutExpired as exc:
        _kill_process_tree(proc)
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = (exc.stderr if isinstance(exc.stderr, str) else "") + f"\n[超时: {timeout_s}s，已终止进程树]"
        exit_code = 124
        execution_error = "timeout"
    except KeyboardInterrupt:
        _kill_process_tree(proc)
        raise

    duration_ms = int((time.perf_counter() - start) * 1000)
    tokens = extract_tokens(stdout + "\n" + stderr) if exit_code == 0 else None
    return RunResult(
        stdout=stdout,
        stderr=stderr,
        exit_code=exit_code,
        duration_ms=duration_ms,
        tokens=tokens,
        execution_error=execution_error,
    )


class Backend:
    """执行器后端接口：把任务文本变成一次 RunResult。"""

    kind = "unknown"

    def run(self, task: str, *, cwd: Path, timeout_s: int = 600) -> RunResult:
        raise NotImplementedError

    def describe(self) -> str:
        return self.kind

    def metadata(self) -> dict:
        """返回可写入 trace / benchmark 的执行器元数据（不含任何密钥）。"""
        return {"kind": self.kind}


class CliBackend(Backend):
    """通过任意命令行执行任务（例如 codex exec / claude -p / 其他 agent CLI）。"""

    kind = "cli"

    def __init__(self, command: list[str], task_via: str = "stdin"):
        self.command = command
        self.task_via = task_via

    def run(self, task, *, cwd, timeout_s=600):
        return run_task(
            self.command, task, cwd=cwd, timeout_s=timeout_s, task_via=self.task_via
        )

    def describe(self) -> str:
        return f"cli: {' '.join(self.command)} (task_via={self.task_via})"

    def metadata(self) -> dict:
        return {
            "kind": self.kind,
            "command": list(self.command),
            "task_via": self.task_via,
        }


_PROVIDERS = {
    "anthropic": {
        "style": "anthropic",
        "key_envs": ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"],
        "base_url_env": "ANTHROPIC_BASE_URL",
        "model_env": "ANTHROPIC_MODEL",
        "default_base_url": "https://api.anthropic.com",
        "default_model": "claude-sonnet-4-5",
    },
    "openai": {
        "style": "openai",
        "key_envs": ["OPENAI_API_KEY"],
        "base_url_env": "OPENAI_BASE_URL",
        "model_env": None,
        "default_base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
    },
    "deepseek": {
        "style": "openai",
        "key_envs": ["DEEPSEEK_API_KEY"],
        "base_url_env": "DEEPSEEK_BASE_URL",
        "model_env": None,
        "default_base_url": "https://api.deepseek.com",
        "default_model": "deepseek-v4-flash",
    },
}


def _first_env(names: list[str]) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


class ApiBackend(Backend):
    """直连 LLM API；api key 从环境变量读取，绝不写进文件。"""

    kind = "api"

    def __init__(
        self,
        provider: str = "anthropic",
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        api_key_env: str | None = None,
        max_tokens: int = 32768,
        thinking: str | None = "disabled",
    ):
        spec = _PROVIDERS.get(provider)
        if spec is None:
            raise ValueError(f"不支持的 provider: {provider}")
        if max_tokens <= 0:
            raise ValueError("--max-tokens 必须为正整数")
        self.provider = provider
        self.style = spec["style"]
        self.max_tokens = max_tokens
        self.thinking = thinking

        if api_key:
            self.api_key = api_key
        elif api_key_env:
            self.api_key = os.environ.get(api_key_env)
        else:
            self.api_key = _first_env(spec["key_envs"])

        self.base_url = (
            base_url
            or os.environ.get(spec["base_url_env"])
            or spec["default_base_url"]
        )
        model_env = spec.get("model_env")
        self.model = (
            model
            or (os.environ.get(model_env) if model_env else None)
            or spec["default_model"]
        )

    def run(self, task, *, cwd, timeout_s=600):
        start = time.perf_counter()
        if not self.api_key:
            ms = int((time.perf_counter() - start) * 1000)
            return RunResult(
                "", "缺少 API key：请设置对应环境变量（或 --api-key-env 指定变量名）", 2, ms, None
            )
        try:
            if self.style == "anthropic":
                text, thinking, tokens = self._call_anthropic(task, timeout_s)
            else:
                text, thinking, tokens = self._call_openai(task, timeout_s)
            ms = int((time.perf_counter() - start) * 1000)
            return RunResult(text, "", 0, ms, tokens, thinking)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            ms = int((time.perf_counter() - start) * 1000)
            return RunResult("", f"API HTTP {exc.code}: {body[:2000]}", 1, ms, None)
        except Exception as exc:
            ms = int((time.perf_counter() - start) * 1000)
            return RunResult("", f"API 调用失败: {exc}", 1, ms, None)

    def describe(self) -> str:
        return f"api: {self.provider}/{self.model}"

    def metadata(self) -> dict:
        """返回模型调用元数据；只暴露 key 是否存在，绝不包含 key 本身。"""
        return {
            "kind": self.kind,
            "provider": self.provider,
            "style": self.style,
            "model": self.model,
            "base_url": self.base_url,
            "max_tokens": self.max_tokens,
            "thinking": self.thinking,
            "api_key_set": bool(self.api_key),
        }

    def _headers(self) -> dict:
        if self.style == "anthropic":
            return {
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            }
        return {
            "content-type": "application/json",
            "authorization": f"Bearer {self.api_key}",
        }

    def _post(self, url: str, payload: dict, timeout_s: int) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers=self._headers(), method="POST"
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _call_anthropic(self, task: str, timeout_s: int) -> tuple[str, str, int | None]:
        url = self.base_url.rstrip("/") + "/v1/messages"
        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": task}],
        }
        if self.thinking in ("enabled", "disabled"):
            payload["thinking"] = {"type": self.thinking}
        data = self._post(url, payload, timeout_s)
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        for block in data.get("content", []):
            if not isinstance(block, dict):
                continue
            btype = block.get("type", "")
            if btype == "text":
                text_parts.append(block.get("text", ""))
            elif btype == "thinking":
                thinking_parts.append(block.get("thinking", ""))
        text = "".join(text_parts)
        thinking = "\n\n".join(t for t in thinking_parts if t)
        if not text and thinking:
            text = thinking
        usage = data.get("usage")
        tokens = sum_usage(usage, "input_tokens", "output_tokens")
        if tokens is not None:
            cache_keys = ("cache_creation_input_tokens", "cache_read_input_tokens")
            cache_tokens = sum_usage(usage, *(key for key in cache_keys if key in usage))
            tokens = None if cache_tokens is None else tokens + cache_tokens
        return text, thinking, tokens

    def _call_openai(self, task: str, timeout_s: int) -> tuple[str, None, int | None]:
        url = self.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": task}],
        }
        if self.thinking in ("enabled", "disabled"):
            payload["thinking"] = {"type": self.thinking}
        data = self._post(url, payload, timeout_s)
        choices = data.get("choices", [])
        text = ""
        if choices and isinstance(choices[0], dict):
            text = choices[0].get("message", {}).get("content", "")
        usage = data.get("usage")
        tokens = token_count(usage.get("total_tokens")) if isinstance(usage, dict) else None
        if tokens is None:
            tokens = sum_usage(usage, "prompt_tokens", "completion_tokens")
        return text, None, tokens


def add_backend_args(parser) -> None:
    """给 argparse 解析器统一添加执行器后端参数。"""
    parser.add_argument(
        "--backend",
        choices=("cli", "api"),
        default="cli",
        help="执行器后端：cli（任意命令行）或 api（直连 LLM API）",
    )
    parser.add_argument(
        "--executor",
        help="cli 后端：执行器命令，如 'claude -p' 或 'codex exec --json'",
    )
    parser.add_argument(
        "--executor-mode",
        choices=("stdin", "arg"),
        default="stdin",
        help="cli 后端：任务经 stdin 或 argv 传入",
    )
    parser.add_argument(
        "--provider",
        choices=tuple(_PROVIDERS),
        default="anthropic",
        help="api 后端：模型提供商",
    )
    parser.add_argument(
        "--model", help="api 后端：模型名（默认读 provider 环境变量或内置默认）"
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=32768,
        help="api 后端：传给服务端的单次生成 token 限制（不含输入，不是成本上限）",
    )
    parser.add_argument(
        "--thinking",
        choices=("default", "enabled", "disabled"),
        default="disabled",
        help="api 后端：DeepSeek 等推理模型的思考模式（默认 disabled，避免推理吞掉输出预算）",
    )
    parser.add_argument(
        "--base-url",
        help="api 后端：API base url（默认读 provider 环境变量，如 ANTHROPIC_BASE_URL）",
    )
    parser.add_argument(
        "--api-key-env",
        help="api 后端：读取 API key 的环境变量名（默认按 provider 自动识别）",
    )


def resolve_backend(args) -> Backend:
    """根据命令行参数构造执行器后端。"""
    if getattr(args, "backend", "cli") == "api":
        return ApiBackend(
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            api_key_env=args.api_key_env,
            max_tokens=args.max_tokens,
            thinking=None if args.thinking == "default" else args.thinking,
        )
    if not args.executor:
        raise ValueError("cli 后端需要 --executor（或改用 --backend api）")
    return CliBackend(parse_executor(args.executor), task_via=args.executor_mode)
