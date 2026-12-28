#!/usr/bin/env python3
"""扫描技能根目录，生成唯一的 index.json（发现 + 注册合一）。纯标准库。

- 默认跳过 .skillsignore 中列出的目录
- 每个技能先过 validate_skill 校验，失败即中止（--no-validate 跳过）
- --check 对比现有 index.json，检测漂移（用于 CI / 提交前检查）
- 每个技能条目直接携带注册态：enabled / scope / added_at / updated_at / notes
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from skillmd import parse_frontmatter
from validate_skill import VALIDATION_PROFILES, validate_skill
from skill_transaction import atomic_write
from skill_manifest import content_manifest, release_summary

SCHEMA_VERSION = "1.0"

COMPARE_KEYS = (
    "name",
    "description",
    "path",
    "license",
    "compatibility",
    "metadata",
    "has_scripts",
    "has_references",
    "has_assets",
    "has_evals",
    "skill_md_lines",
    "checksum",
    "content_digest",
    "runtime_digest",
)


def read_skillsignore(root: Path) -> set[str]:
    ignore: set[str] = set()
    path = root / ".skillsignore"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                ignore.add(line.rstrip("/"))
    return ignore


def skill_checksum(md: Path) -> str:
    return hashlib.sha256(md.read_bytes()).hexdigest()


def scan_skills(root: Path, ignore: set[str], validate: bool, *, profile: str = "source") -> list[dict]:
    skills: list[dict] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in ignore:
            continue
        md = entry / "SKILL.md"
        if not md.exists():
            continue

        fields, parse_error = parse_frontmatter(md.read_text(encoding="utf-8"))
        if parse_error:
            print(f"错误: {entry.name}/SKILL.md {parse_error}")
            sys.exit(1)

        if validate:
            errors, warnings = validate_skill(entry, profile=profile)
            for item in warnings:
                print(f"警告: [{entry.name}] {item}")
            if errors:
                print(f"错误: 技能 {entry.name} 校验失败:")
                for item in errors:
                    print(f"  - {item}")
                sys.exit(1)

        manifest = content_manifest(entry, profile)
        runtime_manifest = content_manifest(entry, "runtime")

        skills.append(
            {
                "name": fields.get("name", entry.name),
                "description": fields.get("description", ""),
                "path": f"./{entry.name}",
                "license": fields.get("license"),
                "compatibility": fields.get("compatibility"),
                "metadata": fields.get("metadata", {}),
                "has_scripts": (entry / "scripts").is_dir(),
                "has_references": (entry / "references").is_dir(),
                "has_assets": (entry / "assets").is_dir(),
                "has_evals": (entry / "evals" / "evals.json").is_file(),
                "skill_md_lines": len(md.read_text(encoding="utf-8").splitlines()),
                "checksum": skill_checksum(md),
                "content_digest": manifest["digest"],
                "runtime_digest": runtime_manifest["digest"],
            }
        )
    return skills


def _is_template(skill: dict) -> bool:
    return skill.get("metadata", {}).get("template") in (True, "true", "True")


def build_document(skills: list[dict], existing: dict | None = None) -> dict:
    old_by_name = {}
    if existing:
        old_by_name = {s["name"]: s for s in existing.get("skills", [])}
    for skill in skills:
        old = old_by_name.get(skill["name"], {})
        template = _is_template(skill)
        skill["enabled"] = False if template else bool(old.get("enabled", True))
        skill["scope"] = [] if template else list(old.get("scope") or ["default"])
        skill["added_at"] = old.get("added_at") or ""
        skill["updated_at"] = old.get("updated_at") or ""
        skill["notes"] = old.get("notes") or ""
        old_release = release_summary(old.get("release"))
        if "release" in old and old_release is None:
            raise ValueError(f"{skill['name']} 的 release 摘要损坏，拒绝覆盖索引")
        # A scan computes the current source/runtime projection.  It may carry
        # a prior receipt as evidence, but never promotes or rewrites it.
        if old_release is not None:
            skill["release"] = old_release
        if "release_summary" in old and "release" not in skill:
            old_summary = release_summary(old.get("release_summary"))
            if old_summary is not None:
                skill["release"] = old_summary
            else:
                raise ValueError(f"{skill['name']} 的 release_summary 损坏，拒绝覆盖索引")
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "skills_root": "./",
        "skills": skills,
        "count": len(skills),
    }


def check_document(expected: dict, existing: dict) -> list[str]:
    diffs: list[str] = []
    if existing.get("schema_version") != expected["schema_version"]:
        diffs.append(
            f"schema_version: index={existing.get('schema_version')!r} "
            f"应为 {expected['schema_version']!r}"
        )

    exp_skills = expected["skills"]
    act_skills = existing.get("skills", [])
    exp_by_name = {s["name"]: s for s in exp_skills}
    act_by_name = {s["name"]: s for s in act_skills}

    if sorted(exp_by_name) != sorted(act_by_name):
        diffs.append(
            f"技能列表不一致: index={sorted(act_by_name)} 扫描={sorted(exp_by_name)}"
        )

    for name in sorted(exp_by_name):
        actual = act_by_name.get(name)
        if actual is None:
            continue
        for key in COMPARE_KEYS:
            if exp_by_name[name].get(key) != actual.get(key):
                diffs.append(
                    f"{name}.{key}: index={actual.get(key)!r} "
                    f"应为 {exp_by_name[name].get(key)!r}"
                )
    return diffs


def main() -> None:
    parser = argparse.ArgumentParser(description="生成技能索引 index.json（发现层）")
    parser.add_argument("skills_root", nargs="?", default=".", help="技能根目录")
    parser.add_argument("--output", help="输出文件（默认 <skills_root>/index.json）")
    parser.add_argument("--no-validate", action="store_true", help="跳过每个技能的规范校验")
    parser.add_argument("--check", action="store_true", help="检查 index.json 是否过期，不写入")
    parser.add_argument("--profile", choices=VALIDATION_PROFILES, default="source",
                        help="源码根用 source（默认）；已安装的技能根用 runtime")
    args = parser.parse_args()

    root = Path(args.skills_root).resolve()
    skills = scan_skills(root, read_skillsignore(root), validate=not args.no_validate, profile=args.profile)
    output = Path(args.output) if args.output else root / "index.json"

    existing = {}
    if output.exists():
        try:
            existing = json.loads(output.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f"错误: 现有索引损坏，拒绝覆盖 {output}: {exc}")
            sys.exit(1)

    document = build_document(skills, existing)

    if args.check:
        if not output.exists():
            print(f"index.json 不存在: {output}")
            sys.exit(1)
        diffs = check_document(document, existing)
        if diffs:
            print("index.json 已过期，请重新运行 build_index.py：")
            for item in diffs:
                print(f"  - {item}")
            sys.exit(1)
        print(f"index.json 最新（{len(skills)} 个技能）")
        return

    atomic_write(output, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(f"已生成 {output}: {len(skills)} 个技能")


if __name__ == "__main__":
    main()
