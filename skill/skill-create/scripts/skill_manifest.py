#!/usr/bin/env python3
"""内容清单与 source/runtime 发布状态工具。

The manifest deliberately hashes only files below the supplied skill root.  It
does not follow links, and the digest is a hash of the canonical JSON file map
(``path -> sha256``), so callers can compare independently produced manifests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
PROFILES = ("source", "runtime")
EXCLUDED_DIRS = {"__pycache__"}
EXCLUDED_FILES = {".DS_Store"}


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    return bool(checker and checker())


def _reject_link(path: Path) -> None:
    # This check must happen before resolve(): resolving first would hide a
    # link/junction and could make a manifest include files outside its root.
    if path.is_symlink() or _is_junction(path):
        raise ValueError(f"清单不支持符号链接或联接点: {path}")


def _normalise_relative(path: Path) -> str:
    return path.as_posix()


def should_exclude(rel: Path, profile: str = "source") -> bool:
    """Return whether *rel* is excluded from a content manifest/package."""
    if profile not in PROFILES:
        raise ValueError(f"未知清单模式: {profile!r}")
    if any(part in EXCLUDED_DIRS for part in rel.parts):
        return True
    if rel.name in EXCLUDED_FILES or rel.suffix.lower() == ".pyc":
        return True
    return profile == "runtime" and any(part == "evals" for part in rel.parts)


def _canonical_file_map(files: dict[str, str]) -> bytes:
    return json.dumps(
        dict(sorted(files.items())),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def manifest_digest(files: dict[str, str]) -> str:
    return hashlib.sha256(_canonical_file_map(files)).hexdigest()


def runtime_projection(source: dict[str, Any]) -> dict[str, Any]:
    """Project a source manifest onto the files a runtime package contains."""
    files = {
        path: digest for path, digest in source.get("files", {}).items()
        if not should_exclude(Path(*path.split("/")), "runtime")
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": "runtime",
        "files": dict(sorted(files.items())),
        "digest": manifest_digest(files),
        "excluded": sorted(set(source.get("excluded", [])) | {path for path in source.get("files", {}) if should_exclude(Path(*path.split("/")), "runtime")}),
    }


def content_manifest(root: Path, profile: str = "source") -> dict[str, Any]:
    """Build a deterministic SHA-256 file manifest for a skill directory."""
    if profile not in PROFILES:
        raise ValueError(f"未知清单模式: {profile!r}")
    root = Path(root)
    _reject_link(root)
    if not root.is_dir():
        raise ValueError(f"不是技能目录: {root}")

    files: dict[str, str] = {}
    excluded: list[str] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        _reject_link(directory)
        try:
            children = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            raise ValueError(f"无法扫描清单目录 {directory}: {exc}") from exc
        for child in children:
            _reject_link(child)
            rel = child.relative_to(root)
            rel_text = _normalise_relative(rel)
            if should_exclude(rel, profile):
                excluded.append(rel_text)
                continue
            if child.is_dir():
                pending.append(child)
                continue
            if not child.is_file():
                raise ValueError(f"清单不支持的文件类型: {child}")
            try:
                files[rel_text] = hashlib.sha256(child.read_bytes()).hexdigest()
            except OSError as exc:
                raise ValueError(f"无法读取清单文件 {child}: {exc}") from exc

    files = dict(sorted(files.items()))
    excluded = sorted(set(excluded))
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": profile,
        "files": files,
        "digest": manifest_digest(files),
        "excluded": excluded,
    }


def _valid_release(release: Any) -> bool:
    if not isinstance(release, dict) or type(release.get("schema_version")) is not int or release.get("schema_version") != 1:
        return False
    required = ("skill_name", "source_path", "source_digest", "candidate_path", "candidate_digest", "runtime_digest", "acceptance", "status", "runtime_path", "package")
    if any(key not in release for key in required):
        return False
    if release.get("status") not in {"unsynced", "published"}:
        return False
    digests = (release.get("source_digest"), release.get("candidate_digest"), release.get("runtime_digest"))
    if any(not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value.lower()) for value in digests):
        return False
    if release["source_digest"] != release["candidate_digest"]:
        return False
    if release.get("runtime_path") is not None and not isinstance(release.get("runtime_path"), str):
        return False
    if release.get("status") == "published" and (not release.get("runtime_path") or release.get("package") is None):
        return False
    acceptance = release.get("acceptance")
    if not isinstance(acceptance, dict) or not isinstance(acceptance.get("path"), str) or not isinstance(acceptance.get("sha256"), str) or len(acceptance["sha256"]) != 64:
        return False
    if release.get("package") is not None:
        package = release["package"]
        if not isinstance(package, dict) or not isinstance(package.get("path"), str) or not isinstance(package.get("sha256"), str) or len(package["sha256"]) != 64:
            return False
    return all(isinstance(release[key], str) and release[key] for key in ("skill_name", "source_path", "source_digest", "candidate_path", "candidate_digest", "runtime_digest"))


def release_summary(release: Any) -> dict[str, Any] | None:
    """Return a structurally valid summary; callers must reject invalid records."""
    return dict(release) if _valid_release(release) else None


def validate_release_evidence(release_file: Path, release: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate receipt attachments, including nested checks/review evidence.

    The semantic validators live in ``improve.py`` because that module owns
    the candidate acceptance contract.  Importing them lazily keeps this
    low-level manifest module usable by every lifecycle script.
    """
    errors: list[str] = []
    receipt_root = Path(release_file).resolve().parent

    def resolve(value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (receipt_root / path).resolve()

    def check_hash(label: str, value: Any) -> Path | None:
        if not isinstance(value, dict) or not isinstance(value.get("path"), str) or not isinstance(value.get("sha256"), str):
            errors.append(f"{label} 引用无效")
            return None
        path = resolve(value["path"])
        try:
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        except OSError:
            actual = None
        if actual != value["sha256"]:
            errors.append(f"{label} 缺失或 sha256 不一致: {path}")
            return None
        return path

    acceptance_path = check_hash("acceptance", release.get("acceptance"))
    package = release.get("package")
    if package is not None:
        check_hash("package", package)
    if acceptance_path is None:
        return False, errors
    try:
        acceptance = json.loads(acceptance_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"acceptance 无法读取 JSON: {exc}")
        return False, errors
    if not isinstance(acceptance, dict):
        return False, errors + ["acceptance 顶层必须是对象"]
    candidate_path = resolve(release.get("candidate_path", ""))
    if not candidate_path.is_dir():
        errors.append(f"candidate_path 不存在: {candidate_path}")
    else:
        try:
            candidate_manifest = content_manifest(candidate_path, "source")
            if candidate_manifest["digest"] != release.get("candidate_digest"):
                errors.append("candidate 当前内容与 release.candidate_digest 不一致")
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    try:
        from improve import _validate_review, _validate_verify_record
        candidate_digest = str(release.get("candidate_digest", ""))
        expected_skill = str(release.get("skill_name", ""))
        if type(acceptance.get("schema_version")) is not int or acceptance.get("schema_version") != 1:
            errors.append("acceptance.schema_version 无效")
        if acceptance.get("skill_name") != expected_skill:
            errors.append("acceptance.skill_name 与 release 不一致")
        if not isinstance(acceptance.get("source_digest"), str) or not acceptance.get("source_digest"):
            errors.append("acceptance.source_digest 缺失")
        if Path(str(acceptance.get("candidate_path", ""))).resolve() != candidate_path.resolve():
            errors.append("acceptance.candidate_path 与 release 不一致")
        if acceptance.get("candidate_digest") != candidate_digest:
            errors.append("acceptance.candidate_digest 与 release 不一致")
        if not isinstance(acceptance.get("proposal_sha256"), str) or len(acceptance.get("proposal_sha256", "")) != 64:
            errors.append("acceptance.proposal_sha256 无效")
        metadata_path = candidate_path.parent.parent / "candidate.json"
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                errors.append(f"candidate.json 无法读取: {exc}")
                metadata = None
            if isinstance(metadata, dict):
                if type(metadata.get("schema_version")) is not int or metadata.get("schema_version") != 1 or metadata.get("skill_name") != expected_skill:
                    errors.append("candidate.json skill identity 不匹配")
                if metadata.get("candidate_digest") != candidate_digest or not metadata.get("candidate_path") or Path(str(metadata["candidate_path"])).resolve() != candidate_path.resolve():
                    errors.append("candidate.json candidate identity 不匹配")
                if metadata.get("source_digest") != acceptance.get("source_digest"):
                    errors.append("acceptance.source_digest 未匹配 candidate.json frozen source-before")
                source_ref = resolve(str(release.get("source_path", "")))
                if metadata.get("source_path") != str(source_ref):
                    errors.append("candidate.json source_path 与 release 不匹配")
                try:
                    if content_manifest(candidate_path, "runtime")["digest"] != release.get("runtime_digest") or metadata.get("runtime_digest") != content_manifest(candidate_path, "runtime")["digest"]:
                        errors.append("candidate/runtime projection 与 release 不匹配")
                except (OSError, ValueError) as exc:
                    errors.append(str(exc))
                proposal = metadata.get("proposal")
                if not isinstance(proposal, dict) or not isinstance(proposal.get("path"), str) or not isinstance(proposal.get("sha256"), str):
                    errors.append("candidate.json proposal identity 缺失")
                else:
                    proposal_path = resolve(proposal["path"])
                    try:
                        proposal_hash = hashlib.sha256(proposal_path.read_bytes()).hexdigest() if proposal_path.is_file() else None
                    except OSError:
                        proposal_hash = None
                    if proposal_hash != proposal["sha256"] or acceptance.get("proposal_sha256") != proposal["sha256"]:
                        errors.append("proposal 本体 hash 与 acceptance 不一致")
            else:
                # A release produced by improve.py carries the frozen
                # source-before record beside candidate/.
                errors.append(f"candidate.json 缺失: {metadata_path}")
                metadata = None
        else:
            errors.append(f"candidate.json 缺失: {metadata_path}")
        checks = acceptance.get("checks")
        verify_found = False
        if not isinstance(checks, list) or not checks:
            errors.append("acceptance.checks 必须是非空数组")
        else:
            for index, item in enumerate(checks):
                path = check_hash(f"acceptance.checks[{index}]", item)
                if path is None:
                    continue
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    value = None
                if isinstance(value, dict) and "runs" in value:
                    _validate_verify_record(path, candidate_path, candidate_digest)
                    verify_found = True
        if not verify_found:
            errors.append("acceptance 必须引用实际 passed verify_run 结果")
        review_path = check_hash("acceptance.review", acceptance.get("review"))
        if review_path is not None:
            _validate_review(review_path, str(release.get("skill_name", "")), candidate_path, candidate_digest)
    except (OSError, ValueError, TypeError) as exc:
        errors.append(str(exc))
    return not errors, errors


def compare_content(source: dict[str, Any], runtime: dict[str, Any] | None, release: dict[str, Any] | None = None, *, release_evidence: bool | None = None) -> dict[str, Any]:
    """Report correspondence conservatively, without treating missing evidence as failure."""
    source_digest = source.get("digest")
    distribution = runtime_projection(source)
    runtime_digest = runtime.get("digest") if runtime else None
    result: dict[str, Any] = {
        "source_digest": source_digest,
        "distribution_digest": distribution["digest"],
        "runtime_digest": runtime_digest,
        "correspondence": "unknown",
        "status": "unknown",
        "evidence": [],
    }
    if runtime is not None:
        result["correspondence"] = "match" if distribution["digest"] == runtime_digest else "mismatch"
        result["evidence"].append("source/runtime manifest")
    if release is None:
        return result
    result["evidence"].append("release.json")
    if release_evidence is False:
        result["status"] = "unsynced"
    elif source_digest != release.get("source_digest"):
        result["status"] = "stale"
    elif release.get("status") == "published":
        if release_evidence is not True:
            result["status"] = "unsynced"
        elif runtime is None:
            result["status"] = "unknown"
        elif source_digest == release.get("source_digest") == release.get("candidate_digest") and runtime_digest == release.get("runtime_digest") and distribution["digest"] == runtime_digest:
            result["status"] = "published"
        else:
            result["status"] = "unsynced"
    else:
        result["status"] = "unsynced"
    return result


def _load_release(path: Path) -> tuple[dict[str, Any] | None, bool | None]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"release 回执无法读取: {path}: {exc}") from exc
    release = release_summary(value)
    if release is None:
        raise ValueError(f"release 回执结构无效: {path}")
    accepted, _errors = validate_release_evidence(path, release)
    return release, accepted


def main() -> None:
    parser = argparse.ArgumentParser(description="生成并比较技能 source/runtime 内容清单")
    parser.add_argument("source", help="source 技能目录")
    parser.add_argument("--runtime", help="可选 runtime 技能目录")
    parser.add_argument("--release-file", help="可选 release.json 证据文件")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()
    try:
        source = content_manifest(Path(args.source), "source")
        runtime = content_manifest(Path(args.runtime), "runtime") if args.runtime else None
        release, release_evidence = _load_release(Path(args.release_file)) if args.release_file else (None, None)
        result = {
            "source": source,
            "runtime": runtime,
            "release": release,
            "distribution": runtime_projection(source),
            "comparison": compare_content(source, runtime, release, release_evidence=release_evidence),
        }
    except (OSError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        comparison = result["comparison"]
        print(f"source digest: {source['digest']}")
        print(f"runtime digest: {comparison['runtime_digest'] or 'unknown'}")
        print(f"correspondence: {comparison['correspondence']}")
        print(f"status: {comparison['status']}")


if __name__ == "__main__":
    main()
