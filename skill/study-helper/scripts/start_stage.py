#!/usr/bin/env python3
"""新建阶段或按明确指示切换焦点；保留其他阶段的状态和记录。纯标准库。

用法：
    python scripts/start_stage.py <root> --id 02 --title "注意力机制与矩阵乘法" [--switch]
    python scripts/start_stage.py <root> --id 01 --switch
"""

import argparse
from pathlib import Path

import _common


def main() -> None:
    parser = argparse.ArgumentParser(description="开始 study-helper 新阶段")
    parser.add_argument("root", help="学习项目目录")
    parser.add_argument("--id", required=True, help="两位数字阶段号，如 01")
    parser.add_argument("--title", help="新阶段标题；切换已有阶段时省略")
    parser.add_argument("--switch", "--force", dest="switch", action="store_true", help="按用户明确指示切换，保留未完成状态和已有记录；--force 为兼容别名")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    data = _common.load_manifest(root)
    if not _common.STAGE_RE.match(args.id):
        _common.fail(f"阶段号必须是两位数字（如 01），收到 {args.id!r}")

    for stage in data.get("stages", []):
        if stage["id"] == args.id:
            if not args.switch:
                _common.fail(f"阶段 {args.id} 已存在（{stage['title']}）；明确返回时使用 --switch")
            if stage["status"] == "completed":
                _common.fail(f"阶段 {args.id} 已完成；复习时读取原记录并用 log_session.py --stage 追加，不重开阶段")
            if args.title is not None and args.title != stage["title"]:
                _common.fail("切换不修改已有阶段标题；请省略 --title 或使用原标题")
            data["current_stage"] = args.id
            _common.save_manifest(root, data)
            print(f"已切换到阶段 {args.id}（{stage['title']}）；原有状态与记录保留")
            return

    if not args.title or not args.title.strip():
        _common.fail("新阶段必须提供非空 --title")

    if not args.switch and data.get("current_stage"):
        current = next((s for s in data["stages"] if s["id"] == data["current_stage"]), None)
        if current and current["status"] != "completed":
            _common.fail(
                f"阶段 {current['id']}（{current['title']}）尚未完成。"
                "用户确认学完才标记完成；若已明确改道，使用 --switch 保留原阶段未完成状态。"
            )

    stage_file = _common.write_template(
        root / "stages" / f"{args.id}-{_common.slugify(args.title, 'stage')}.md",
        "stage_template.md",
        {"stage_id": args.id, "title": args.title, "date": _common.today()},
    )
    data.setdefault("stages", []).append(
        {
            "id": args.id,
            "title": args.title,
            "status": "in_progress",
            "started_at": _common.now_iso(),
            "completed_at": None,
        }
    )
    data["current_stage"] = args.id
    _common.save_manifest(root, data)
    print(f"已开始阶段 {args.id}：{args.title}")
    print(f"  {stage_file}")

    # 预生成该阶段的会话记录（sessions/ 一份/阶段），供 log_session.py 追加
    session_record = root / "sessions" / f"{args.id}-{_common.slugify(args.title, 'session')}.md"
    if not session_record.exists():
        session_record.parent.mkdir(parents=True, exist_ok=True)
        session_record.write_text(
            f"# 阶段 {args.id} 会话记录\n\n"
            "> 本文件 = 本阶段**一份**会话记录：各次对话核心要点累积于此；阶段结束另出总结（`summaries/`）。\n\n",
            encoding="utf-8",
        )
        print(f"  会话记录占位: {session_record}")

    print("教学结构见 references/stage_guide.md。")


if __name__ == "__main__":
    main()
