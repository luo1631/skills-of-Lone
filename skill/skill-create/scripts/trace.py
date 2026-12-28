#!/usr/bin/env python3
"""结构化追踪与预算：JSONL 事件日志 + 令牌预算（纯标准库）。

设计目标（对齐社区常用约定）：
- 事件日志用 JSONL（一行一个 JSON 对象），随时 flush，方便实时 tail / 后续解析
- 事件带统一字段：ts（UTC ISO8601）、event、以及各自上下文
- 记录用量，并在累计观测阈值到达或用量未知时停止下一次调用
"""

import json
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TraceLogger:
    """把运行事件写成 JSONL，每行一个事件，随时 flush。"""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: str, **fields) -> None:
        record = {"ts": _now(), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


class TokenBudget:
    """按调用后的用量停止后续调用。当前调用可能跨过阈值。"""

    def __init__(self, max_total_tokens: int | None):
        if max_total_tokens is not None and max_total_tokens <= 0:
            raise ValueError("累计 token 观测阈值必须为正数")
        self.max_total_tokens = max_total_tokens
        self.known_tokens = 0
        self.unknown_calls = 0

    @property
    def used(self) -> int | None:
        return None if self.unknown_calls else self.known_tokens

    @property
    def stopped(self) -> bool:
        return self.max_total_tokens is not None and (
            self.unknown_calls > 0 or self.known_tokens >= self.max_total_tokens
        )

    def consume(self, tokens: int | None) -> bool:
        """记录一次调用的 token，返回是否仍允许继续。"""
        if type(tokens) is int and tokens >= 0:
            self.known_tokens += tokens
        else:
            self.unknown_calls += 1
        return not self.stopped

    def reason(self) -> str | None:
        if not self.stopped:
            return None
        if self.unknown_calls:
            return f"有 {self.unknown_calls} 次调用用量未知，停止后续调用"
        return f"累计观测用量 {self.known_tokens} 已达到阈值 {self.max_total_tokens}"

    def metadata(self) -> dict:
        return {
            "budget_used": self.used,
            "budget_known_tokens": self.known_tokens,
            "budget_unknown_calls": self.unknown_calls,
            "token_stop_threshold": self.max_total_tokens,
        }


def add_run_limit_args(parser) -> None:
    parser.add_argument(
        "--stop-after-tokens", "--max-total-tokens", type=int,
        help="累计观测 token 停止阈值；用量未知或达到阈值后停止后续调用",
    )
    parser.add_argument("--max-runs", type=int, help="本次最多启动的调用次数")


def validate_run_limits(parser, args) -> None:
    for name in ("stop_after_tokens", "max_runs"):
        value = getattr(args, name)
        if value is not None and value <= 0:
            parser.error(f"--{name.replace('_', '-')} 必须为正整数")


def load_events(path: Path) -> list[dict]:
    """读取 trace.jsonl，返回事件列表（跳过空行与非法行）。"""
    events: list[dict] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def run_index(events: list[dict]) -> dict:
    """把 run_end 事件按 (id, config/run) 建索引，便于按运行取 stdout/stderr/thinking。"""
    index: dict = {}
    for event in events:
        rid = event.get("eval_id") if event.get("eval_id") is not None else event.get("query_id")
        cfg = event.get("config") if event.get("config") is not None else event.get("run")
        key = (rid, cfg)
        if event.get("event") == "run_end":
            index[key] = event
        elif event.get("event") == "run_start" and (
            event.get("run_identity") or event.get("input_discovery") or index.get(key, {}).get("input_discovery")
        ):
            index.pop(key, None)
    return index


def grade_attempt_keys(events: list[dict]) -> set[tuple]:
    """已有重评记录的运行不能回退读取旧 grading.json。"""
    return {
        (event.get("eval_id", event.get("query_id")), event.get("config", event.get("run")))
        for event in events if event.get("event") in ("grade_start", "grade_error")
    }


def grade_index(events: list[dict]) -> dict:
    """保留最后一次评分；开始重评或失败时撤销旧结果，避免回退到过期成功。"""
    index: dict = {}
    for event in events:
        if event.get("event") not in ("grade", "grade_start", "grade_error"):
            continue
        rid = event.get("eval_id") if event.get("eval_id") is not None else event.get("query_id")
        cfg = event.get("config") if event.get("config") is not None else event.get("run")
        if event["event"] == "grade":
            index[(rid, cfg)] = event
        else:
            index.pop((rid, cfg), None)
    return index


def score_index(events: list[dict]) -> dict:
    """保留最后一次 rubric 评分；重评开始或失败后不再暴露旧分数。"""
    index: dict = {}
    for event in events:
        if event.get("event") not in ("score", "score_start", "score_error"):
            continue
        rid = event.get("eval_id") if event.get("eval_id") is not None else event.get("query_id")
        cfg = event.get("config") if event.get("config") is not None else event.get("run")
        if event["event"] == "score":
            index[(rid, cfg)] = event
        else:
            index.pop((rid, cfg), None)
    return index
