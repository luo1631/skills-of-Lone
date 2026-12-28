#!/usr/bin/env python3
"""生成自包含的评估审查页（HTML）：定性输出 + 定量基准 + 反馈收集。

用法：
    python scripts/review.py <skill>-workspace/iteration-1 [--output review.html]

产物是一个独立 HTML 文件，无需服务器；浏览器打开后填写反馈，
点“导出反馈”会下载 feedback.json（字段对齐官方：reviews[].run_id/feedback/timestamp）。
"""

import argparse
import html
import json
import re
from pathlib import Path

from aggregate import COMMON_DIMS, build_summary, collect_runs
from aggregate import ABSOLUTE_RUBRIC_VERSION
from trace import TraceLogger, grade_attempt_keys, grade_index, load_events, run_index

MAX_PREVIEW_CHARS = 20_000


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def sync_feedback_to_trace(iteration_dir: Path, feedback_map: dict) -> int:
    """把 review 收集到的人工反馈写入统一 trace 流（feedback 事件，幂等）。"""
    trace_path = iteration_dir / "trace.jsonl"
    if not trace_path.exists():
        return 0
    events = load_events(trace_path)
    recorded = {e.get("run_id") for e in events if e.get("event") == "feedback"}
    trace = TraceLogger(trace_path)
    added = 0
    for run_id, text in feedback_map.items():
        if text.strip() and run_id not in recorded:
            trace.log("feedback", run_id=run_id, feedback=text, source="human")
            added += 1
    return added


def collect_eval_cards(iteration_dir: Path) -> list[dict]:
    cards = []
    trace_index = {}
    grades = {}
    attempts = set()
    trace_path = iteration_dir / "trace.jsonl"
    if trace_path.exists():
        events = load_events(trace_path)
        trace_index = run_index(events)
        grades = grade_index(events)
        attempts = grade_attempt_keys(events)
    for eval_dir in sorted(iteration_dir.glob("eval-*")):
        if not eval_dir.is_dir():
            continue
        match = re.match(r"^eval-(\d+)", eval_dir.name)
        eval_id = int(match.group(1)) if match else None
        runs = []
        for config_dir in sorted(eval_dir.iterdir()):
            if not config_dir.is_dir():
                continue
            config = config_dir.name
            texts: dict[str, str] = {}
            for name in ("prompt.txt", "stdout.txt", "stderr.txt"):
                path = config_dir / name
                if path.exists():
                    texts[name] = path.read_text(encoding="utf-8", errors="replace")
            trace_event = trace_index.get((eval_id, config)) if eval_id is not None else None
            if trace_event:
                texts.setdefault("prompt.txt", trace_event.get("prompt") or "")
                texts.setdefault("stdout.txt", trace_event.get("stdout") or "")
                texts.setdefault("stderr.txt", trace_event.get("stderr") or "")
            outputs = []
            outputs_dir = config_dir / "outputs"
            if outputs_dir.is_dir():
                for path in sorted(outputs_dir.iterdir()):
                    if path.is_file() and path.stat().st_size <= 200_000:
                        outputs.append(
                            {
                                "name": path.name,
                                "content": path.read_text(
                                    encoding="utf-8", errors="replace"
                                )[:MAX_PREVIEW_CHARS],
                            }
                        )
            grading = grades.get((eval_id, config))
            if grading is None and (eval_id, config) not in attempts:
                grading = read_json(config_dir / "grading.json")
            runs.append(
                {
                    "run_id": f"{eval_dir.name}-{config}",
                    "config": config,
                    "prompt": texts.get("prompt.txt", ""),
                    "stdout": texts.get("stdout.txt", ""),
                    "stderr": texts.get("stderr.txt", ""),
                    "outputs": outputs,
                    "grading": grading or {},
                }
            )
        cards.append({"name": eval_dir.name, "runs": runs})
    return cards


