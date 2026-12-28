#!/usr/bin/env python3
"""评估分析：把运行+评分结果综合成可执行的改进建议（统一 trace 流的中间环节）。

链路：eval_runner → grade.py → analyze.py（本脚本）→ improve.py → 重跑评估

两种模式：
    --mode offline  确定性启发式（不调模型）：识别待归因失败、缺配置、全挂用例
    --mode llm      用 agents/analyzer.md 提示词做客观分析（默认，需后端）

输出：
    - analysis 事件写入 <iteration-dir>/trace.jsonl（与 run/grade/feedback/improve 同一流）
    - <iteration-dir>/analysis.json + analysis.md（供人阅读）

用法：
    python scripts/analyze.py <iteration-dir> --mode offline
    python scripts/analyze.py <iteration-dir> --skill-path <skill> \
        --mode llm --provider anthropic --model deepseek-v4-flash
"""

import argparse
import json
import re
import sys
from pathlib import Path

from executor import add_backend_args, resolve_backend
from trace import TraceLogger, grade_index, load_events, run_index, score_index
from grade import validate_rubric

ANALYZER_MD = Path(__file__).resolve().parent.parent / "agents" / "analyzer.md"
MAX_EVIDENCE_CHARS = 3000


def extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def collect_run_items(iteration_dir: Path) -> tuple[list[dict], dict, dict]:
    """读取 trace，返回 (逐运行明细, benchmark, run_ends)。"""
    trace_path = iteration_dir / "trace.jsonl"
    events = load_events(trace_path) if trace_path.exists() else []
    run_ends = run_index(events)
    grades = grade_index(events)
    scores = score_index(events)

    items: list[dict] = []
    for (rid, cfg), run_event in run_ends.items():
        grade_event = grades.get((rid, cfg))
        if not grade_event:
            score_event = scores.get((rid, cfg))
            parsed = validate_rubric(score_event, cfg)
            if parsed is None:
                continue
            dimensions, overall = parsed
            grade_event = {
                "summary": {
                    "passed": overall.get("passed"),
                    "score": overall.get("score"),
                    "verdict": overall.get("verdict"),
                    "summary": overall.get("summary"),
                    "total": None,
                    "pass_rate": None,
                },
                "expectations": [
                    {
                        "text": f"{d.get('name', '')} ({d.get('score')}/5)",
                        "passed": d["passed"],
                        "evidence": str(d.get("evidence", ""))[:MAX_EVIDENCE_CHARS],
                    }
                    for d in dimensions
                    if isinstance(d, dict) and d.get("name")
                ],
            }
        if not grade_event or "summary" not in grade_event:
            continue
        expectations = [
            {
                "text": exp.get("text", ""),
                "passed": bool(exp.get("passed")),
                "evidence": str(exp.get("evidence", ""))[:MAX_EVIDENCE_CHARS],
            }
            for exp in grade_event.get("expectations", [])
            if isinstance(exp, dict)
        ]
        items.append(
            {
                "eval_id": rid,
                "eval_name": run_event.get("eval_name"),
                "config": cfg,
                "status": run_event.get("status"),
                "tokens": run_event.get("tokens"),
                "duration_ms": run_event.get("duration_ms"),
                "summary": grade_event.get("summary"),
                "expectations": expectations,
                "stdout_excerpt": (run_event.get("stdout") or "")[:600],
            }
        )

    benchmark = {}
    benchmark_path = iteration_dir / "benchmark.json"
    if benchmark_path.exists():
        try:
            benchmark = json.loads(benchmark_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            benchmark = {}
    return items, benchmark, run_ends


def build_offline_analysis(items: list[dict], benchmark: dict) -> dict:
    """确定性启发式分析：不调用模型，用于冒烟与离线兜底。"""
    findings: list[dict] = []
    recommendations: list[dict] = []
    assertion_fixes: list[dict] = []

    counts: dict[str, dict] = {}
    for item in items:
        for exp in item["expectations"]:
            text = exp.get("text", "")
            if not text:
                continue
            entry = counts.setdefault(text, {"passed": 0, "total": 0, "configs": set()})
            entry["total"] += 1
            if exp.get("passed"):
                entry["passed"] += 1
            entry["configs"].add(item["config"])

    fid = 0
    for text, entry in counts.items():
        if entry["passed"] == 0 and entry["total"] >= 2:
            fid += 1
            findings.append(
                {
                    "id": fid,
                    "category": "process_issue",
                    "severity": "medium",
                    "evidence": f"断言在 {entry['total']} 次运行中全部未通过（配置: {', '.join(sorted(entry['configs']))}）",
                    "description": f"断言“{text}”全失败，当前仅记录待归因状态；需结合任务边界、输入难度、输出证据和评分过程确认原因",
                }
            )

    by_eval: dict = {}
    for item in items:
        by_eval.setdefault(item["eval_id"], []).append(item)
    for rid, runs in by_eval.items():
        ws = [r for r in runs if r["config"] == "with_skill"]
        if (
            ws
            and ws[0]["summary"]
            and ws[0]["summary"].get("pass_rate") is not None
            and ws[0]["summary"].get("pass_rate", 0) == 0
        ):
            fid += 1
            findings.append(
                {
                    "id": fid,
                    "category": "process_issue",
                    "severity": "medium",
                    "evidence": f"eval-{rid} with_skill pass_rate=0",
                    "description": f"eval-{rid} 在带技能配置下 0 通过，原因待归因；需核对任务难度、边界输入、输出证据和评分器，不能仅据此归罪技能",
                }
            )

    for config in ("with_skill", "without_skill"):
        if not any(item["config"] == config for item in items):
            fid += 1
            findings.append(
                {
                    "id": fid,
                    "category": "process_issue",
                    "severity": "medium",
                    "evidence": f"缺少 {config} 配置的运行",
                    "description": f"缺少 {config} 配置的运行，基准对比不完整",
                }
            )

    notes = benchmark.get("notes", [])
    for note in notes:
        if any(str(note) in str(f.get("description", "")) for f in findings):
            continue
        fid += 1
        findings.append(
            {
                "id": fid,
                "category": "process_issue",
                "severity": "medium",
                "evidence": "aggregate.py 分析笔记",
                "description": str(note),
            }
        )

    summary = (
        f"共分析 {len(items)} 次运行；发现 {len(findings)} 个问题"
        + "。全失败或带技能 0 通过仅记录待归因状态，建议先用 LLM 分析确认根因，再进入改进。"
    )
    return {
        "findings": findings,
        "recommendations": recommendations,
        "assertion_fixes": assertion_fixes,
        "summary": summary,
        "mode": "offline",
    }


def build_llm_prompt(skill_name: str, iteration_dir: Path, items: list[dict], benchmark: dict) -> str:
    analyzer = ANALYZER_MD.read_text(encoding="utf-8")
    lines = [
        "你是评估分析代理。请严格按以下指令工作：",
        "",
        analyzer,
        "",
        "## 本次迭代材料",
        f"技能：{skill_name}",
        f"迭代目录：{iteration_dir}",
        f"模型/执行器：{benchmark.get('metadata', {}).get('model') or '未知'}",
        "",
        "### benchmark 汇总",
        json.dumps(benchmark.get("run_summary", {}), ensure_ascii=False, indent=2),
        "",
        "### 逐运行明细",
    ]
    for item in items:
        lines.append(f"- eval-{item['eval_id']} {item.get('eval_name')} [{item['config']}]")
        lines.append(f"  状态={item.get('status')} tokens={item.get('tokens')} 耗时={item.get('duration_ms')}ms")
        if item.get("summary"):
            if item["summary"].get("pass_rate") is not None:
                lines.append(
                    f"  评分={item['summary'].get('passed', 0)}/{item['summary'].get('total', 0)}"
                    f" pass_rate={item['summary'].get('pass_rate')}"
                )
            else:
                lines.append(
                    f"  质量分={item['summary'].get('score')} "
                    f"verdict={item['summary'].get('verdict')} "
                    f"评分摘要={item['summary'].get('summary', '')[:200]}"
                )
        for exp in item["expectations"]:
            mark = "PASS" if exp["passed"] else "FAIL"
            lines.append(f"  - [{mark}] {exp['text']} 证据: {exp.get('evidence', '')[:200]}")
        if any(not exp["passed"] for exp in item["expectations"]):
            lines.append(f"  输出摘录: {item.get('stdout_excerpt', '')[:300]}")
    if benchmark.get("notes"):
        lines += ["", "### 聚合分析笔记"] + [f"- {note}" for note in benchmark["notes"]]
    lines.append("")
    lines.append("只输出 JSON。")
    return "\n".join(lines)


def render_markdown(skill_name: str, analysis: dict) -> str:
    lines = [f"# 评估分析: {skill_name}", ""]
    lines.append(f"- 模式: {analysis.get('mode')}")
    lines.append(f"- 总结: {analysis.get('summary', '')}")
    lines.append("")
    lines.append("## 发现")
    lines.append("")
    lines.append("| # | 类别 | 严重度 | 证据 | 说明 |")
    lines.append("|---|---|---|---|---|")
    for f in analysis.get("findings", []):
        lines.append(
            f"| {f.get('id')} | {f.get('category')} | {f.get('severity')} "
            f"| {str(f.get('evidence', '')).replace('|', '\\|')} | {str(f.get('description', '')).replace('|', '\\|')} |"
        )
    lines.append("")
    lines.append("## 建议")
    lines.append("")
    for r in analysis.get("recommendations", []):
        lines.append(
            f"- [{r.get('priority', 'P2')}] {r.get('target')}: {r.get('action')}（依据: {r.get('rationale', '')}）"
        )
    lines.append("")
    lines.append("## 断言修正建议")
    lines.append("")
    for fix in analysis.get("assertion_fixes", []):
        lines.append(f"- 原断言: {fix.get('text', '')}")
        lines.append(f"  问题: {fix.get('issue', '')}")
        lines.append(f"  建议: {fix.get('suggestion', '')}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="分析一次评估迭代并写入统一 trace 流")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--skill-path", help="技能目录路径（读取技能名）")
    parser.add_argument("--mode", choices=("llm", "offline"), default="llm")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--retries", type=int, default=2, help="JSON 解析失败时的重试次数")
    add_backend_args(parser)
    args = parser.parse_args()

    iteration_dir = Path(args.iteration_dir)
    if not iteration_dir.is_dir():
        print(f"错误: {iteration_dir} 不是目录")
        sys.exit(1)

    skill_name = (Path(args.skill_path).name if args.skill_path else "unknown")
    items, benchmark, _ = collect_run_items(iteration_dir)
    if not items:
        print("错误: 没有可分析的评分结果（先运行 eval_runner + grade.py）")
        sys.exit(1)

    trace_path = iteration_dir / "trace.jsonl"
    trace = TraceLogger(trace_path)

    if args.mode == "offline":
        analysis = build_offline_analysis(items, benchmark)
    else:
        backend = resolve_backend(args)
        prompt = build_llm_prompt(skill_name, iteration_dir, items, benchmark)
        data = None
        result = None
        for attempt in range(args.retries + 1):
            if attempt > 0:
                prompt += (
                    "\n\n注意：你上次没有返回合法 JSON。"
                    "请只输出一个 JSON 对象，不要 markdown 围栏、不要任何其他文字。"
                )
            result = backend.run(prompt, cwd=iteration_dir, timeout_s=args.timeout)
            if result.exit_code != 0:
                print(f"错误: 执行器退出码 {result.exit_code}")
                print(result.stderr[:2000])
                break
            data = extract_json(result.stdout)
            if data is not None and "findings" in data:
                break
        if data is None or "findings" not in data:
            print("错误: 重试后仍未能从输出解析出 findings")
            if result:
                print(result.stdout[:3000])
            sys.exit(1)
        analysis = data
        analysis["mode"] = "llm"
        analysis["backend"] = backend.metadata()

    trace.log(
        "analysis",
        skill_name=skill_name,
        iteration_dir=str(iteration_dir),
        mode=analysis.get("mode"),
        backend=analysis.get("backend"),
        summary=analysis.get("summary", ""),
        findings=analysis.get("findings", []),
        recommendations=analysis.get("recommendations", []),
        assertion_fixes=analysis.get("assertion_fixes", []),
    )

    (iteration_dir / "analysis.json").write_text(
        json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (iteration_dir / "analysis.md").write_text(
        render_markdown(skill_name, analysis), encoding="utf-8"
    )

    print(f"已生成: {iteration_dir / 'analysis.json'}")
    print(f"已生成: {iteration_dir / 'analysis.md'}")
    print(f"analysis 事件已写入: {trace_path}")
    print(f"发现 {len(analysis.get('findings', []))} 个问题，"
          f"建议 {len(analysis.get('recommendations', []))} 条")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[已中断] 本次分析已停止。")
        sys.exit(130)
