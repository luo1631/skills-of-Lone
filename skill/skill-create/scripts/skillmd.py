#!/usr/bin/env python3
"""SKILL.md frontmatter 的最小解析器与规范常量（纯标准库）。

只支持技能 frontmatter 实际会用到的 YAML 子集：
- key: value 标量（可带引号，支持行内 # 注释）
- 块标量：|、>（含 -/+ chomping 变体）
- metadata: 下的缩进映射

完整 YAML 特性（锚点、多文档等）不属于技能 frontmatter 的使用范围。
frontmatter 规则供校验器共享；项目生命周期要求见 ../references/operations.md。
"""

import re
from pathlib import Path

# agentskills.io 规范允许的 frontmatter 字段
ALLOWED_FIELDS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}

NAME_RE = re.compile(r"^[a-z0-9-]+$")
MAX_NAME_LEN = 64
MAX_DESCRIPTION_LEN = 1024
MAX_COMPATIBILITY_LEN = 500
MAX_BODY_LINES = 500  # 渐进披露建议值

_BLOCK_INDICATORS = {"|", ">", "|-", ">-", "|+", ">+"}


def _strip_inline_comment(value: str) -> str:
    """去掉标量行内未被引号包裹的 # 注释。"""
    in_single = False
    in_double = False
    for idx, ch in enumerate(value):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or value[idx - 1] in " \t":
                return value[:idx].rstrip()
    return value


def _scalar(value: str) -> str:
    """去首尾空白与配对引号；双引号串反转义 \\" 与 \\\\。"""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        else:
            inner = inner.replace("\\'", "'").replace("\\\\", "\\")
        return inner
    return value


def parse_frontmatter(text: str) -> tuple[dict, str | None]:
    """解析 SKILL.md frontmatter，返回 (字段字典, 错误信息)。

    错误信息为 None 表示解析成功；解析失败时字段字典可能不完整。
    """
    if not text.startswith("---"):
        return {}, "缺少 frontmatter（SKILL.md 必须以 --- 开头）"

    lines = text.splitlines()
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        return {}, "frontmatter 缺少结束分隔符 ---"

    raw = lines[1:end]
    fields: dict = {}
    i = 0
    while i < len(raw):
        line = raw[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if not re.match(r"^[A-Za-z0-9_-]+:", line):
            return {}, f"frontmatter 第 {i + 1} 行格式错误（期望 key: value）：{stripped}"
        key, _, rest = line.partition(":")
        key = key.strip()
        value = rest.strip()

        if value in _BLOCK_INDICATORS:
            block: list[str] = []
            j = i + 1
            while j < len(raw) and (raw[j].startswith((" ", "\t")) or not raw[j].strip()):
                block.append(raw[j].strip())
                j += 1
            if value.startswith(">"):
                fields[key] = " ".join(block)
            else:
                fields[key] = "\n".join(block)
            i = j
            continue

        if value == "" and key == "metadata":
            nested: dict = {}
            j = i + 1
            while j < len(raw) and raw[j].startswith((" ", "\t")):
                inner = raw[j].strip()
                if inner and not inner.startswith("#") and ":" in inner:
                    k2, _, v2 = inner.partition(":")
                    nested[k2.strip()] = _scalar(_strip_inline_comment(v2))
                j += 1
            fields["metadata"] = nested
            i = j
            continue

        if value == "":
            return {}, f"frontmatter 字段 {key} 缺少值"

        fields[key] = _scalar(_strip_inline_comment(value))
        i += 1

    return fields, None


def _format_scalar(value: str) -> str:
    """把标量值写成可安全解析的 YAML 单行（必要时加双引号）。"""
    value = value.strip()
    needs_quotes = (
        any(ch in value for ch in ('"', "#"))
        or ": " in value
        or value.startswith((" ", "-", "?", "&", "*", "{", "[", "|", ">"))
    )
    if needs_quotes:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def write_description(md_path: Path, new_description: str) -> None:
    """把新的 description 写回 SKILL.md frontmatter，保持其余字段不变。"""
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md 缺少 frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise ValueError("frontmatter 缺少结束分隔符")

    desc_idx = next(
        (i for i in range(1, end) if re.match(r"^description:", lines[i])), None
    )
    if desc_idx is None:
        raise ValueError("frontmatter 缺少 description")

    remove_end = desc_idx + 1
    if lines[desc_idx].split(":", 1)[1].strip() in _BLOCK_INDICATORS:
        while remove_end < end and (
            lines[remove_end].startswith((" ", "\t")) or not lines[remove_end].strip()
        ):
            remove_end += 1

    new_lines = (
        lines[:desc_idx]
        + [f"description: {_format_scalar(new_description)}"]
        + lines[remove_end:]
    )
    suffix = "\n" if text.endswith("\n") else ""
    md_path.write_text("\n".join(new_lines) + suffix, encoding="utf-8")