def build_summary_rows(benchmark: dict) -> str:
    summary = benchmark.get("run_summary", {})
    rows = ["| 指标 | with_skill | without_skill | delta（运行指标） |", "|---|---|---|---|"]

    def fmt(stat):
        return "—" if stat is None else f"{stat['mean']} ± {stat['stddev']}"

    for key, label in (("pass_rate", "pass_rate"), ("time_seconds", "time_seconds"), ("tokens", "tokens")):
        ws = summary.get("with_skill", {}).get(key) if summary.get("with_skill") else None
        bs = summary.get("without_skill", {}).get(key) if summary.get("without_skill") else None
        delta = summary.get("delta", {}).get(key) if summary.get("delta") else None
        rows.append(f"| {label} | {fmt(ws)} | {fmt(bs)} | {delta or '—'} |")
    return "\n".join(rows)


def comparison_basis_for(benchmark: dict) -> dict | None:
    """读取当前或历史 benchmark 的比较口径标记。"""
    basis = benchmark.get("metadata", {}).get("comparison_basis")
    if isinstance(basis, dict):
        return basis
    basis = benchmark.get("comparison_basis")
    return basis if isinstance(basis, dict) else None


def has_current_comparison_basis(benchmark: dict) -> bool:
    basis = comparison_basis_for(benchmark)
    return bool(
        basis
        and basis.get("version") == "common_dimensions_v1"
        and basis.get("dimensions") == list(COMMON_DIMS)
        and (benchmark.get("metadata", {}).get("decision_basis") or {}).get("version")
        == ABSOLUTE_RUBRIC_VERSION
    )


def build_comparison_summary(benchmark: dict) -> str:
    """在原评分表后显示当前口径摘要；旧 benchmark 不展示旧 Δ 或结论。"""
    score_summary = benchmark.get("score_summary") or {}
    if not has_current_comparison_basis(benchmark):
        decision_version = (benchmark.get("metadata", {}).get("decision_basis") or {}).get("version")
        if decision_version == "legacy":
            return (
                '<p class="meta">历史 benchmark 使用 legacy 评分口径；其中的质量 Δ 仅供参考，'
                '不能按 absolute_quality_v2 解释，请使用同一版本重新评分。</p>'
            )
        if decision_version == "mixed":
            return '<p class="meta">rubric 版本混合，未形成总体质量结论，请使用同一版本重新评分。</p>'
        if score_summary:
            return (
                '<p class="meta">旧 benchmark 未记录 comparison_basis；其中的配置内总分或质量 Δ '
                '不按当前共同四维口径解释，请重新运行 aggregate.py。</p>'
            )
        return ""

    quality_delta = benchmark.get("quality_delta")
    if not quality_delta:
        return '<p class="meta">当前比较口径为 common_dimensions_v1，但共同四维评分缺失或用例未对齐，跨配置质量比较未评估。</p>'

    def fmt(value):
        return "—" if value is None else f"{value:.3f}" if isinstance(value, (int, float)) else str(value)

    verdict = benchmark.get("verdict") or {}
    status_labels = {
        "effective": "有效",
        "quality_met": "质量达标",
        "needs_improvement": "需改进",
        "not_assessed": "未评估",
    }
    reasons = verdict.get("reasons") or ["无额外依据"]
    absolute = score_summary.get("with_skill", {}).get("absolute_quality") or {}
    case_lines = []
    for config in ("with_skill", "without_skill"):
        for case in (score_summary.get(config, {}).get("absolute_quality") or {}).get("cases", []):
            severe = case.get("severe_failures") or []
            case_lines.append(
                f"{config}/{case.get('eval_name', case.get('eval_id'))}: "
                f"{'达标' if case.get('passed') else '未达标'}，核心严重失败={severe or '无'}"
            )
    return (
        '<p class="meta"><b>绝对质量主结论:</b> '
        f"{html.escape(str(status_labels.get(verdict.get('status'), verdict.get('status', '—'))))}；"
        f"with_skill 共同四维均分 {fmt(absolute.get('common_mean'))}，"
        f"逐例达标 {absolute.get('passed_cases', 0)}/{absolute.get('total_cases', 0)}；"
        f"结论：{html.escape(str(status_labels.get(verdict.get('status'), verdict.get('status', '—'))))}；"
        '<b>质量比较（共同四维均分，可比较）Δ 诊断:</b> '
        f"Δ = {fmt(quality_delta.get('overall_delta'))}；"
        f"with_skill 专属维度均分（门槛，不计入 Δ）= {fmt(quality_delta.get('with_skill_specific_mean'))}；"
        "依据："
        f"{html.escape('；'.join(str(reason) for reason in reasons))}；"
        f"逐例：{html.escape('；'.join(case_lines) or '无')}</p>"
    )


