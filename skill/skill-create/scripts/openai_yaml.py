#!/usr/bin/env python3
"""agents/openai.yaml（Codex/OpenAI UI 适配）的解析、生成与校验。纯标准库。

agents/openai.yaml 是给 Codex/OpenAI 界面读取的产品级配置（技能列表/芯片的
显示名、短描述、默认提示词），由机器读取、不进模型上下文。本模块只覆盖本平台
实际用到的子集：

    interface:
      display_name: "用户可见名称"
      short_description: "UI 短描述（建议 25-64 字符）"
      default_prompt: "默认提示词，必须引用 $skill-name"
    policy:
      allow_implicit_invocation: true
"""

import re
from pathlib import Path

REQUIRED_INTERFACE_FIELDS = ("display_name", "short_description", "default_prompt")
PROMPT_TOKEN = "$skill-name"
MAX_SHORT_DESCRIPTION = 64
ALLOWED_TOP_LEVEL = ("interface", "dependencies", "policy")


def _strip_inline_comment(value: str) -> str:
    """去掉标量行内未被引号包裹的 # 注释。"""
    in_single = in_double = False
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
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        else:
            inner = inner.replace("\\'", "'").replace("\\\\", "\\")
        return inner
    return value


def parse_openai_yaml(text: str) -> tuple[dict, list[str]]:
    """把 openai.yaml 解析为 {区块: {字段: 值}}，返回 (数据, 错误列表)。"""
    data: dict[str, dict[str, str]] = {}
    errors: list[str] = []
    section: str | None = None
    for idx, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if "\t" in line[: len(line) - len(line.lstrip())]:
            errors.append(f"第 {idx} 行：缩进请使用空格（本平台生成器固定 2 空格）")
            continue
        if indent == 0:
            key, _, rest = stripped.partition(":")
            key = key.strip()
            if not rest.strip():
                if key not in ALLOWED_TOP_LEVEL:
                    errors.append(
                        f"第 {idx} 行：未知顶层字段 {key!r}（允许 {ALLOWED_TOP_LEVEL}）"
                    )
                    section = None
                else:
                    section = key
                    data.setdefault(key, {})
            else:
                errors.append(f"第 {idx} 行：顶层字段必须是区块（{key}: 后换行）")
                section = None
            continue
        if section is None:
            errors.append(f"第 {idx} 行：缩进字段缺少所属区块: {stripped}")
            continue
        if ":" not in stripped:
            errors.append(f"第 {idx} 行格式错误（期望 key: value）: {stripped}")
            continue
        key, _, rest = stripped.partition(":")
        data[section][key.strip()] = _scalar(_strip_inline_comment(rest))
    return data, errors


def _pretty_name(name: str) -> str:
    return name.replace("-", " ").strip().title() or name


def prompt_token(skill_name: str) -> str:
    """返回技能适配器应引用的精确 token。"""
    return f"${skill_name}"


def _token_pattern(token: str) -> re.Pattern[str]:
    # ``$demo`` must not match ``$demo-extra`` (or another identifier joined
    # directly to it).  The leading boundary also prevents accepting a token
    # embedded in an identifier such as ``x$demo``.
    return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])")


def contains_prompt_token(prompt: str, skill_name: str) -> bool:
    return bool(_token_pattern(prompt_token(skill_name)).search(prompt))


def replace_prompt_token(prompt: str, source: str, target: str) -> str:
    return _token_pattern(source).sub(target, prompt)


def _short_from_description(description: str, fallback: str) -> str:
    text = description.strip()
    for sep in ("。", "！", "？", ". ", ";", "；"):
        head, _, _ = text.partition(sep)
        if head.strip():
            text = head.strip()
            break
    text = text.rstrip("。！？.!;；")
    if not text:
        text = fallback
    if len(text) > MAX_SHORT_DESCRIPTION:
        text = text[: MAX_SHORT_DESCRIPTION - 1].rstrip() + "…"
    return text


def derive_interface(frontmatter: dict, overrides: dict | None = None) -> dict:
    """从 SKILL.md frontmatter 推导 interface 三字段，空值用缺省值补齐。"""
    overrides = overrides or {}
    name = (frontmatter.get("name") or "").strip()
    description = (frontmatter.get("description") or "").strip()
    return {
        "display_name": (overrides.get("display_name") or "").strip() or _pretty_name(name),
        "short_description": (overrides.get("short_description") or "").strip()
        or _short_from_description(description, f"{_pretty_name(name)} 技能"),
        "default_prompt": (overrides.get("default_prompt") or "").strip()
        or f"使用 {prompt_token(name)} 完成对应任务，先看 SKILL.md 再行动。",
    }


