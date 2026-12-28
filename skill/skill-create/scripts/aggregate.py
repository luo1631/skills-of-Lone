#!/usr/bin/env python3
"""聚合一次迭代的评分结果，生成 benchmark.json 与 benchmark.md。

字段名对齐官方 schemas.md（with_skill/without_skill、run_summary、delta）。

用法：
    python scripts/aggregate.py <skill>-workspace/iteration-1 --skill-name template
"""

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

from eval_runner import eval_dir_name
from grade import COMMON_DIMENSIONS, validate_discovery_evidence, validate_rubric
from trace import grade_attempt_keys, grade_index, load_events, run_index, score_index

CONFIGS = ("with_skill", "without_skill")
COMMON_DIMS = COMMON_DIMENSIONS
SPECIFIC_DIMS = ("技能规范符合度", "使命契合")
ABSOLUTE_RUBRIC_VERSION = "absolute_quality_v2"
COMPARISON_BASIS = {
    "version": "common_dimensions_v1",
    "dimensions": list(COMMON_DIMS),
    "weights": {dimension: 0.25 for dimension in COMMON_DIMS},
    "aggregation": {
        "within_case": "equal_mean",
        "across_cases": "equal_mean",
    },
    "precision": {
        "common_mean_storage": "unrounded",
        "display": "round3",
        "delta": "round3",
    },
    "delta": "with_skill.common_overall.mean - without_skill.common_overall.mean",
}
LEGACY_DIM_MAP = {
    "产物完整性": "任务完成度",
    "规范性": "技能规范符合度",
    "可维护性": "可用性与可维护性",
    "测试与证据": "证据可验证性",
}


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _find_grading_json(iteration_dir: Path, rid, cfg: str) -> dict:
    """回退：旧迭代没有 grade 事件时，扫描 grading.json。"""
    for eval_dir in sorted(iteration_dir.glob(f"eval-{rid}*")):
        if eval_dir.is_dir():
            grading = read_json(eval_dir / cfg / "grading.json")
            if grading:
                return grading
    return {}


def grade_index_by(events: list[dict], graded_by: str) -> dict:
    """按评分方式索引最后一次 grade 事件。"""
    index: dict = {}
    for event in events:
        if event.get("event") != "grade" or event.get("graded_by") != graded_by:
            continue
        rid = event.get("eval_id") if event.get("eval_id") is not None else event.get("query_id")
        cfg = event.get("config") if event.get("config") is not None else event.get("run")
        index[(rid, cfg)] = event
    return index


