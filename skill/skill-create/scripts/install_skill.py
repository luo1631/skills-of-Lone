#!/usr/bin/env python3
"""安装 .skill 包到技能根目录，并更新唯一的 index.json（注册态直接写在索引里）。纯标准库。

用法：
    python scripts/install_skill.py dist/template.skill --root ..

行为：
- 解包到临时目录并校验（防路径穿越、校验 SKILL.md）
- 已存在同名技能时拒绝安装（--force 覆盖）
- 重新扫描并刷新 index.json，把该技能的 enabled=true, scope=["default"] 写进索引
"""

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from skill_transaction import SkillTransaction, atomic_write
from skill_manifest import content_manifest, release_summary, validate_release_evidence


def extract_safely(skill_file: Path) -> tuple[Path, Path]:
    """解包 .skill 到临时目录，返回包含 SKILL.md 的技能目录。"""
    try:
        zf = zipfile.ZipFile(skill_file)
    except zipfile.BadZipFile as exc:
        print(f"错误: {skill_file} 不是合法的 .skill（zip）文件: {exc}")
        sys.exit(1)

    tmp = Path(tempfile.mkdtemp(prefix="skill-install-"))
    try:
        with zf:
            for info in zf.infolist():
                target = (tmp / info.filename).resolve()
                if not target.is_relative_to(tmp.resolve()):
                    raise ValueError(f"包内路径越界: {info.filename}")
            zf.extractall(tmp)
        candidates = list(tmp.iterdir())
        if len(candidates) != 1 or not (candidates[0] / "SKILL.md").is_file():
            raise ValueError("包内必须只有一个含 SKILL.md 的技能目录")
        return candidates[0], tmp
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence_path(release_file: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (release_file.parent / path).resolve()


def _validate_release(release_file: Path, skill_file: Path, skill_dir: Path) -> dict:
    try:
        release = json.loads(release_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"release 回执无法读取: {exc}") from exc
    release = release_summary(release)
    if release is None:
        raise ValueError("release 回执结构无效")

    source_path = _evidence_path(release_file, release["source_path"])
    candidate_path = _evidence_path(release_file, release["candidate_path"])
    if release["skill_name"] != skill_dir.name or source_path.name != release["skill_name"] or candidate_path.name != release["skill_name"]:
        raise ValueError("release skill/source/candidate identity 不一致")
    if release["source_digest"] != release["candidate_digest"]:
        raise ValueError("release source_digest 与 candidate_digest 不一致")
    if not source_path.is_dir() or content_manifest(source_path, "source")["digest"] != release["source_digest"]:
        raise ValueError("release.source_path 当前内容与 source_digest 不一致")
    if not candidate_path.is_dir() or content_manifest(candidate_path, "source")["digest"] != release["candidate_digest"]:
        raise ValueError("release.candidate_path 当前内容与 candidate_digest 不一致")

    projected_source = content_manifest(source_path, "runtime")
    if projected_source["digest"] != release["runtime_digest"]:
        raise ValueError("source runtime projection 与 release.runtime_digest 不一致")
    valid_evidence, evidence_errors = validate_release_evidence(release_file, release)
    if not valid_evidence:
        raise ValueError("release 嵌套验收证据无效: " + "; ".join(evidence_errors))
    acceptance_path = _evidence_path(release_file, release["acceptance"]["path"])
    try:
        acceptance = json.loads(acceptance_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"acceptance 无法读取 JSON: {exc}") from exc
    metadata_path = candidate_path.parent.parent / "candidate.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"candidate.json 无法读取 JSON: {exc}") from exc
    if not isinstance(acceptance, dict) or acceptance.get("schema_version") != 1 or acceptance.get("skill_name") != release["skill_name"] or Path(str(acceptance.get("candidate_path", ""))).resolve() != candidate_path.resolve() or acceptance.get("candidate_digest") != release["candidate_digest"]:
        raise ValueError("acceptance identity 与 release/candidate 不一致")
    if not isinstance(metadata, dict) or metadata.get("source_path") != str(source_path) or metadata.get("source_digest") != acceptance.get("source_digest") or metadata.get("candidate_digest") != release["candidate_digest"]:
        raise ValueError("candidate.json 未提供匹配的 frozen source-before 元数据")
    proposal = metadata.get("proposal")
    proposal_path = _evidence_path(release_file, str(proposal.get("path", ""))) if isinstance(proposal, dict) else None
    if proposal_path is None or not proposal_path.is_file() or not isinstance(proposal.get("sha256"), str) or _sha256(proposal_path) != proposal["sha256"] or acceptance.get("proposal_sha256") != proposal["sha256"]:
        raise ValueError("proposal frozen evidence 缺失或哈希不一致")

    runtime_manifest = content_manifest(skill_dir, "runtime")
    if runtime_manifest["digest"] != release["runtime_digest"]:
        raise ValueError(".skill 包内容与 release.runtime_digest 不一致")
    package = release.get("package")
    if package is not None:
        package_path = _evidence_path(release_file, package["path"])
        if not package_path.is_file() or _sha256(package_path) != package["sha256"]:
            raise ValueError("release package 证据缺失或 sha256 不一致")
    return release


def _mark_unsynced(release_file: Path) -> None:
    """Record a failed release attempt while retaining all evidence fields."""
    try:
        current = json.loads(release_file.read_text(encoding="utf-8"))
        if release_summary(current) is None:
            return
        current["status"] = "unsynced"
        current["runtime_path"] = None
        current["package"] = None
        atomic_write(release_file, (json.dumps(current, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # Invalid evidence is reported by the caller; do not overwrite it with
        # a fabricated receipt.
        return


def install_skill(skill_file: Path, root: Path, *, force: bool = False,
                  release_file: Path | None = None) -> Path:
    """候选包复制、校验与索引准备成功后才替换旧技能。"""
    root = root.resolve()
    skill_dir, tmp = extract_safely(skill_file)
    try:
        try:
            dest = root / skill_dir.name
            if dest.exists() and not force:
                raise ValueError(f"{dest} 已存在（--force 覆盖）")
            release = _validate_release(release_file.resolve(), skill_file, skill_dir) if release_file is not None else None
            release_update = None
            if release is not None:
                release_update = dict(release)
                release_update["status"] = "published"
                release_update["runtime_path"] = str(dest)
                release_update["package"] = {"path": str(skill_file), "sha256": _sha256(skill_file)}
            root.mkdir(parents=True, exist_ok=True)
            transaction = SkillTransaction(
                dest, source=skill_dir, profile="runtime", register=True,
                release_file=release_file, release_update=release_update,
            )
            with transaction:
                pass
            for item in transaction.warnings:
                print(f"警告: {item}")
            return dest
        except BaseException:
            if release_file is not None:
                _mark_unsynced(release_file.resolve())
            raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="安装 .skill 包到技能根")
    parser.add_argument("skill_file", help=".skill 文件路径")
    parser.add_argument("--root", required=True, help="技能根目录")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的同名技能")
    parser.add_argument("--release-file", help="可选 release.json；安装前验证，成功后写 published 回执")
    args = parser.parse_args()

    skill_file = Path(args.skill_file).resolve()
    if not skill_file.is_file():
        print(f"错误: 文件不存在: {skill_file}")
        sys.exit(1)

    try:
        dest = install_skill(skill_file, Path(args.root), force=args.force,
                             release_file=Path(args.release_file) if args.release_file else None)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"安装失败: {exc}")
        sys.exit(1)
    print(f"已安装: {dest}")
    print(f"已注册并刷新: {dest.parent / 'index.json'}")


if __name__ == "__main__":
    main()
