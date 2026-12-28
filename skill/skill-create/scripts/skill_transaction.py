#!/usr/bin/env python3
"""技能候选副本与索引提交；失败回滚，回滚失败保留恢复材料。纯标准库。

调用方只修改 candidate；正常退出上下文后才校验并提交。单写者使用，
不承诺跨目录/索引的断电原子性。独立索引写入复用 atomic_write。
"""

import hashlib
import json
import os
import shutil
import tempfile
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from validate_skill import validate_skill
from skill_manifest import content_manifest, release_summary


def atomic_write(path: Path, data: bytes) -> None:
    """同目录临时文件先写完并 fsync，再原子替换；替换前失败保留原文件。"""
    fd, name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def tree_snapshot(root: Path) -> dict:
    """记录文件字节与空目录，并拒绝会越出候选副本的链接/联接点。"""
    result = {}
    pending = [root]
    while pending:
        path = pending.pop()
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(f"事务目录不能含符号链接或联接点: {path}")
        if not path.exists():
            if path == root:
                return result
            raise ValueError(f"扫描期间路径消失: {path}")
        relative = str(path.relative_to(root))
        if path.is_dir():
            result[relative] = None
            pending.extend(path.iterdir())
        elif path.is_file():
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            raise ValueError(f"不支持的文件类型: {path}")
    return result


