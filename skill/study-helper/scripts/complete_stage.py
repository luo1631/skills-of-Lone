#!/usr/bin/env python3
"""完成阶段（生成阶段总结）或完成整个项目（生成最终回顾）。纯标准库。

用法：
    python scripts/complete_stage.py <root> --stage 01
    python scripts/complete_stage.py <root> --final
"""

import argparse
from pathlib import Path

import _common


def complete_stage(root: Path, data: dict, stage_id: str) -> None:
    stage = next((s for s in data.get("stages", []) if s["id"] == stage_id), None)
    if stage is None:
        ids = [s["id"] for s in data.get("stages", [])]
        _common.fail(f"阶段 {stage_id} 不存在（当前阶段: {ids or '无'}）")
    if stage["status"] == "completed":
        _common.fail(f"阶段 {stage_id} 已完成，无需重复总结")

    stage["status"] = "completed"
    stage["completed_at"] = _common.now_iso()
    if data.get("current_stage") == stage_id:
        data["current_stage"] = None
    _common.save_manifest(root, data)

    summary_file = root / "summaries" / f"stage-{stage_id}-summary.md"
    if not summary_file.exists():
        _common.write_template(summary_file, "summary_template.md",
                               {"stage_id": stage_id, "date": _common.today()})
    print(f"阶段 {stage_id}（{stage['title']}）已标记完成")
    print(f"  总结模板: {summary_file}")
    print("已有总结保留，增量归纳并链接会话证据；检查画像是否需更新，已获下一阶段授权时继续。")


def complete_project(root: Path, data: dict) -> None:
    unfinished = [s for s in data.get("stages", []) if s["status"] != "completed"]
    if unfinished:
        ids = "、".join(s["id"] for s in unfinished)
        _common.fail(f"还有阶段未完成（{ids}），先逐个 complete_stage 再 --final")

    data["status"] = "completed"
    data["current_stage"] = None
    _common.save_manifest(root, data)
    final_file = root / "summaries" / "final-review.md"
    if not final_file.exists():
        _common.write_template(final_file, "final_template.md",
                               {"target": data.get("target") or data.get("name") or "学习项目", "date": _common.today()})
    print(f"项目已闭环: {root}")
    print(f"  最终回顾: {final_file}")


def main() -> None:
    parser = argparse.ArgumentParser(description="完成 study-helper 阶段/项目")
    parser.add_argument("root", help="学习项目目录")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--stage", help="完成的阶段号，如 01")
    group.add_argument("--final", action="store_true", help="全部阶段完成后生成最终回顾")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    data = _common.load_manifest(root)
    if args.final:
        complete_project(root, data)
    else:
        complete_stage(root, data, args.stage)


if __name__ == "__main__":
    main()
