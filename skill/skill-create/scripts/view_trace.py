#!/usr/bin/env python3
"""追踪查看器：把 trace.jsonl 汇总成文本或 HTML，便于 agent 与用户快速复盘。

用法：
    python scripts/view_trace.py <iteration-dir>             # 文本摘要
    python scripts/view_trace.py <iteration-dir> --html       # 生成 trace.html
    python scripts/view_trace.py <iteration-dir> --json       # 输出结构化 JSON
"""

import argparse
import html
import json
import sys
from pathlib import Path


def find_trace(path: Path) -> Path:
    if path.is_file():
        return path
    candidate = path / "trace.jsonl"
    if candidate.exists():
        return candidate
    # trigger 评估的 trace 在 iteration-N/trigger/trace.jsonl
    for found in sorted(path.rglob("trace.jsonl")):
        return found
    return candidate


def load_events(path: Path) -> list[dict]:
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


def summarize(events: list[dict]) -> dict:
    ends = [e for e in events if e.get("event") == "run_end"]
    starts = [e for e in events if e.get("event") == "run_start"]
    skips = [e for e in events if e.get("event") == "run_skip"]
    analysis = [e for e in events if e.get("event") == "analysis"]
    feedbacks = [e for e in events if e.get("event") == "feedback"]
    improves = [e for e in events if e.get("event") == "improve"]
    materializes = [e for e in events if e.get("event") == "materialize"]
    skill_reviews = [e for e in events if e.get("event") == "skill_review"]
    status_count = {"ok": 0, "timeout": 0, "error": 0}
    total_tokens = 0
    runs = []
    non_ok = []
    for e in ends:
        status = e.get("status", "error")
        status_count[status] = status_count.get(status, 0) + 1
        tokens = e.get("tokens")
        if isinstance(tokens, int):
            total_tokens += tokens
        run = {
            "id": e.get("eval_id") if e.get("eval_id") is not None else e.get("query_id"),
            "config": e.get("config") if e.get("config") is not None else e.get("run"),
            "status": status,
            "triggered": e.get("triggered"),
            "exit_code": e.get("exit_code"),
            "duration_ms": e.get("duration_ms"),
            "tokens": tokens,
            "thinking_chars": len(e.get("thinking") or ""),
        }
        runs.append(run)
        if status != "ok":
            non_ok.append(run)
    backend = None
    model = None
    for e in events:
        meta = e.get("backend_meta")
        if not isinstance(meta, dict):
            continue
        backend = meta
        if meta.get("kind") == "api":
            model = f"{meta.get('provider')}/{meta.get('model')}"
        elif meta.get("kind") == "cli":
            command = " ".join(meta.get("command", []))
            model = f"cli: {command} (task_via={meta.get('task_via', '?')})"
        else:
            model = str(meta.get("kind"))
        break
    return {
        "events": len(events),
        "run_start": len(starts),
        "run_end": len(ends),
        "run_skip": len(skips),
        "analysis": len(analysis),
        "feedback": len(feedbacks),
        "improve": len(improves),
        "materialize": len(materializes),
        "skill_review": len(skill_reviews),
        "status_count": status_count,
        "total_tokens": total_tokens,
        "backend": backend,
        "model": model,
        "runs": runs,
        "non_ok": non_ok,
    }


def render_text(summary: dict) -> str:
    lines = [
        "追踪摘要",
        "========",
    ]
    if summary.get("model"):
        lines.append(f"模型/执行器: {summary['model']}")
    lines += [
        f"事件总数: {summary['events']}",
        f"运行开始: {summary['run_start']} | 运行结束: {summary['run_end']} | 跳过: {summary['run_skip']}",
        f"落盘: {summary.get('materialize', 0)} | 质量评审: {summary.get('skill_review', 0)} | 分析: {summary.get('analysis', 0)} | 反馈: {summary.get('feedback', 0)} | 改进: {summary.get('improve', 0)}",
        f"状态: ok={summary['status_count'].get('ok', 0)} "
        f"timeout={summary['status_count'].get('timeout', 0)} "
        f"error={summary['status_count'].get('error', 0)}",
        f"累计 tokens: {summary['total_tokens']}",
    ]
    if summary["non_ok"]:
        lines.append("")
        lines.append("非 ok 运行：")
        for item in summary["non_ok"]:
            lines.append(
                f"  - {item['id']}/{item['config']}: {item['status']} "
                f"(exit={item['exit_code']}, {item['duration_ms']}ms, tokens={item['tokens']}, thinking={item['thinking_chars']}字)"
            )
    return "\n".join(lines)