def render(cards: list[dict], benchmark: dict, feedback_map: dict, skill_review: dict | None = None) -> str:
    css = """
    body { font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
           margin: 24px; color: #1f2328; background: #f6f8fa; }
    h1 { font-size: 22px; } h2 { font-size: 18px; margin-top: 28px; }
    .card { background: #fff; border: 1px solid #d0d7de; border-radius: 8px;
            padding: 16px 20px; margin: 16px 0; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    @media (max-width: 900px) { .grid { grid-template-columns: 1fr; } }
    .run { background: #fafbfc; border: 1px solid #e1e4e8; border-radius: 6px; padding: 12px; }
    pre { background: #0d1117; color: #c9d1d9; padding: 10px; border-radius: 6px;
          overflow-x: auto; max-height: 320px; overflow-y: auto; font-size: 12px; }
    textarea { width: 100%; min-height: 72px; font-family: inherit; font-size: 13px; }
    table { border-collapse: collapse; width: 100%; }
    th, td { border: 1px solid #d0d7de; padding: 6px 10px; text-align: left; font-size: 13px; }
    .pass { color: #1a7f37; font-weight: 600; } .fail { color: #cf222e; font-weight: 600; }
    .btn { background: #0969da; color: #fff; border: 0; border-radius: 6px;
           padding: 8px 16px; cursor: pointer; font-size: 14px; }
    .meta { color: #57606a; font-size: 13px; }
    """
    body = [
        f"<h1>技能评估审查: {html.escape(str(benchmark.get('metadata', {}).get('skill_name', '')))}</h1>",
        '<button class="btn" onclick="exportFeedback()">导出反馈 (feedback.json)</button>',
        "<p class=\"meta\">逐用例查看输出，在反馈框填写意见；导出后把 feedback.json 放回迭代目录。</p>",
    ]
    model = benchmark.get("metadata", {}).get("model")
    if model:
        body.append(f'<p class="meta"><b>模型/执行器:</b> {html.escape(str(model))}</p>')

    if benchmark.get("run_summary", {}).get("with_skill") or benchmark.get("run_summary", {}).get("without_skill"):
        body.append("<h2>基准汇总</h2>")
        body.append("<table>" + build_summary_rows(benchmark) + "</table>")

    score_summary = benchmark.get("score_summary") or {}
    if any(score_summary.get(c, {}).get("count") for c in ("with_skill", "without_skill")):
        current_basis = has_current_comparison_basis(benchmark)
        body.append("<h2>LLM 质量评分（配置内诊断）</h2>")
        dim_names = sorted(
            {
                name
                for cfg in ("with_skill", "without_skill")
                for name in score_summary.get(cfg, {}).get("dimensions", {})
            }
        )
        internal_label = (
            "配置内总分（with=六维 / without=四维）"
            if current_basis else "legacy 配置内总分（不用于 Δ，仅供参考）"
        )
        common_label = "共同四维均分（可比较）" if current_basis else "共同四维均分（legacy 诊断）"
        rows = [
            "<tr><th>配置</th><th>" + internal_label + "</th><th>" + common_label + "</th>"
        ] + [f"<th>{html.escape(str(n))}</th>" for n in dim_names] + ["</tr>"]
        for config in ("with_skill", "without_skill"):
            entry = score_summary.get(config)
            if not entry or not entry.get("count"):
                continue
            total = entry["overall"]["mean"] if entry.get("overall") else "—"
            common_summary = entry.get("common_overall") or {}
            common = common_summary.get("mean", "—")
            if isinstance(common, (int, float)):
                common = f"{common:.3f}"
            cells = []
            for name in dim_names:
                stat = entry["dimensions"].get(name)
                cells.append(f"<td>{html.escape(str(stat['mean']) if stat else '—')}</td>")
            rows.append(
                f"<tr><td>{html.escape(config)}</td><td>{html.escape(str(total))}</td>"
                f"<td>{html.escape(str(common))}</td>"
                + "".join(cells)
                + "</tr>"
            )
        body.append("<table>" + "".join(rows) + "</table>")

    body.append(build_comparison_summary(benchmark))

    for note in benchmark.get("notes", []):
        body.append(f'<p class="meta">• {html.escape(note)}</p>')

    if skill_review and skill_review.get("reports"):
        body.append("<h2>技能质量评审（核心）</h2>")
        for report in skill_review["reports"]:
            review = report.get("review", {})
            overall = review.get("overall", {})
            source = report.get("source", "?")
            body.append(
                f'<div class="card"><h3>{html.escape(str(source))} — '
                f'总分 {overall.get("score", "—")}/5</h3>'
                f'<p class="meta">{html.escape(str(review.get("summary", "")))}</p>'
            )
            rows = ["<tr><th>维度</th><th>结果</th><th>得分</th><th>证据</th><th>建议</th></tr>"]
            for d in review.get("dimensions", []):
                mark = "PASS" if d.get("passed") else "FAIL"
                cls = "pass" if d.get("passed") else "fail"
                suggestions = "; ".join(str(s) for s in d.get("suggestions", []))
                rows.append(
                    "<tr>"
                    f"<td>{html.escape(str(d.get('name', '')))}</td>"
                    f'<td class="{cls}">{mark}</td>'
                    f"<td>{html.escape(str(d.get('score', '—')))}</td>"
                    f"<td>{html.escape(str(d.get('evidence', '')))}</td>"
                    f"<td>{html.escape(suggestions)}</td>"
                    "</tr>"
                )
            body.append("<table>" + "".join(rows) + "</table>")
            fixes = overall.get("priority_fixes", [])
            if fixes:
                body.append(
                    '<p class="meta"><b>优先修复:</b> '
                    + "；".join(html.escape(str(f)) for f in fixes)
                    + "</p>"
                )
            body.append("</div>")

    if not cards:
        body.append("<p>没有可展示的运行目录。</p>")

    for card in cards:
        body.append(f'<div class="card"><h2>{html.escape(card["name"])}</h2><div class="grid">')
        for run in card["runs"]:
            parts = [
                f'<div class="run"><h3>{html.escape(run["config"])}</h3>',
                "<p class=\"meta\"><b>Prompt</b></p><pre>" + html.escape(run["prompt"][:2000]) + "</pre>",
                "<p class=\"meta\"><b>stdout</b></p><pre>" + html.escape(run["stdout"][:MAX_PREVIEW_CHARS]) + "</pre>",
            ]
            if run["stderr"].strip():
                parts.append('<p class="meta"><b>stderr</b></p><pre>' + html.escape(run["stderr"][:5000]) + "</pre>")
            for out in run["outputs"]:
                parts.append(
                    f'<p class="meta"><b>输出文件: {html.escape(out["name"])}</b></p>'
                    f'<pre>{html.escape(out["content"])}</pre>'
                )
            grading = run["grading"]
            if grading.get("expectations"):
                rows = [
                    "<tr><th>期望</th><th>结果</th><th>证据</th></tr>",
                ]
                for exp in grading["expectations"]:
                    status = "pass" if exp.get("passed") else "fail"
                    label = "PASS" if exp.get("passed") else "FAIL"
                    rows.append(
                        f"<tr><td>{html.escape(str(exp.get('text', '')))}</td>"
                        f'<td class="{status}">{label}</td>'
                        f"<td>{html.escape(str(exp.get('evidence', '')))}</td></tr>"
                    )
                summary = grading.get("summary", {})
                parts.append(
                    f'<p class="meta"><b>评分</b> ({summary.get("passed", 0)}/{summary.get("total", 0)} '
                    f'通过, graded_by={html.escape(str(grading.get("graded_by", "")))}）</p>'
                )
                parts.append("<table>" + "".join(rows) + "</table>")
            else:
                parts.append('<p class="meta">尚未评分（运行 grade.py 后再看这里）</p>')
            feedback = html.escape(feedback_map.get(run["run_id"], ""))
            parts.append(
                f'<p class="meta"><b>反馈</b></p>'
                f'<textarea data-run-id="{html.escape(run["run_id"])}" placeholder="这个输出哪里有问题？">{feedback}</textarea>'
            )
            parts.append("</div>")
            body.append("".join(parts))
        body.append("</div></div>")

    script = """
    function exportFeedback() {
      var reviews = [];
      document.querySelectorAll('textarea[data-run-id]').forEach(function (ta) {
        if (ta.value.trim() !== '') {
          reviews.push({run_id: ta.dataset.runId, feedback: ta.value,
                        timestamp: new Date().toISOString()});
        }
      });
      var payload = {reviews: reviews, status: 'complete'};
      var blob = new Blob([JSON.stringify(payload, null, 2)],
                          {type: 'application/json;charset=utf-8'});
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'feedback.json';
      a.click();
    }
    """
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<title>技能评估审查</title><style>{css}</style></head><body>"
        + "\n".join(body)
        + f"<script>{script}</script></body></html>"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="生成评估审查页")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--output", help="输出 HTML 路径（默认 <迭代目录>/review.html）")
    args = parser.parse_args()

    iteration_dir = Path(args.iteration_dir)
    if not iteration_dir.is_dir():
        print(f"错误: {iteration_dir} 不是目录")
        sys.exit(1)

    benchmark_path = iteration_dir / "benchmark.json"
    benchmark = read_json(benchmark_path)
    if not benchmark:
        runs, per_config, prelim_runs, prelim_per_config = collect_runs(iteration_dir)
        if runs:
            summary, delta = build_summary(per_config)
            benchmark = {
                "metadata": {"skill_name": "", "evals_run": [], "grading": {}},
                "run_summary": {
                    "with_skill": summary.get("with_skill"),
                    "without_skill": summary.get("without_skill"),
                    "delta": delta,
                },
                "notes": [],
            }

    feedback_map = {}
    feedback_path = iteration_dir / "feedback.json"
    feedback = read_json(feedback_path)
    for review in feedback.get("reviews", []):
        if isinstance(review, dict) and review.get("run_id"):
            feedback_map[review["run_id"]] = review.get("feedback", "")

    synced = sync_feedback_to_trace(iteration_dir, feedback_map)
    if synced:
        print(f"已同步 {synced} 条人工反馈到 trace.jsonl（feedback 事件）")

    cards = collect_eval_cards(iteration_dir)
    output = Path(args.output) if args.output else iteration_dir / "review.html"
    skill_review = read_json(iteration_dir / "skill_review.json") or None
    output.write_text(render(cards, benchmark, feedback_map, skill_review), encoding="utf-8")
    print(f"已生成: {output}")
    print("浏览器打开后逐用例审查；填写反馈后点“导出反馈”得到 feedback.json。")


if __name__ == "__main__":
    main()