def collect_runs(
    iteration_dir: Path,
) -> tuple[list[dict], dict, list[dict], dict]:
    """聚合运行与评分，返回 (最终 runs, 最终 per_config, 初步 runs, 初步 per_config)。"""
    trace_path = iteration_dir / "trace.jsonl"
    events = load_events(trace_path) if trace_path.exists() else []
    run_ends = run_index(events)
    final_grades = grade_index(events)
    prelim_grades = grade_index_by(events, "keyword")
    rubric_scores = score_index(events)
    grade_attempts = grade_attempt_keys(events)

    runs: list[dict] = []
    per_config: dict[str, list[dict]] = {}
    prelim_runs: list[dict] = []
    prelim_per_config: dict[str, list[dict]] = {}
    for (rid, cfg), run_event in run_ends.items():
        key = (rid, cfg)
        eval_name = run_event.get("eval_name")
        evidence, issue = None, None
        if cfg in CONFIGS:
            eval_directory = eval_dir_name({"id": rid, "name": eval_name})
            evidence, issue = validate_discovery_evidence(iteration_dir / eval_directory / cfg, run_event)

        grade_event = final_grades.get(key)
        if grade_event is None and key not in grade_attempts and evidence is None and issue is None:
            grade_event = _find_grading_json(iteration_dir, rid, cfg)
        score_event = rubric_scores.get(key)
        prelim_event = prelim_grades.get(key)
        stale_score = any(
            event and event.get("discovery_evidence_digest") != evidence
            for event in (grade_event, score_event, prelim_event)
        )
        if issue or grade_event and (
            "summary" not in grade_event or grade_event.get("discovery_evidence_digest") != evidence
        ):
            grade_event = None
        if issue or score_event and score_event.get("discovery_evidence_digest") != evidence:
            score_event = None
        summary = grade_event["summary"] if grade_event else None
        duration_ms = run_event.get("duration_ms")
        run = {
            "eval_id": rid,
            "eval_name": f"eval-{rid}_{eval_name}" if eval_name else f"eval-{rid}",
            "configuration": cfg,
            "run_number": 1,
            "graded_by": (
                grade_event.get("graded_by", "unknown") if grade_event else "rubric_only"
            ),
            "result": {
                "pass_rate": summary.get("pass_rate", 0.0) if summary else None,
                "passed": summary.get("passed", 0) if summary else 0,
                "failed": summary.get("failed", 0) if summary else 0,
                "total": summary.get("total", 0) if summary else 0,
                "time_seconds": round(duration_ms / 1000, 1) if duration_ms is not None else None,
                "tokens": run_event.get("tokens"),
                "tool_calls": run_event.get("total_tool_calls", 0),
                "errors": run_event.get("errors", 0),
            },
            "expectations": grade_event.get("expectations", []) if grade_event else [],
            "notes": [],
        }
        if issue:
            run["notes"].append(issue)
        elif stale_score:
            run["notes"].append("评分对应其他次运行或缺少本次材料身份，需要重新评分")
        if run["result"]["errors"]:
            run["notes"].append(f"运行出错（errors={run['result']['errors']}）")
        if score_event:
            parsed = validate_rubric(score_event, cfg)
            if parsed is None:
                run["notes"].append("rubric 格式、维度或证据不合法，本条分数不参与汇总；需重新评分")
            else:
                dims, overall = parsed
                run["score"] = {
                    "overall": overall,
                    "dimensions": dims,
                    "rubric_version": score_event.get("rubric_version", "legacy"),
                }
        else:
            run["notes"].append("缺少当前有效的 rubric 评分")
        if not grade_event and not run.get("score"):
            run["graded_by"] = "ungraded"
        runs.append(run)
        per_config.setdefault(cfg, []).append(run)

        if (
            issue is None
            and prelim_event
            and "summary" in prelim_event
            and prelim_event.get("discovery_evidence_digest") == evidence
        ):
            prelim_run = dict(run)
            prelim_run["graded_by"] = "keyword"
            prelim_run["result"] = dict(run["result"])
            prelim_run["result"]["pass_rate"] = prelim_event["summary"].get("pass_rate", 0.0)
            prelim_run["result"]["passed"] = prelim_event["summary"].get("passed", 0)
            prelim_run["result"]["failed"] = prelim_event["summary"].get("failed", 0)
            prelim_run["result"]["total"] = prelim_event["summary"].get("total", 0)
            prelim_runs.append(prelim_run)
            prelim_per_config.setdefault(cfg, []).append(prelim_run)
    return runs, per_config, prelim_runs, prelim_per_config