class SkillTransaction:
    """一次技能目录与所属 index.json 的可回滚更新。"""

    def __init__(self, destination: Path, *, source: Path | None = None,
                 profile: str = "source", register: bool = False,
                 release_file: Path | None = None,
                 release_update: dict | None = None):
        if destination.is_symlink() or (hasattr(destination, "is_junction") and destination.is_junction()):
            raise ValueError(f"不能替换链接目录: {destination}")
        self.destination = destination.resolve()
        self.source = source if source is not None else self.destination
        self.profile = profile
        self.register = register
        self.root = self.destination.parent
        self.index = self.root / "index.json"
        self.stage = None
        self.keep_stage = False
        self.warnings = []
        self.release_file = Path(release_file).resolve() if release_file is not None else None
        self.release_update = release_summary(release_update) if release_update is not None else None
        if release_update is not None and self.release_update is None:
            raise ValueError("release 回执结构无效")

    def __enter__(self) -> Path:
        try:
            # Load the index module before snapshotting a self-update; otherwise
            # its newly generated pyc could look like a concurrent source edit.
            import build_index  # noqa: F401
            if self.destination.exists() and not self.destination.is_dir():
                raise ValueError(f"目标已存在且不是技能目录: {self.destination}")
            self.original = tree_snapshot(self.destination)
            if not self.source.is_dir():
                raise ValueError(f"源技能目录不存在: {self.source}")
            tree_snapshot(self.source)
            if self.index.is_symlink():
                raise ValueError(f"索引不能是符号链接: {self.index}")
            self.index_bytes = self.index.read_bytes() if self.index.exists() else None
            if self.release_file is not None:
                if self.release_file.is_symlink() or (hasattr(self.release_file, "is_junction") and self.release_file.is_junction()):
                    raise ValueError(f"release 回执不能是链接: {self.release_file}")
                self.release_bytes = self.release_file.read_bytes() if self.release_file.exists() else None
            else:
                self.release_bytes = None
            self.existing = json.loads(self.index_bytes) if self.index_bytes is not None else {}
            if not isinstance(self.existing, dict) or not isinstance(self.existing.get("skills", []), list):
                raise ValueError(f"索引结构无效，拒绝覆盖: {self.index}")
            # A directory later renamed into the skill root must inherit that
            # root's ACL. Windows mkdtemp uses a private 0700 ACL that survives
            # rename and can prevent the normal agent account reading the skill.
            stage = self.root / f".{self.destination.name}-txn-{uuid4().hex}"
            stage.mkdir()
            self.stage = stage
            self.candidate = self.stage / self.destination.name
            self.previous = self.stage / ".previous"
            self.previous_index = self.stage / ".index.previous"
            if self.index_bytes is not None:
                shutil.copy2(self.index, self.previous_index)
            shutil.copytree(self.source, self.candidate)
            return self.candidate
        except BaseException:
            self._cleanup()
            raise

    def _index_document(self) -> bytes:
        # Local import prevents a cycle: build_index also uses atomic_write.
        from build_index import build_document, read_skillsignore, scan_skills
        ignored = read_skillsignore(self.root)
        if self.destination.name in ignored or self.destination.name.startswith("."):
            raise ValueError("目标技能被索引忽略，拒绝提交未注册的修改")
        skills = scan_skills(self.root, ignored | {self.destination.name}, True, profile=self.profile)
        skills.extend(scan_skills(self.stage, set(), True, profile=self.profile))
        if not any(s["name"] == self.destination.name for s in skills):
            raise ValueError("候选技能未进入索引")
        document = build_document(sorted(skills, key=lambda s: s["name"]), self.existing)
        if self.register:
            entry = next(s for s in document["skills"] if s["name"] == self.destination.name)
            now = datetime.now(timezone.utc).isoformat()
            entry["added_at"] = entry["added_at"] or now
            entry["updated_at"] = now
            entry["notes"] = entry["notes"] or "由 install_skill.py 安装"
        if self.release_update is not None:
            entry = next(s for s in document["skills"] if s["name"] == self.destination.name)
            entry["release"] = self.release_update
            entry["runtime_digest"] = self.release_update.get("runtime_digest")
        return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    def _commit(self) -> None:
        tree_snapshot(self.candidate)
        errors, self.warnings = validate_skill(self.candidate, profile=self.profile)
        if errors:
            raise ValueError("候选副本校验失败，原技能未修改: " + "; ".join(errors))
        index_data = self._index_document()
        release_data = None
        if self.release_update is not None:
            if self.release_file is None:
                raise ValueError("release_update 需要 release_file")
            # The directory has not been moved yet; the same postcheck is
            # repeated after the candidate becomes the destination below.
            release_data = (json.dumps(self.release_update, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if tree_snapshot(self.destination) != self.original:
            raise ValueError("准备期间技能发生变化，拒绝覆盖")
        current_index = self.index.read_bytes() if self.index.exists() else None
        if current_index != self.index_bytes:
            raise ValueError("准备期间索引发生变化，拒绝覆盖")
        if self.release_file is not None:
            current_release = self.release_file.read_bytes() if self.release_file.exists() else None
            if current_release != self.release_bytes:
                raise ValueError("准备期间 release 回执发生变化，拒绝覆盖")
        index_attempted = False
        release_attempted = False
        try:
            if self.destination.exists():
                os.replace(self.destination, self.previous)
            os.replace(self.candidate, self.destination)
            index_attempted = True
            atomic_write(self.index, index_data)
            if release_data is not None:
                post = content_manifest(self.destination, "runtime")
                if post["digest"] != self.release_update.get("runtime_digest"):
                    raise ValueError("安装后 runtime 内容与 release.runtime_digest 不一致")
                release_attempted = True
                atomic_write(self.release_file, release_data)
        except BaseException as failure:
            recovery_errors = []
            try:
                # Inspect paths as an interrupt may arrive just after rename
                # and before Python can update a corresponding state flag.
                if not self.candidate.exists() and self.destination.exists():
                    os.replace(self.destination, self.stage / ".failed-candidate")
                if self.previous.exists():
                    os.replace(self.previous, self.destination)
            except BaseException as exc:
                recovery_errors.append(f"技能目录: {exc}")
            try:
                if index_attempted:
                    current = self.index.read_bytes() if self.index.exists() else None
                    if current != self.index_bytes:
                        if self.index_bytes is None:
                            self.index.unlink(missing_ok=True)
                        else:
                            os.replace(self.previous_index, self.index)
            except BaseException as exc:
                recovery_errors.append(f"索引: {exc}")
            try:
                if release_attempted:
                    current = self.release_file.read_bytes() if self.release_file.exists() else None
                    if current != self.release_bytes:
                        if self.release_bytes is None:
                            self.release_file.unlink(missing_ok=True)
                        else:
                            atomic_write(self.release_file, self.release_bytes)
            except BaseException as exc:
                recovery_errors.append(f"release: {exc}")
            if recovery_errors:
                self.keep_stage = True
                raise RuntimeError(
                    f"提交失败且回滚未完成；请保留恢复目录 {self.stage}；" + "; ".join(recovery_errors)
                ) from failure
            raise

    def _cleanup(self) -> None:
        if self.stage is None or self.keep_stage:
            return
        # Only remove this transaction's own resolved sibling directory.
        if self.stage.resolve().parent != self.root or not self.stage.name.startswith(f".{self.destination.name}-txn-"):
            raise RuntimeError(f"拒绝清理越界事务目录: {self.stage}")
        try:
            shutil.rmtree(self.stage)
        except OSError as exc:
            print(f"警告: 事务已结束，临时目录未能清理 {self.stage}: {exc}", file=sys.stderr)

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self._commit()
        finally:
            self._cleanup()
        return False
