#!/usr/bin/env python3
"""断言结果诊断：从 grade 事件识别中性观察 / 全失败断言。

- 双方都通过：中性观察，不作为问题或改进依据
- 全失败：待归因，不能直接判定为 grader_artifact 或技能失败
- 有区分度：只在一种配置通过 → 技能增量的来源，是有效断言

用法：
    python scripts/check_assertions.py <iteration-dir>           # 报告
    python scripts/check_assertions.py <iteration-dir> --strict  # 有问题则退出码 1（CI 门禁）
    python scripts/check_assertions.py <iteration-dir> --json
"""

import argparse
import json
import sys
from pathlib import Path

from trace import grade_index, load_events


def collect_assertion_stats(iteration_dir: Path) -> dict:
    """按断言文本聚合通过情况，返回 {text: stats}。"""
    trace_path = iteration_dir / "trace.jsonl"
    events = load_events(trace_path) if trace_path.exists() else []
    grades = grade_index(events)
    stats: dict[str, dict] = {}
    for (rid, cfg), event in grades.items():
        for exp in event.get("expectations", []):
            if not isinstance(exp, dict):
                continue
            text = str(exp.get("text", "")).strip()
            if not text:
                continue
            entry = stats.setdefault(
                text, {"passed": 0, "failed": 0, "configs_passed": set(), "configs": set()}
            )
            entry["configs"].add(str(cfg))
            if exp.get("passed"):
                entry["passed"] += 1
                entry["configs_passed"].add(str(cfg))
            else:
                entry["failed"] += 1
    return stats


def classify(stats: dict) -> list[dict]:
    findings: list[dict] = []
    for text, entry in stats.items():
        total = entry["passed"] + entry["failed"]
        if total < 2:
            continue
        if entry["passed"] == total:
            findings.append(
                {
                    "text": text,
                    "category": "neutral_observation",
                    "actionable": False,
                    "passed": entry["passed"],
                    "failed": entry["failed"],
                    "configs_passed": sorted(entry["configs_passed"]),
                    "note": "所有运行均通过（含基线），仅作中性观察，不作为问题或改进依据",
                }
            )
        elif entry["failed"] == total:
            findings.append(
                {
                    "text": text,
                    "category": "always_fail",
                    # Keep the gate active until a human/LLM attributes the
                    # failure; attribution must happen before a rerun or fix.
                    "actionable": True,
                    "passed": entry["passed"],
                    "failed": entry["failed"],
                    "configs_passed": [],
                    "note": "所有运行均失败，待结合任务难度、输入边界、输出证据和评分过程归因",
                }
            )
    return findings


def main() -> None:
    parser = argparse.ArgumentParser(description="断言区分度检查")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--strict", action="store_true", help="发现问题时退出码 1")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    iteration_dir = Path(args.iteration_dir)
    stats = collect_assertion_stats(iteration_dir)
    findings = classify(stats)
    result = {"checked": len(stats), "findings": findings}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"共检查 {len(stats)} 条断言")
        if not findings:
            print("未发现中性观察/全失败断言")
        for f in findings:
            mark = "中性观察" if f["category"] == "neutral_observation" else "待归因"
            print(f"- [{mark}] {f['text']}")
            print(f"    {f['note']}（通过 {f['passed']}/{f['passed'] + f['failed']}，"
                  f"通过配置: {', '.join(f['configs_passed']) or '无'}）")
    if args.strict and any(f.get("actionable", True) for f in findings):
        sys.exit(1)


if __name__ == "__main__":
    main()
