#!/usr/bin/env python3
"""Locate, create missing records, or check two package-external Markdown files.

This tool never writes profile entries, opens sources, or maintains a cache.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID, uuid4

SKILL_ROOT = Path(__file__).resolve().parents[1]
FILES = {"current": "personal-divider-current.md", "decisions": "personal-divider-decisions.md"}
REQUIRED = {"revision", "kind", "checked", "scope", "source", "state", "uses", "history"}
FIELD = re.compile(r"^- (revision|kind|checked|scope|source|state|uses|history):\s*(.*?)\s*$")
HEADING = re.compile(r"^## ((BG|DEC)-[0-9]{4,}) — (\S.*?)\s*$")
REF = re.compile(r"((?:BG|DEC)-[0-9]{4,})@([1-9][0-9]*)\Z")
CODEX_THREAD = re.compile(r"codex://threads/([^\s/#?<>\x00-\x1f\\]+)(?:[?#][^\s<>\x00-\x1f\\]*)?")
LEGACY_THREAD = re.compile(
    r"thread://[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    r"(?:\?hostId=[^\s/#?&<>\x00-\x1f\\]+)?(?:#[^\s<>\x00-\x1f\\]*)?"
)


def markdown_lines(text: str) -> tuple[list[tuple[int, str]], bool]:
    """Return structural lines outside CommonMark-style backtick/tilde fences."""
    lines = []
    fence_char, fence_length = "", 0
    for number, line in enumerate(text.splitlines(), 1):
        if fence_char:
            if re.fullmatch(r" {0,3}" + re.escape(fence_char) + r"{" + str(fence_length) + r",}[ \t]*", line):
                fence_char, fence_length = "", 0
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
            fence_char, fence_length = match.group(1)[0], len(match.group(1))
            continue
        lines.append((number, line))
    return lines, bool(fence_char)


def safe_path(path: Path) -> Path:
    if not path.is_absolute():
        raise ValueError("路径必须为绝对路径，避免随工作目录产生副本")
    # Check the lexical path before resolve() hides an unsafe link or junction.
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError(f"记录路径不可经过符号链接或 junction: {part}")
    resolved = path.resolve()
    for part in (resolved, *resolved.parents):
        if part == SKILL_ROOT or (part / "SKILL.md").is_file():
            raise ValueError(f"用户记录必须位于技能包外: {resolved}")
    return resolved


def resolve_root(explicit: str | None = None) -> tuple[Path, str]:
    if explicit:
        raw, origin = explicit, "explicit"
    elif os.environ.get("PERSONAL_DIVIDER_HOME"):
        raw, origin = os.environ["PERSONAL_DIVIDER_HOME"], "PERSONAL_DIVIDER_HOME"
    else:
        raw, origin = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"), "CODEX_HOME/default"
    root = safe_path(Path(raw).expanduser())
    if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
        raise ValueError(f"记录父目录不存在或不可达，不另建目录/副本: {root}")
    for name in FILES.values():
        item = safe_path(root / name)
        if item.exists() and not item.is_file():
            raise ValueError(f"记录位置不是普通文件: {item}")
    return root, origin


def header(text: str, role: str) -> str:
    visible, unclosed = markdown_lines(text)
    if unclosed:
        raise ValueError(f"{role}: 未闭合代码块")
    lead_lines = []
    for _, line in visible:
        if line.startswith("## "):
            break
        lead_lines.append(line)
    lead = "\n".join(lead_lines)
    sets = re.findall(r"^record-set: (\S+)\s*$", lead, re.M)
    roles = re.findall(r"^file-role: (\S+)\s*$", lead, re.M)
    if len(sets) != 1 or roles != [role]:
        raise ValueError(f"{role}: 缺失、重复或冲突的 record-set/file-role")
    try:
        UUID(sets[0])
    except ValueError as exc:
        raise ValueError(f"{role}: record-set 必须为 UUID") from exc
    return sets[0]


def initialize(root: Path, created: list[str] | None = None) -> list[str]:
    existing_sets = []
    for role, name in FILES.items():
        path = safe_path(root / name)
        if path.exists():
            existing_sets.append(header(path.read_text(encoding="utf-8"), role))
    if len(set(existing_sets)) > 1:
        raise ValueError("两文件 record-set 冲突；未创建新文件")
    record_set = existing_sets[0] if existing_sets else str(uuid4())
    if created is None:
        created = []
    for role, name in FILES.items():
        path = safe_path(root / name)
        template = (SKILL_ROOT / "assets" / f"{role}_template.md").read_text(encoding="utf-8")
        try:
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(template.replace("{{record_set}}", record_set))
            created.append(str(path))
        except FileExistsError:
            if header(path.read_text(encoding="utf-8"), role) != record_set:
                raise ValueError(f"并行初始化出现不同 record-set；保留现状: {path}")
    return created


def valid_source(value: str, kind: str) -> bool:
    if value.startswith("user-report:"):
        report = re.fullmatch(r"user-report:([0-9]{4}-[0-9]{2}-[0-9]{2})/\S.*", value)
        if kind != "self_report" or not report:
            return False
        try:
            date.fromisoformat(report[1])
        except ValueError:
            return False
        return True
    match = re.fullmatch(r"\[[^\]\n]+\]\((.+)\)", value)
    if not match:
        return False
    target = match.group(1)
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    if re.match(r"https?://[^/\s]+(?:[/#?][^\s]*)?$", target):
        return True
    if chat := CODEX_THREAD.fullmatch(target):
        return chat.group(1) not in {".", ".."}
    if LEGACY_THREAD.fullmatch(target):
        return True
    return Path(target.split("#", 1)[0]).is_absolute()


def parse_records(text: str, role: str, errors: list[str]) -> list[dict]:
    entries = []
    current = None
    visible, _ = markdown_lines(text)
    for line_number, line in visible:
        if line.startswith("## "):
            match = HEADING.fullmatch(line)
            if not match:
                errors.append(f"{role}:{line_number}: 条目标题需要 ID 与简短标题")
                current = None
                continue
            entry_id, prefix, _ = match.groups()
            if prefix != ("BG" if role == "current" else "DEC"):
                errors.append(f"{role}:{line_number}: ID 前缀不符合文件职责")
            current = {"id": entry_id, "role": role, "fields": {}, "line": line_number}
            entries.append(current)
        elif current and (match := FIELD.fullmatch(line)):
            key, value = match.groups()
            if key in current["fields"]:
                errors.append(f"{current['id']}: 重复字段 {key}")
            current["fields"][key] = value
    return entries


def check_records(root: Path) -> dict:
    errors: list[str] = []
    entries: list[dict] = []
    sets = []
    for role, name in FILES.items():
        path = safe_path(root / name)
        if not path.is_file():
            errors.append(f"缺少文件: {path}")
            continue
        text = path.read_text(encoding="utf-8")
        try:
            sets.append(header(text, role))
        except ValueError as exc:
            errors.append(str(exc))
        entries.extend(parse_records(text, role, errors))
    if len(set(sets)) > 1:
        errors.append("两文件 record-set 冲突")
    by_id = {}
    for entry in entries:
        entry_id, fields = entry["id"], entry["fields"]
        if entry_id in by_id:
            errors.append(f"重复 ID: {entry_id}")
        by_id[entry_id] = entry
        missing = REQUIRED - fields.keys()
        if missing:
            errors.append(f"{entry_id}: 缺失字段 {', '.join(sorted(missing))}")
        if not re.fullmatch(r"[1-9][0-9]*", fields.get("revision", "")):
            errors.append(f"{entry_id}: revision 必须为正整数")
        if fields.get("kind") not in {"source_fact", "self_report", "observation", "inference"}:
            errors.append(f"{entry_id}: 未知 kind")
        try:
            checked = fields.get("checked", "")
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", checked):
                raise ValueError("date format")
            date.fromisoformat(checked)
        except ValueError:
            errors.append(f"{entry_id}: checked 需要有效 ISO 日期")
        if not re.fullmatch(r"(?:shared|project:[^,\s]+)(?:,\s*(?:shared|project:[^,\s]+))*", fields.get("scope", "")):
            errors.append(f"{entry_id}: scope 需要 shared 或 project:名称")
        if not valid_source(fields.get("source", ""), fields.get("kind", "")):
            errors.append(f"{entry_id}: source 缺失或不安全/不支持")
        states = {"current"} if entry["role"] == "current" else {"proposed", "chosen", "executed", "outcome_pending", "reviewed", "archived"}
        if fields.get("state") not in states:
            errors.append(f"{entry_id}: state 不符合文件职责")
    edges = {entry_id: [] for entry_id in by_id}
    for entry in entries:
        for key in ("uses", "history"):
            value = entry["fields"].get(key, "")
            if value == "none":
                continue
            for ref in value.split(","):
                match = REF.fullmatch(ref.strip())
                if not match:
                    errors.append(f"{entry['id']}: {key} 引用格式错误")
                    continue
                target_id, target_revision = match.group(1), int(match.group(2))
                target = by_id.get(target_id)
                if not target:
                    errors.append(f"{entry['id']}: {key} 未知引用 {target_id}")
                    continue
                if target_id == entry["id"]:
                    errors.append(f"{entry['id']}: 不允许自引用")
                actual = target["fields"].get("revision", "")
                if actual.isdigit() and (target_revision != int(actual) if key == "uses" else target_revision > int(actual)):
                    errors.append(f"{entry['id']}: {key} 版本不匹配 {ref.strip()}，当前为 {actual}")
                if key == "uses":
                    edges[entry["id"]].append(target_id)
                    scopes = {s.strip() for s in entry["fields"].get("scope", "").split(",")}
                    target_scopes = {s.strip() for s in target["fields"].get("scope", "").split(",")}
                    if "shared" not in target_scopes and ("shared" in scopes or not scopes.intersection(target_scopes)):
                        errors.append(f"{entry['id']}: uses 范围不兼容 {target_id}")
    visiting, visited = set(), set()

    def visit(entry_id: str) -> None:
        if entry_id in visiting:
            errors.append(f"uses 存在循环依赖: {entry_id}")
            return
        if entry_id in visited:
            return
        visiting.add(entry_id)
        for target in edges[entry_id]:
            visit(target)
        visiting.remove(entry_id)
        visited.add(entry_id)

    for entry_id in edges:
        visit(entry_id)
    return {"status": "invalid" if errors else "valid", "entry_count": len(entries), "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="定位两份包外个人记录；默认只读，不显示正文")
    parser.add_argument("--root", help="本次明确权威的绝对目录；不迁移低优先级旧位置")
    parser.add_argument("--init", action="store_true", help="只创建缺失文件，不覆盖已有内容")
    parser.add_argument("--check", action="store_true", help="读取两文件校验结构/来源/内部引用，不证明内容为真")
    args = parser.parse_args(argv)
    created = []
    try:
        root, origin = resolve_root(args.root)
        if args.init:
            initialize(root, created)
        result = {"root": str(root), "origin": origin, "files": {role: {"path": str(root / name), "exists": (root / name).is_file()} for role, name in FILES.items()}, "created": created}
        if args.check:
            result["check"] = check_records(root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("check", {}).get("status") == "invalid" else 0
    except (OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc), "created": created, "note": "未覆盖已有文件；初始化中断时请核对两条实际路径后重跑"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