def render_html(summary: dict) -> str:
    def color(status: str) -> str:
        return {
            "ok": "#1a7f37",
            "timeout": "#b35900",
            "error": "#cf222e",
        }.get(status, "#57606a")

    rows = []
    for item in summary.get("runs", []):
        triggered = ""
        if item.get("triggered") is not None:
            triggered = "触发" if item["triggered"] else "未触发"
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(item['id']))}</td>"
            f"<td>{html.escape(str(item['config']))}</td>"
            f"<td style='color:{color(item['status'])};font-weight:600'>{html.escape(item['status'])}</td>"
            f"<td>{html.escape(str(item['exit_code']))}</td>"
            f"<td>{html.escape(str(item['duration_ms']))}</td>"
            f"<td>{html.escape(str(item['tokens']))}</td>"
            f"<td>{html.escape(triggered)}</td>"
            f"<td>{html.escape(str(item['thinking_chars']))}</td>"
            "</tr>"
        )
    table = (
        "<style>"
        "table{border-collapse:collapse;width:100%;font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif}"
        "th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left;font-size:13px}"
        "th{background:#f6f8fa}"
        "</style>"
        "<table>"
        "<tr><th>eval/query</th><th>config/run</th><th>状态</th><th>退出码</th>"
        "<th>耗时(ms)</th><th>tokens</th><th>触发</th><th>思考(字)</th></tr>"
        + "".join(rows)
        + "</table>"
    )
    body = (
        f"<h1>追踪摘要</h1>"
        f"<p>{('模型/执行器: ' + html.escape(str(summary.get('model', ''))) + ' ｜ ') if summary.get('model') else ''}"
        f"事件 {summary['events']} ｜ 运行 {summary['run_end']} ｜ "
        f"落盘 {summary.get('materialize', 0)} ｜ 质量评审 {summary.get('skill_review', 0)} ｜ 分析 {summary.get('analysis', 0)} ｜ 反馈 {summary.get('feedback', 0)} ｜ 改进 {summary.get('improve', 0)} ｜ "
        f"ok={summary['status_count'].get('ok', 0)} "
        f"timeout={summary['status_count'].get('timeout', 0)} "
        f"error={summary['status_count'].get('error', 0)} ｜ "
        f"累计 tokens={summary['total_tokens']}</p>"
        + (table if rows else "<p>没有可展示的运行记录。</p>")
    )
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<title>追踪摘要</title></head><body>"
        + body
        + "</body></html>"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="查看追踪日志（trace.jsonl）")
    parser.add_argument("path", help="迭代目录或 trace.jsonl 路径")
    parser.add_argument("--html", action="store_true", help="生成 trace.html")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 摘要")
    args = parser.parse_args()

    trace_path = find_trace(Path(args.path))
    if not trace_path.exists():
        print(f"错误: 找不到 trace.jsonl（查找路径: {trace_path}）")
        sys.exit(1)

    events = load_events(trace_path)
    if not events:
        print(f"错误: {trace_path} 为空或无法解析")
        sys.exit(1)

    summary = summarize(events)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if args.html:
        out = trace_path.parent / "trace.html"
        out.write_text(render_html(summary), encoding="utf-8")
        print(f"已生成: {out}")
        return
    print(render_text(summary))


if __name__ == "__main__":
    main()
