#!/usr/bin/env python3
"""查看学习项目进度与全部历史记录（供继续学习/引用）。纯标准库。

用法：
    python scripts/show_progress.py <root>
"""

import argparse
from pathlib import Path

import _common


def list_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.md")) if directory.is_dir() else []


def main() -> None:
    parser = argparse.ArgumentParser(description="查看 study-helper 项目进度")
    parser.add_argument("root", help="学习项目目录")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    data = _common.load_manifest(root)

    print(f"项目: {data.get('name')}")
    print(f"目标: {data.get('target')}")
    print(f"状态: {data.get('status')}（当前阶段: {data.get('current_stage') or '—'}）")
    if data.get("existing_assets"):
        print("已有资料:")
        for p in data["existing_assets"]:
            print(f"  - {p}")

    print("\n阶段:")
    for s in data.get("stages", []):
        mark = "✓" if s["status"] == "completed" else "→"
        print(f"  {mark} {s['id']} {s['title']} [{s['status']}]")

    print("\n会话记录（sessions/）:")
    for f in list_files(root / "sessions"):
        print(f"  {f.name}")
    print("阶段总结与回顾（summaries/）:")
    for f in list_files(root / "summaries"):
        print(f"  {f.name}")

    print("\n核心文件:")
    for name in ("framework.md", "learning_map.md"):
        p = root / name
        print(f"  {'✓' if p.exists() else '✗'} {p}")


if __name__ == "__main__":
    main()
