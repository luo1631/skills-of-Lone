#!/usr/bin/env python3
"""初始化学习项目：目录结构 + study.json + 框架/地图模板。纯标准库。

用法：
    python scripts/init_project.py <root> --name qwen3-math --target "Qwen3-0.6B 架构与配套数学" [--existing "路径1" --existing "路径2"] [--force]
"""

import argparse
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

import _common


DIRECTORIES = ("stages", "sessions", "summaries")
DOCUMENTS = {"framework.md": "framework_template.md", "learning_map.md": "map_template.md"}


def exists_as(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"路径被占用，预期为{'普通目录' if directory else '普通文件'}: {path}")
    return True


def publish_new(source: Path, destination: Path) -> None:
    """Publish a complete staged file and fail if the destination appeared meanwhile."""
    if os.name == "nt":
        source.rename(destination)  # Windows rename fails if the destination exists.
    else:
        destination.hardlink_to(source)


def initialize(root: Path, name: str, target: str, existing: list[str], *, force: bool) -> list[str]:
    manifest = root / _common.MANIFEST
    has_manifest = exists_as(manifest)
    if has_manifest and not force:
        raise ValueError(f"项目已存在: {root}（--force 会重建 {_common.MANIFEST}，重置阶段状态和项目元数据）")

    missing_docs = [doc for doc in DOCUMENTS if not exists_as(root / doc)]
    for directory in DIRECTORIES:
        exists_as(root / directory, directory=True)

    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".study-init-", dir=root) as scratch:
        staged = Path(scratch)
        for doc in missing_docs:
            _common.write_template(staged / doc, DOCUMENTS[doc], {"target": target})
        _common.save_manifest(staged, _common.new_manifest(name, target, existing))

        for directory in DIRECTORIES:
            (root / directory).mkdir(exist_ok=True)
        for doc in missing_docs:
            publish_new(staged / doc, root / doc)
        if has_manifest:
            (staged / manifest.name).replace(manifest)
        else:
            publish_new(staged / manifest.name, manifest)
    return missing_docs


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化 study-helper 学习项目")
    parser.add_argument("root", help="学习项目目录（不存在则创建）")
    parser.add_argument("--name", help="项目名（默认取目录名）")
    parser.add_argument("--target", help="学习目标描述（默认取项目名）")
    parser.add_argument("--existing", action="append", default=[], help="已有资料路径（可重复）")
    parser.add_argument("--force", action="store_true", help="仅覆盖 study.json，重置项目元数据和阶段状态；保留已有文档和记录")
    args = parser.parse_args()

    try:
        root = Path(args.root).resolve()
        name = args.name or root.name
        target = args.target or name
        existing = [str(Path(p).resolve()) for p in args.existing]
        created = initialize(root, name, target, existing, force=args.force)
    except (OSError, ValueError) as exc:
        _common.fail(str(exc))

    print(f"已初始化学习项目: {root}")
    print(f"  {_common.MANIFEST}（项目清单；background/goals/preferences 待填）")
    for doc in DOCUMENTS:
        print(f"  {doc}（{'生成模板' if doc in created else '保留原文件'}）")
    print("按当前学习需要填写相关内容；项目与记录方法见 references/record_guide.md，模板不作为开始解释的门槛。")


if __name__ == "__main__":
    main()
