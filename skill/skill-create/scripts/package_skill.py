#!/usr/bin/env python3
"""把技能目录打包成 .skill（zip）文件，打包前先校验。纯标准库。

打包约定：
- 校验不通过不打包
- 排除开发期内容：evals/、__pycache__、*.pyc、.DS_Store
- zip 根包含技能目录本身（解包后是一个 <name>/ 目录）

用法：
    python scripts/package_skill.py ../my-skill --output dist
"""

import argparse
import hashlib
import os
import sys
import tempfile
import zipfile
from pathlib import Path

from skill_manifest import content_manifest, should_exclude as _manifest_should_exclude
from validate_skill import validate_skill


def package_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def should_exclude(rel: Path, profile: str = "runtime") -> bool:
    """Compatibility wrapper; package defaults to the runtime profile."""
    return _manifest_should_exclude(rel, profile)


def main() -> None:
    parser = argparse.ArgumentParser(description="打包技能为 .skill 文件")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument("--output", default=".", help="输出目录（默认当前目录）")
    args = parser.parse_args()

    raw_skill_path = Path(args.skill_path)
    if raw_skill_path.is_symlink() or (hasattr(raw_skill_path, "is_junction") and raw_skill_path.is_junction()):
        print(f"错误: 技能根不能是符号链接或联接点: {raw_skill_path}")
        sys.exit(1)
    skill_path = raw_skill_path.resolve()
    if not (skill_path / "SKILL.md").exists():
        print(f"错误: {skill_path} 不是技能目录（缺少 SKILL.md）")
        sys.exit(1)

    print(f"校验: {skill_path}")
    errors, warnings = validate_skill(skill_path, profile="source")
    for item in warnings:
        print(f"警告: {item}")
    if errors:
        print("校验失败，不打包:")
        for item in errors:
            print(f"  - {item}")
        sys.exit(1)

    source_before = content_manifest(skill_path, "source")
    runtime_before = content_manifest(skill_path, "runtime")

    output_dir = Path(args.output).resolve()
    try:
        output_dir.relative_to(skill_path)
    except ValueError:
        pass
    else:
        print("错误: 输出目录不能位于技能目录内（避免把包自身纳入内容）")
        sys.exit(1)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{skill_path.name}.skill"

    # Build beside the destination and replace it only after the complete zip
    # is closed.  A half-written package must never look installable.
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}-", dir=output_dir)
    os.close(fd)
    temporary = Path(temp_name)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel_text in sorted(runtime_before["files"]):
                file_path = skill_path / Path(*rel_text.split("/"))
                arcname = Path(skill_path.name) / Path(*rel_text.split("/"))
                if not file_path.is_file():
                    raise RuntimeError(f"打包期间文件消失: {rel_text}")
                zf.write(file_path, arcname.as_posix())
                print(f"  打包: {arcname.as_posix()}")
            for excluded in runtime_before["excluded"]:
                print(f"  跳过: {skill_path.name}/{excluded}")
        source_after = content_manifest(skill_path, "source")
        runtime_after = content_manifest(skill_path, "runtime")
        if source_after != source_before or runtime_after != runtime_before:
            raise RuntimeError("打包期间技能内容发生变化，拒绝生成包")
        os.replace(temporary, output)
    finally:
        if temporary.exists():
            temporary.unlink()

    print(f"\n已生成: {output} (sha256={package_sha256(output)})")


if __name__ == "__main__":
    main()
