#!/usr/bin/env python3
"""Local skill inventory and recoverable removal. Standard library only.

One explicit root per operation; no network, subprocess, permanent deletion, or
inference of human approval. Callers review a frozen plan before applying it.
Single writer, like SkillTransaction; not a power-loss atomic transaction.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from build_index import read_skillsignore
from skill_transaction import atomic_write, tree_snapshot
from skillmd import parse_frontmatter


NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(path: Path) -> Path:
    """Reject links/junctions on the entire existing path, before resolving."""
    path = path.absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError(f"链接或联接点不在本工具管理范围: {part}")
    return path.resolve()


def target_at(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("技能名必须是小写字母/数字及单个连字符，不能含路径")
    target = plain(root / name)
    if target.parent != root:
        raise ValueError("技能目标必须是根目录的直接子目录")
    return target


def read_index(root: Path) -> tuple[dict, bytes]:
    data = plain(root / "index.json").read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict) or not isinstance(doc.get("skills"), list):
        raise ValueError("索引结构损坏；先用 build_index.py 核对，不降级为空库")
    seen = set()
    for entry in doc["skills"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError("索引条目损坏")
        if entry["name"] in seen:
            raise ValueError("索引有重复技能名")
        seen.add(entry["name"])
    return doc, data


def inventory(root: Path, query: str = "", name: str | None = None) -> dict:
    root = plain(root)
    doc, _ = read_index(root)
    indexed = {entry["name"]: entry for entry in doc["skills"]}
    ignore = read_skillsignore(root)
    names = {p.name for p in root.iterdir() if (p / "SKILL.md").is_file()}
    names.update(indexed)
    rows = []
    for item in sorted(names):
        if item.startswith(".") or item in ignore or (name is not None and item != name):
            continue
        path = target_at(root, item)
        entry = indexed.get(item, {})
        row = {"name": item, "path": str(path), "registered": item in indexed,
               "enabled": entry.get("enabled"), "scope": entry.get("scope"),
               "present": (path / "SKILL.md").is_file()}
        if row["present"]:
            md = plain(path / "SKILL.md").read_bytes()
            fields, error = parse_frontmatter(md.decode("utf-8"))
            row.update(description=fields.get("description", ""),
                       index_matches_skill_md=entry.get("checksum") == digest(md))
            if error or fields.get("name") != item:
                row["error"] = error or "frontmatter name 与目录不一致"
            if name is not None:
                row["skill_md"] = md.decode("utf-8")
                row["registration"] = entry
        else:
            row.update(description=entry.get("description", ""), error="索引指向的技能文件缺失")
        haystack = f"{item} {row['description']}".casefold()
        if all(word in haystack for word in query.casefold().split()):
            rows.append(row)
    if name is not None and not rows:
        raise ValueError(f"找不到技能: {name}")
    return {"root": str(root), "query": query, "skills": rows, "count": len(rows)}


def removal_plan(root: Path, name: str, profile: str) -> dict:
    root = plain(root)
    if profile not in ("source", "runtime"):
        raise ValueError("profile 必须明确为 source 或 runtime")
    target = target_at(root, name)
    if not plain(target / "SKILL.md").is_file():
        raise ValueError(f"不是可识别的技能目录: {target}")
    doc, data = read_index(root)
    entries = [item for item in doc["skills"] if item["name"] == name]
    if len(entries) != 1 or entries[0].get("path") != f"./{name}":
        raise ValueError("目标必须有唯一且指向 ./<name> 的登记；先核对索引")
    return {"schema_version": 1, "operation": "remove", "root": str(root),
            "name": name, "profile": profile, "target": str(target),
            "snapshot": tree_snapshot(target), "index_sha256": digest(data)}


def plan_identity(plan: dict, confirm: str) -> tuple[Path, Path]:
    if (not isinstance(plan, dict) or plan.get("schema_version") != 1
            or plan.get("operation") != "remove" or confirm != plan.get("name")
            or plan.get("profile") not in ("source", "runtime")):
        raise ValueError("计划格式/确认名称无效")
    root = plain(Path(plan["root"]))
    target = target_at(root, plan["name"])
    if str(root) != plan["root"] or str(target) != plan["target"]:
        raise ValueError("计划根路径或目标不一致，拒绝越界")
    return root, target


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def index_with(doc: dict, entries: list[dict]) -> bytes:
    return json_bytes({**doc, "skills": entries, "count": len(entries), "generated_at": now()})


def apply_remove(plan: dict, confirm: str) -> dict:
    root, target = plan_identity(plan, confirm)
    if removal_plan(root, confirm, plan["profile"]) != plan:
        raise ValueError("技能内容或索引已变化；重新生成并审查计划")
    doc, before = read_index(root)
    backup = plain(root / ".skill-trash" / uuid4().hex)
    backup.mkdir(parents=True, exist_ok=False)
    archive = backup / confirm
    receipt_path = backup / "receipt.json"
    receipt = {"schema_version": 1, "state": "prepared", "plan": plan,
               "archive": str(archive), "receipt_path": str(receipt_path), "created_at": now()}
    atomic_write(backup / "index-before.json", before)
    atomic_write(receipt_path, json_bytes(receipt))
    moved = False
    try:
        # Do not substitute a stale index read for the frozen preconditions.
        if removal_plan(root, confirm, plan["profile"]) != plan:
            raise ValueError("准备恢复材料期间内容变化；未执行移除")
        target.rename(archive)
        moved = True
        atomic_write(root / "index.json", index_with(doc, [s for s in doc["skills"] if s["name"] != confirm]))
        receipt.update(state="removed", completed_at=now())
        atomic_write(receipt_path, json_bytes(receipt))
    except BaseException as exc:
        if moved:
            try:
                archive.rename(target)
                atomic_write(root / "index.json", before)
                receipt.update(state="rolled_back", error=str(exc))
                atomic_write(receipt_path, json_bytes(receipt))
            except BaseException as rollback:
                raise RuntimeError(f"移除与回滚失败，保留恢复材料 {backup}: {rollback}") from exc
        raise
    return receipt


def restore(receipt_path: Path, confirm: str) -> dict:
    receipt_path = plain(receipt_path)
    receipt = json.loads(receipt_path.read_bytes())
    if not isinstance(receipt, dict) or receipt.get("state") != "removed":
        raise ValueError("回执不是待恢复的 removed 状态")
    plan = receipt["plan"]
    root, target = plan_identity(plan, confirm)
    backup = receipt_path.parent
    if (backup.parent != root / ".skill-trash" or receipt_path.name != "receipt.json"
            or not re.fullmatch(r"[0-9a-f]{32}", backup.name)
            or receipt.get("receipt_path") != str(receipt_path)):
        raise ValueError("恢复回执必须位于原根目录的 .skill-trash/<id>/receipt.json")
    archive = plain(backup / confirm)
    if receipt.get("archive") != str(archive) or tree_snapshot(archive) != plan["snapshot"]:
        raise ValueError("恢复原件内容已变化或路径不一致")
    before_removal = plain(backup / "index-before.json").read_bytes()
    if digest(before_removal) != plan["index_sha256"]:
        raise ValueError("原索引恢复材料已变化")
    original = json.loads(before_removal)
    old_entries = [s for s in original["skills"] if s["name"] == confirm]
    if len(old_entries) != 1 or old_entries[0].get("path") != f"./{confirm}":
        raise ValueError("原登记内容无效")
    doc, current = read_index(root)
    if target.exists() or any(s["name"] == confirm for s in doc["skills"]):
        raise ValueError("同名目录或登记已存在；恢复不会覆盖新版本")
    moved = False
    try:
        archive.rename(target)
        moved = True
        entries = sorted([*doc["skills"], old_entries[0]], key=lambda s: s["name"])
        atomic_write(root / "index.json", index_with(doc, entries))
        receipt.update(state="restored", restored_at=now())
        atomic_write(receipt_path, json_bytes(receipt))
    except BaseException as exc:
        if moved:
            try:
                target.rename(archive)
                atomic_write(root / "index.json", current)
                receipt["state"] = "removed"
                atomic_write(receipt_path, json_bytes(receipt))
            except BaseException as rollback:
                raise RuntimeError(f"恢复与回滚失败，保留材料 {backup}: {rollback}") from exc
        raise
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description="技能库查询、移除计划、可恢复移除与恢复")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="包含禁用项；读取实际文件并标记登记差异")
    listing.add_argument("root", type=Path)
    listing.add_argument("--query", default="")
    showing = commands.add_parser("show")
    showing.add_argument("root", type=Path)
    showing.add_argument("name")
    planning = commands.add_parser("remove-plan", help="只向 stdout 输出计划，不改目录/索引")
    planning.add_argument("root", type=Path)
    planning.add_argument("name")
    planning.add_argument("--profile", choices=("source", "runtime"), required=True)
    removing = commands.add_parser("apply-remove", help="仅对已审查且获授权的计划使用")
    removing.add_argument("plan", type=Path)
    removing.add_argument("--confirm", required=True)
    restoring = commands.add_parser("restore", help="恢复原件，不覆盖同名技能")
    restoring.add_argument("receipt", type=Path)
    restoring.add_argument("--confirm", required=True)
    args = parser.parse_args()
    try:
        if args.command == "list":
            result = inventory(args.root, args.query)
        elif args.command == "show":
            result = inventory(args.root, name=args.name)
        elif args.command == "remove-plan":
            result = removal_plan(args.root, args.name, args.profile)
        elif args.command == "apply-remove":
            result = apply_remove(json.loads(plain(args.plan).read_bytes()), args.confirm)
        else:
            result = restore(args.receipt, args.confirm)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