def score_summary_for(runs: list[dict]) -> dict:
    """按配置聚合 rubric 质量分。"""
    scored = []
    for run in runs:
        parsed = validate_rubric(run.get("score"), run.get("configuration"))
        if parsed is not None:
            dims, overall = parsed
            scored.append(dict(run, score={
                "dimensions": dims,
                "overall": overall,
                "rubric_version": run.get("score", {}).get("rubric_version", "legacy"),
            }))
    if not scored:
        return {"count": 0}
    overall = [r["score"]["overall"]["score"] for r in scored]
    # Keep each case mean unrounded until stat_summary computes the final
    # aggregate, so every valid case contributes equally.
    common_overall = [
        statistics.mean(
            next(dim["score"] for dim in run["score"]["dimensions"] if dim["name"] == name)
            for name in COMMON_DIMS
        )
        for run in scored
    ]
    dims: dict[str, list] = {}
    for r in scored:
        for dim in r["score"].get("dimensions", []):
            name = LEGACY_DIM_MAP.get(dim.get("name", ""), dim.get("name", ""))
            value = dim.get("score")
            if name and isinstance(value, (int, float)):
                dims.setdefault(name, []).append(value)
    common_summary = stat_summary(common_overall)
    if common_summary:
        # Keep the unrounded mean for the comparison and threshold decision.
        # Renderers round it for display, while JSON preserves the calculation
        # input needed around the 0.2 decision boundary.
        common_summary["mean"] = statistics.mean(common_overall)
    severe_names = {"任务完成度", "正确性"}
    case_quality = []
    severe_failures = []
    for run in scored:
        dimensions = {
            dim["name"]: dim["score"] for dim in run["score"]["dimensions"]
        }
        failures = [
            name for name in severe_names
            if dimensions.get(name) is not None and dimensions[name] <= 2
        ]
        case = {
            "eval_id": run["eval_id"],
            "eval_name": run["eval_name"],
            "common_mean": statistics.mean(
                dimensions[name] for name in COMMON_DIMS if name in dimensions
            ),
            "passed": not failures and statistics.mean(
                dimensions[name] for name in COMMON_DIMS if name in dimensions
            ) >= 4,
            "severe_failures": failures,
        }
        case_quality.append(case)
        if failures:
            severe_failures.append({"eval_id": run["eval_id"], "dimensions": failures})
    versions = {run["score"].get("rubric_version", "legacy") for run in scored}
    absolute_quality = None
    if versions == {ABSOLUTE_RUBRIC_VERSION}:
        absolute_quality = {
            "status": "quality_met" if common_summary and common_summary["mean"] >= 4 and not severe_failures else "needs_improvement",
            "common_mean": common_summary["mean"] if common_summary else None,
            "cases": case_quality,
            "passed_cases": sum(1 for case in case_quality if case["passed"]),
            "total_cases": len(case_quality),
            "severe_failures": severe_failures,
        }
    return {
        "count": len(scored),
        "eval_ids": sorted({run["eval_id"] for run in scored}),
        "overall": stat_summary(overall),
        "common_overall": common_summary,
        "dimensions": {name: stat_summary(values) for name, values in dims.items()},
        "rubric_versions": sorted({run["score"].get("rubric_version", "legacy") for run in scored}),
        "absolute_quality": absolute_quality,
    }


def build_quality_delta(score_summary: dict) -> dict | None:
    """拉出 with_skill 与 without_skill 的质量增量（共同维度 Δ + 特有维度得分）。"""
    ws = score_summary.get("with_skill")
    bs = score_summary.get("without_skill")
    if not ws or not bs or not ws.get("count") or not bs.get("count"):
        return None
    if ws.get("eval_ids") != bs.get("eval_ids"):
        return None
    ws_common = ws.get("common_overall")
    bs_common = bs.get("common_overall")
    if not ws_common or not bs_common:
        return None
    overall_delta = round(ws_common["mean"] - bs_common["mean"], 3)
    dim_deltas: dict[str, float] = {}
    for dim in COMMON_DIMS:
        w = ws.get("dimensions", {}).get(dim)
        b = bs.get("dimensions", {}).get(dim)
        if w and b:
            dim_deltas[dim] = round(w["mean"] - b["mean"], 3)
    specific: dict[str, float] = {}
    for dim in SPECIFIC_DIMS:
        w = ws.get("dimensions", {}).get(dim)
        if w:
            specific[dim] = w["mean"]
    specific_mean = round(statistics.mean(specific.values()), 3) if specific else None
    return {
        "overall_delta": overall_delta,
        "dimension_deltas": dim_deltas,
        "with_skill_specific": specific,
        "with_skill_specific_mean": specific_mean,
    }


def build_legacy_quality_delta(score_summary: dict) -> dict | None:
    """计算 legacy 共同四维 Δ，并由 legacy verdict 保留旧阈值规则。

    历史版本的判定阈值可以继续沿用，但 Δ 的算术口径必须保持共同四维，
    否则 with_skill 的两个专属维度会改变跨配置比较结果。
    """
    return build_quality_delta(score_summary)


def build_verdict(score_summary: dict, quality_delta: dict | None) -> dict:
    """给 v2 绝对质量结论；Δ 只作为事后诊断。"""
    ws = score_summary.get("with_skill") if score_summary else None
    bs = score_summary.get("without_skill") if score_summary else None
    absolute = ws.get("absolute_quality") if ws else None
    if not quality_delta or not absolute or not bs or not bs.get("absolute_quality"):
        return {
            "status": "not_assessed",
            "reason": "absolute_quality_v2 评分无效、不完整或两边用例未对齐",
        }
    status = absolute["status"]
    reasons = [
        f"with_skill 共同四维均分 = {absolute['common_mean']:.3f}（门槛 ≥ 4.0）",
        f"with_skill 逐例达标 {absolute['passed_cases']}/{absolute['total_cases']}",
    ]
    if absolute["severe_failures"]:
        reasons.append(f"存在核心严重失败: {absolute['severe_failures']}")
    else:
        reasons.append("没有任务完成度/正确性 ≤ 2 的核心严重失败")
    reasons.append(f"Δ = {quality_delta['overall_delta']:+.3f}（仅作事后诊断）")
    return {"status": status, "reasons": reasons}