def _escape_yaml(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def render_yaml(interface: dict, *, allow_implicit: bool = True) -> str:
    lines = ["interface:"]
    for key in REQUIRED_INTERFACE_FIELDS:
        lines.append(f'  {key}: "{_escape_yaml(str(interface.get(key, "")).strip())}"')
    lines.append("policy:")
    lines.append(f"  allow_implicit_invocation: {str(bool(allow_implicit)).lower()}")
    return "\n".join(lines) + "\n"


def validate_interface(
    interface: dict,
    *,
    skill_name: str | None = None,
    allow_placeholder: bool = False,
) -> list[str]:
    """校验 interface 字段，返回错误列表。

    ``skill_name`` 为空时保留旧调用方的 ``$skill-name`` 语义；技能目录
    校验和生成器会传入 frontmatter 中的实际 name。
    """
    errors: list[str] = []
    for key in REQUIRED_INTERFACE_FIELDS:
        value = interface.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"interface.{key} 缺失或为空")
    short = interface.get("short_description") or ""
    if isinstance(short, str) and short.strip() and len(short) > MAX_SHORT_DESCRIPTION:
        errors.append(
            f"interface.short_description 过长（{len(short)} > {MAX_SHORT_DESCRIPTION}）"
        )
    prompt = interface.get("default_prompt") or ""
    if isinstance(prompt, str):
        expected = skill_name or PROMPT_TOKEN.removeprefix("$")
        if not contains_prompt_token(prompt, expected):
            if not (
                skill_name
                and allow_placeholder
                and contains_prompt_token(prompt, PROMPT_TOKEN.removeprefix("$"))
            ):
                errors.append(
                    f"interface.default_prompt 必须包含精确 token {prompt_token(expected)!r}"
                )
    return errors


def validate_file(root: Path) -> tuple[list[str], list[str]]:
    """校验技能目录的 agents/openai.yaml，返回 (错误, 警告)。"""
    path = root / "agents" / "openai.yaml"
    if not path.is_file():
        return (
            [
                "缺少 agents/openai.yaml（Codex/OpenAI UI 适配；"
                "运行 scripts/generate_openai_yaml.py 生成）"
            ],
            [],
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ["agents/openai.yaml 不是合法 UTF-8"], []
    data, errors = parse_openai_yaml(text)
    if errors:
        return errors, []
    warnings: list[str] = []
    skill_name: str | None = None
    md = root / "SKILL.md"
    if md.is_file():
        try:
            # Import lazily to keep this parser usable as a standalone module.
            from skillmd import parse_frontmatter

            fields, frontmatter_error = parse_frontmatter(md.read_text(encoding="utf-8"))
            if not frontmatter_error and isinstance(fields.get("name"), str):
                skill_name = fields["name"].strip() or None
        except (OSError, UnicodeDecodeError):
            skill_name = None
    interface = data.get("interface") or {}
    errors = validate_interface(interface, skill_name=skill_name, allow_placeholder=True)
    if skill_name and skill_name != PROMPT_TOKEN.removeprefix("$"):
        prompt = interface.get("default_prompt") or ""
        if isinstance(prompt, str) and contains_prompt_token(prompt, PROMPT_TOKEN.removeprefix("$")):
            warnings.append(
                f"interface.default_prompt 使用旧占位符 {PROMPT_TOKEN!r}；"
                f"请迁移为 {prompt_token(skill_name)!r}"
            )
    return errors, warnings


def update_interface_yaml(text: str, interface: dict) -> str:
    """仅更新 interface 必需标量，保留其余 YAML 原文和合法未知字段。"""
    lines = text.splitlines(keepends=True)
    interface_indices = [
        idx for idx, line in enumerate(lines)
        if line.strip() == "interface:" and not line.startswith(" ")
    ]
    if len(interface_indices) > 1:
        raise ValueError("存在重复 interface 区块，无法保真局部更新")
    interface_idx = interface_indices[0] if interface_indices else None
    newline = "\r\n" if "\r\n" in text else "\n"
    rendered = {
        key: f'  {key}: "{_escape_yaml(str(interface.get(key, "")).strip())}"{newline}'
        for key in REQUIRED_INTERFACE_FIELDS
    }
    if interface_idx is None:
        suffix = "" if not text or text.endswith(("\n", "\r")) else newline
        return text + suffix + "interface:" + newline + "".join(rendered.values())

    section_end = len(lines)
    for idx in range(interface_idx + 1, len(lines)):
        if lines[idx].strip() and not lines[idx].startswith((" ", "\t")):
            section_end = idx
            break
    found: set[str] = set()
    for idx in range(interface_idx + 1, section_end):
        match = re.match(r"^(\s*)([A-Za-z0-9_-]+)\s*:", lines[idx])
        if match and match.group(2) in REQUIRED_INTERFACE_FIELDS:
            if match.group(2) in found:
                raise ValueError(f"interface.{match.group(2)} 重复，无法保真局部更新")
            found.add(match.group(2))
            ending = ""
            if lines[idx].endswith("\r\n"):
                ending = "\r\n"
            elif lines[idx].endswith(("\n", "\r")):
                ending = lines[idx][-1]
            lines[idx] = f'{match.group(1)}{match.group(2)}: "{_escape_yaml(str(interface[match.group(2)]).strip())}"{ending}'
    missing = [key for key in REQUIRED_INTERFACE_FIELDS if key not in found]
    if missing:
        lines[section_end:section_end] = [rendered[key] for key in missing]
    return "".join(lines)