def build_legacy_verdict(score_summary: dict, quality_delta: dict | None) -> dict:
    """未声明版本的历史评分沿用旧 Δ 诊断口径，并显式标记 legacy。"""
    if not quality_delta:
        return {
            "status": "not_assessed",
            "reason": "legacy rubric 评分无效、不完整或两边用例未对齐",
        }
    reasons: list[str] = []
    overall_delta = quality_delta["overall_delta"]
    specific_mean = quality_delta["with_skill_specific_mean"]
    if overall_delta >= 0.2:
        reasons.append(f"legacy 共同四维 Δ = {overall_delta:+.2f}（旧阈值，≥ +0.2）")
    else:
        reasons.append(
            f"legacy 共同四维 Δ = {overall_delta:+.2f}（旧阈值，未达 +0.2）"
        )
    if specific_mean is None:
        status = "needs_improvement"
        reasons.append("with_skill 缺少技能规范符合度/使命契合维度得分")
    elif specific_mean >= 3.5:
        reasons.append(
            f"with_skill 特有维度均分 {specific_mean}（≥ 3.5，技能规范被产物落实）"
        )
        status = "effective" if overall_delta >= 0.2 else "needs_improvement"
    else:
        reasons.append(
            f"with_skill 特有维度均分 {specific_mean}（< 3.5，产物未落实技能规范/使命）"
        )
        status = "needs_improvement"
    return {"status": status, "reasons": reasons, "rubric_version": "legacy"}


def backend_meta(events: list[dict]) -> tuple[dict | None, str | None]:
    """从 trace 事件中提取执行器/模型元数据，返回 (原始 dict, 人读标签)。"""
    for event in events:
        meta = event.get("backend_meta")
        if not isinstance(meta, dict):
            continue
        if meta.get("kind") == "api":
            label = f"{meta.get('provider')}/{meta.get('model')}"
        elif meta.get("kind") == "cli":
            command = " ".join(meta.get("command", []))
            label = f"cli: {command} (task_via={meta.get('task_via', '?')})"
        else:
            label = str(meta.get("kind"))
        return meta, label
    return None, None


def stat_summary(values: list) -> dict | None:
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {
        "mean": round(statistics.mean(values), 3),
        "stddev": round(statistics.pstdev(values), 3) if len(values) > 1 else 0.0,
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


def build_summary(per_config: dict) -> tuple[dict, dict]:
    summary = {}
    for config in CONFIGS:
        runs = per_config.get(config, [])
        if not runs:
            continue
        summary[config] = {
            "pass_rate": stat_summary([r["result"]["pass_rate"] for r in runs]),
            "time_seconds": stat_summary([r["result"]["time_seconds"] for r in runs]),
            "tokens": stat_summary([r["result"]["tokens"] for r in runs]),
        }

    delta = {}
    if "with_skill" in summary and "without_skill" in summary:
        ws, bs = summary["with_skill"], summary["without_skill"]
        delta = {
            "pass_rate": _diff(ws["pass_rate"], bs["pass_rate"]),
            "time_seconds": _diff(ws["time_seconds"], bs["time_seconds"]),
            "tokens": _diff(ws["tokens"], bs["tokens"]),
        }
    return summary, delta


def _diff(a: dict | None, b: dict | None) -> str | None:
    if a and b:
        return f"{a['mean'] - b['mean']:+.3f}"
    return None


def build_notes(runs: list[dict], per_config: dict) -> list[str]:
    notes: list[str] = []
    for run in runs:
        notes.extend(f"{run['eval_name']}/{run['configuration']}: {note}" for note in run.get("notes", []))
    for config in CONFIGS:
        if config not in per_config:
            notes.append(f"缺少 {config} 配置的运行结果，基准对比不完整")
    return notes


def render_markdown(benchmark: dict) -> str:
    meta = benchmark["metadata"]
    summary = benchmark["run_summary"]
    lines = [f"# Benchmark: {meta['skill_name']}", ""]
    lines.append(f"- 时间: {meta['timestamp']}")
    if meta.get("model"):
        lines.append(f"- 模型/执行器: {meta['model']}")
    if meta.get("scoring"):
        lines.append("- 主评分: LLM 质量分（rubric）；断言 pass_rate 仅作结构参考")
    if meta.get("graded_by"):
        modes = {
            "llm": "llm（正式，逐条证据）",
            "keyword": "keyword（冒烟，仅开发期）",
            "rubric": "rubric（主评分，产物质量）",
            "rubric_only": "rubric（主评分，产物质量）",
        }
        labels = list(dict.fromkeys(modes.get(m, m) for m in sorted(meta["graded_by"])))
        lines.append(
            "- 评分方式: " + ", ".join(labels)
        )
    grading = meta.get("grading", {})
    if grading.get("preliminary") and grading.get("final"):
        lines.append(
            f"- 分级: 初步={grading['preliminary']} → 最终={grading['final']}（以最终为准）"
        )
    lines.append(f"- 测试用例: {', '.join(meta['evals_run']) or '无'}")
    decision_version = (meta.get("decision_basis") or {}).get("version")
    basis = meta.get("comparison_basis")
    if basis and decision_version == ABSOLUTE_RUBRIC_VERSION:
        lines.append(
            "- 质量比较口径: common_dimensions_v1（共同四维等权；先按用例内均值，再按用例等权；"
            "Δ = with_skill 共同四维均分 − without_skill 共同四维均分）"
        )
    elif decision_version == "legacy":
        lines.append("- 质量比较口径: legacy（未声明版本，沿用历史共同四维 Δ 阈值规则）")
    elif decision_version == "mixed":
        lines.append("- 质量比较口径: mixed（rubric 版本混合，未形成总体质量结论）")
    lines.append("")
    score_summary = benchmark.get("score_summary") or {}

    def fmt_score(value):
        return "—" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    if benchmark.get("verdict", {}).get("status") == "not_assessed":
        lines.append("> **未评估**：" + benchmark["verdict"].get("reason", "评分不完整"))
        lines.append("")
    if not any(score_summary.get(c, {}).get("count") for c in CONFIGS):
        lines.append("> ⚠ 本次基准没有 rubric 质量分，**不构成质量结论（未评估）**；pass_rate 仅供参考。")
        lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 指标 | with_skill | without_skill | delta |")
    lines.append("|---|---|---|---|")

    def cell(key):
        def fmt(stat):
            if stat is None:
                return "—"
            return f"{stat['mean']} ± {stat['stddev']}"

        ws = summary.get("with_skill", {}).get(key) if summary.get("with_skill") else None
        bs = summary.get("without_skill", {}).get(key) if summary.get("without_skill") else None
        delta = summary.get("delta", {}).get(key) if summary.get("delta") else None
        return f"{fmt(ws)} | {fmt(bs)} | {delta or '—'}"

    labels = {"pass_rate": "pass_rate", "time_seconds": "time_seconds", "tokens": "tokens"}
    for key, label in labels.items():
        lines.append(f"| {label} | {cell(key)} |")

    quality_delta = benchmark.get("quality_delta")
    verdict = benchmark.get("verdict") or {}
    if quality_delta and decision_version == ABSOLUTE_RUBRIC_VERSION:
        lines.append("## 质量对比（共同四维均分，可比较；Δ 仅作诊断）")
        lines.append("")
        lines.append("| 维度 | with_skill | without_skill | Δ |")
        lines.append("|---|---|---|---|")
        for dim in COMMON_DIMS:
            w_stat = (
                score_summary.get("with_skill", {}).get("dimensions", {}).get(dim)
            )
            b_stat = (
                score_summary.get("without_skill", {}).get("dimensions", {}).get(dim)
            )
            wv = fmt_score(w_stat["mean"] if w_stat else None)
            bv = fmt_score(b_stat["mean"] if b_stat else None)
            dv = quality_delta["dimension_deltas"].get(dim)
            lines.append(
                f"| {dim} | {wv} | {bv} | {f'{dv:+.3f}' if dv is not None else '—'} |"
            )
        ws_total = score_summary.get("with_skill", {}).get("common_overall", {}).get("mean")
        bs_total = score_summary.get("without_skill", {}).get("common_overall", {}).get("mean")
        lines.append(
            f"| 共同四维均分（可比较） | {fmt_score(ws_total)} | {fmt_score(bs_total)} | "
            f"{quality_delta['overall_delta']:+.3f} |"
        )
        lines.append("")
        lines.append("with_skill 特有维度（技能规范符合度 / 使命契合，基线不评）：")
        for dim, mean in quality_delta["with_skill_specific"].items():
            lines.append(f"- {dim}: {mean}")
        lines.append("")
        if verdict.get("status"):
            status_text = {
                "effective": "有效",
                "quality_met": "质量达标",
                "needs_improvement": "需改进",
                "not_assessed": "未评估",
            }
            lines.append(
                f"结论：**{status_text.get(verdict['status'], verdict['status'])}**"
            )
            for reason in verdict.get("reasons", []):
                lines.append(f"- {reason}")
        lines.append("")
        absolute = score_summary.get("with_skill", {}).get("absolute_quality") or {}
        lines.append("## 绝对质量主结论")
        lines.append("")
        lines.append(
            f"结论：**{status_text.get(verdict.get('status'), verdict.get('status', '未评估'))}**；"
            f"with_skill 共同四维均分 {fmt_score(absolute.get('common_mean'))}，"
            f"逐例达标 {absolute.get('passed_cases', 0)}/{absolute.get('total_cases', 0)}。"
        )
        if absolute.get("severe_failures"):
            lines.append(f"- 核心严重失败: {absolute['severe_failures']}")
        lines.append("")
        lines.append("### 双方绝对质量逐例明细")
        lines.append("")
        lines.append("| 配置 | eval | 共同四维均分 | 逐例达标 | 核心严重失败 |")
        lines.append("|---|---|---:|---|---|")
        for config in CONFIGS:
            absolute_entry = score_summary.get(config, {}).get("absolute_quality") or {}
            for case in absolute_entry.get("cases", []):
                lines.append(
                    f"| {config} | {case['eval_name']} | {case['common_mean']:.3f} | "
                    f"{'是' if case['passed'] else '否'} | {case['severe_failures'] or '无'} |"
                )
        lines.append("")
    elif quality_delta and decision_version == "legacy":
        lines.append("## 历史质量对比（legacy，仅供参考）")
        lines.append("")
        lines.append(
            f"legacy 共同四维 Δ = {quality_delta['overall_delta']:+.2f}；"
            "未按 absolute_quality_v2 规则形成当前质量结论。"
        )
        lines.append("")
    elif decision_version == "mixed":
        lines.append("> **未评估**：rubric 版本混合，未形成总体质量结论。")
        lines.append("")
    if any(score_summary.get(c, {}).get("count") for c in CONFIGS):
        lines.append("## LLM 质量评分（配置内诊断，1–5 分）")
        lines.append("")
        dim_names = sorted(
            {
                name
                for cfg in CONFIGS
                for name in score_summary.get(cfg, {}).get("dimensions", {})
            }
        )
        common_label = "共同四维均分（可比较）" if decision_version == ABSOLUTE_RUBRIC_VERSION else "共同四维均分（未标记）"
        lines.append("| 配置 | 配置内总分（with=六维 / without=四维） | " + common_label + " | " + " | ".join(dim_names) + " |")
        lines.append("|" + "---|" * (len(dim_names) + 3))
        for config in CONFIGS:
            entry = score_summary.get(config)
            if not entry or not entry.get("count"):
                continue
            total = fmt_score(entry["overall"]["mean"] if entry.get("overall") else None)
            common_total = fmt_score(entry["common_overall"]["mean"] if entry.get("common_overall") else None)
            cells = []
            for name in dim_names:
                stat = entry["dimensions"].get(name)
                cells.append(str(stat["mean"]) if stat else "—")
            lines.append(f"| {config} | {total} | {common_total} | " + " | ".join(cells) + " |")
        lines.append("")
        lines.append("> 配置内总分仅用于各配置内部诊断；绝对质量主结论依据 v2 的 with_skill 共同四维与严重失败；Δ 仅作事后诊断；断言 pass_rate（下方）仅作结构参考。" if decision_version == ABSOLUTE_RUBRIC_VERSION else "> 历史评分仅按 legacy 口径展示；请勿将未标记版本的共同维度均值解释为当前绝对质量结论。")
        lines.append("")
    prelim = summary.get("preliminary")
    if prelim and (prelim.get("with_skill") or prelim.get("without_skill")):
        lines.append("## 评分对照（keyword 初步 vs LLM 最终）")
        lines.append("")
        lines.append("| 配置 | keyword 初步 pass_rate | LLM 最终 pass_rate |")
        lines.append("|---|---|---|")
        for config in ("with_skill", "without_skill"):
            p = prelim.get(config)
            f = summary.get(config)
            pv = "—" if not p or not p.get("pass_rate") else f"{p['pass_rate']['mean']}"
            fv = "—" if not f or not f.get("pass_rate") else f"{f['pass_rate']['mean']}"
            lines.append(f"| {config} | {pv} | {fv} |")
        lines.append("")
        if any(score_summary.get(c, {}).get("count") for c in CONFIGS):
            lines.append("> pass_rate 只是结构参考；质量结论见「质量对比」")
        else:
            lines.append("> 无 rubric 质量分，本表不构成质量结论。")
        lines.append("")
    lines.append("## 逐用例")
    lines.append("")
    lines.append("| eval | 配置 | 配置内总分 | pass_rate | time(s) | tokens | 增量(pass_rate, with−without) |")
    lines.append("|---|---|---|---|---|---|---|")
    rates: dict[str, dict] = {}
    for run in benchmark["runs"]:
        rates.setdefault(run["eval_name"], {})[run["configuration"]] = run["result"]["pass_rate"]
    for run in benchmark["runs"]:
        delta = ""
        if run["configuration"] == "with_skill":
            entry = rates.get(run["eval_name"], {})
            ws = entry.get("with_skill")
            bs = entry.get("without_skill")
            if ws is not None and bs is not None:
                delta = f"{ws - bs:+.2f}"
        result = run["result"]
        score = run.get("score", {}).get("overall", {}).get("score")
        pass_rate = (
            result["pass_rate"] if result["pass_rate"] is not None else "—"
        )
        lines.append(
            f"| {run['eval_name']} | {run['configuration']} | {score or '—'} | {pass_rate} "
            f"| {result['time_seconds'] or '—'} | {result['tokens'] or '—'} | {delta or '—'} |"
        )
    lines.append("")
    lines.append("## 分析笔记")
    lines.append("")
    for note in benchmark["notes"]:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="聚合一次迭代的评分结果")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--skill-name", required=True, help="技能名称")
    parser.add_argument("--skill-path", help="技能目录路径（写入 metadata）")
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="评分无效或不完整时仅生成冒烟基准并正常退出（默认退出码 2）",
    )
    args = parser.parse_args()

    iteration_dir = Path(args.iteration_dir)
    if not iteration_dir.is_dir():
        print(f"错误: {iteration_dir} 不是目录")
        sys.exit(1)

    events = load_events(iteration_dir / "trace.jsonl") if (iteration_dir / "trace.jsonl").exists() else []
    runs, per_config, prelim_runs, prelim_per_config = collect_runs(iteration_dir)
    if not runs:
        if prelim_runs:
            runs, per_config = prelim_runs, prelim_per_config
            print("警告: 只有 keyword 冒烟评分，没有 rubric 质量分；下方基准不构成质量结论")
        else:
            print(f"错误: {iteration_dir} 下没有可聚合的评分结果（先运行 eval_runner + grade）")
            sys.exit(1)

    summary, delta = build_summary(per_config)
    prelim_summary, prelim_delta = build_summary(prelim_per_config)
    score_summary = {
        config: score_summary_for([r for r in runs if r["configuration"] == config])
        for config in CONFIGS
    }
    score_summary = {c: v for c, v in score_summary.items() if v.get("count")}
    rubric_versions = {
        version
        for entry in score_summary.values()
        for version in entry.get("rubric_versions", [])
    }
    if rubric_versions == {ABSOLUTE_RUBRIC_VERSION}:
        decision_version = ABSOLUTE_RUBRIC_VERSION
        quality_delta = build_quality_delta(score_summary)
        verdict = build_verdict(score_summary, quality_delta)
    elif rubric_versions == {"legacy"}:
        decision_version = "legacy"
        quality_delta = build_legacy_quality_delta(score_summary)
        verdict = build_legacy_verdict(score_summary, quality_delta)
    else:
        decision_version = "mixed" if rubric_versions else "none"
        quality_delta = None
        verdict = {
            "status": "not_assessed",
            "reason": "rubric 版本混合或缺少可比较的评分；请使用同一版本重新评分",
        }
    expected_ids = {run["eval_id"] for run in runs if run["configuration"] in CONFIGS}
    if any(set(score_summary.get(config, {}).get("eval_ids", [])) != expected_ids for config in CONFIGS):
        quality_delta = None
        verdict = {
            "status": "not_assessed",
            "reason": "rubric 评分无效、不完整或两边用例未对齐",
        }
    backend, model_label = backend_meta(events)
    final_graded_by = sorted({r.get("graded_by", "unknown") for r in runs})
    if score_summary and "rubric" not in final_graded_by:
        final_graded_by.append("rubric")
    grading_final = "rubric" if score_summary else (final_graded_by[-1] if final_graded_by else None)
    benchmark = {
        "metadata": {
            "skill_name": args.skill_name,
            "skill_path": str(Path(args.skill_path).resolve()) if args.skill_path else None,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "evals_run": sorted({r["eval_name"] for r in runs}),
            "runs_per_configuration": {c: len(per_config.get(c, [])) for c in CONFIGS},
            "graded_by": final_graded_by,
            "grading": {
                "preliminary": "keyword" if prelim_runs else None,
                "final": grading_final,
            },
            "scoring": "rubric" if score_summary else None,
            "comparison_basis": COMPARISON_BASIS if decision_version in (ABSOLUTE_RUBRIC_VERSION, "none") else None,
            "decision_basis": {
                "version": decision_version,
                "primary": "with_skill.absolute_quality" if decision_version == ABSOLUTE_RUBRIC_VERSION else "legacy_delta" if decision_version == "legacy" else "none",
            },
            "backend": backend,
            "model": model_label,
        },
        "runs": runs,
        "score_summary": score_summary or None,
        "quality_delta": quality_delta,
        "verdict": verdict,
        "run_summary": {
            "with_skill": summary.get("with_skill"),
            "without_skill": summary.get("without_skill"),
            "delta": delta,
            "preliminary": {
                "with_skill": prelim_summary.get("with_skill"),
                "without_skill": prelim_summary.get("without_skill"),
                "delta": prelim_delta,
            }
            if prelim_summary
            else None,
        },
        "notes": build_notes(runs, per_config),
    }

    (iteration_dir / "benchmark.json").write_text(
        json.dumps(benchmark, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (iteration_dir / "benchmark.md").write_text(
        render_markdown(benchmark), encoding="utf-8"
    )

    print(f"已生成: {iteration_dir / 'benchmark.json'}")
    print(f"已生成: {iteration_dir / 'benchmark.md'}")
    for config in CONFIGS:
        stat = summary.get(config)
        if stat and stat["pass_rate"]:
            time_stat = stat["time_seconds"]["mean"] if stat["time_seconds"] else "—"
            token_stat = stat["tokens"]["mean"] if stat["tokens"] else "—"
            print(
                f"{config}: pass_rate={stat['pass_rate']['mean']} "
                f"time={time_stat}s tokens={token_stat}"
            )
    if delta:
        print(f"delta: pass_rate={delta['pass_rate'] or '—'}")
    if quality_delta:
        ws_common = score_summary.get("with_skill", {}).get("common_overall", {}).get("mean")
        bs_common = score_summary.get("without_skill", {}).get("common_overall", {}).get("mean")
        ws_internal = score_summary.get("with_skill", {}).get("overall", {}).get("mean")
        bs_internal = score_summary.get("without_skill", {}).get("overall", {}).get("mean")
        print(
            f"共同四维均分: with_skill={ws_common:.3f} without_skill={bs_common:.3f}"
        )
        print(
            f"配置内总分（with=六维 / without=四维，仅诊断）: "
            f"with_skill={ws_internal:.3f} without_skill={bs_internal:.3f}"
        )
        print(
            f"质量Δ(共同四维均分): {quality_delta['overall_delta']:+.3f} | "
            f"结论: {verdict.get('status', '?')}"
        )
    elif score_summary:
        print("警告: rubric 评分无效、不完整或两边用例未对齐，无法计算质量 Δ，结论=未评估")
    else:
        print("警告: 本迭代没有 rubric 质量分；pass_rate 不构成质量结论")
    if verdict.get("status") == "not_assessed" and not args.allow_incomplete:
        print("提示: 补齐有效 rubric 评分；只查看未完成基准可加 --allow-incomplete")
        sys.exit(2)


if __name__ == "__main__":
    main()
