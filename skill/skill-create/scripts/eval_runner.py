#!/usr/bin/env python3
"""运行技能评估：为每个测试用例执行带技能/基线配置，产出结构化运行目录。

用法示例：
    python scripts/eval_runner.py ../my-skill --iteration 1 \
        --executor "codex exec --json" --executor-mode arg
    python scripts/eval_runner.py ../my-skill --iteration 1 \
        --executor "claude -p" --executor-mode stdin

约定：
- 评估记录默认在 skill/evaluations/<skill>/（skill 根下的独立子目录，不与技能混放）
- 结构：skill/evaluations/<skill>/iteration-N/trace.jsonl（唯一数据源）
    + eval-<id>_<name>/{with_skill,without_skill}/{outputs, inputs}/（产物与输入文件）
- evals/ 测试用例属于技能本身；evaluations/ 运行记录可随时重跑再生成
- 同一迭代重复运行会覆盖；新迭代用更大的 --iteration
"""

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from executor import RunResult, add_backend_args, resolve_backend
from skill_manifest import content_manifest, manifest_digest
from trace import (
    TokenBudget, TraceLogger, add_run_limit_args, load_events,
    run_index as trace_run_index, validate_run_limits,
)
from validate_evals import DIFFICULTIES, FIVE_LEVEL_SUITE, input_discovery_paths, validate_evals_json


REFERENCE_ROOTS = frozenset(("references", "assets", "agents"))
RUNTIME_ROOTS = ("scripts", "references", "assets", "agents")
MAX_INJECTION_CHARS = 48_000
DISCOVERY_WORKSPACE = "input-workspace"
DISCOVERY_CHANGES = "_input_workspace_changes"


@dataclass
class PreparedRun:
    """一次运行的完整前置准备结果。

    ``materialize=False`` 只校验并生成 prompt/manifest 的内存表示，不创建
    运行目录；native 调用方可以据此复用与 CLI/API 相同的输入契约。
    """

    run_dir: Path
    outputs_dir: Path
    inputs_dir: Path
    prompt: str
    manifest: dict
    staged: Path | None = None

    @property
    def execution_cwd(self) -> Path:
        discovery = self.manifest.get("input_discovery")
        return self.run_dir / discovery["execution_root"] if discovery else self.run_dir


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _material_entry(path: str, role: str, source: Path, provided_via: str) -> dict:
    return {
        "path": path,
        "role": role,
        "sha256": _sha256(source),
        "provided_via": provided_via,
        "actual_read": "unknown",
    }


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _copy_input_files(skill_path: Path, item: dict, inputs_dir: Path) -> list[dict]:
    entries: list[dict] = []
    root = skill_path.resolve()
    for value in item.get("files", []):
        relative = Path(value)
        if relative.is_absolute() or any(part == ".." for part in relative.parts):
            raise ValueError(f"输入文件路径越界或不是相对路径: {value}")
        source = skill_path / relative
        if not source.is_file() or _contains_symlink(source, root):
            raise ValueError(f"输入文件不存在或不是普通文件: {value}")
        destination = inputs_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        entries.append(_material_entry(
            destination.relative_to(inputs_dir.parent).as_posix(),
            "input", source, "copy",
        ))
    return entries


def _runtime_entries(
    skill_path: Path,
    staged: Path | None,
    provided_via: str,
    exclude: set[str] | None = None,
) -> list[dict]:
    entries: list[dict] = []
    if staged is not None:
        for path in sorted(staged.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and "evals" not in path.parts:
                entries.append(_material_entry(
                    path.relative_to(staged.parent).as_posix(), "skill_material", path, provided_via
                ))
        return entries
    for root_name in RUNTIME_ROOTS:
        source_root = skill_path / root_name
        if not source_root.is_dir() or source_root.is_symlink():
            continue
        for path in sorted(source_root.rglob("*")):
            if (
                path.is_file()
                and not _contains_symlink(path, skill_path)
                and "__pycache__" not in path.parts
                and "evals" not in path.parts
            ):
                relative = path.relative_to(skill_path).as_posix()
                if exclude and relative in exclude:
                    continue
                entries.append(_material_entry(
                    relative, "runtime", path, provided_via
                ))
    return entries


def _reference_entries(skill_path: Path, item: dict) -> list[dict]:
    entries: list[dict] = []
    for value in item.get("reference_files", []):
        source = skill_path / Path(value)
        entries.append(_material_entry(Path(value).as_posix(), "reference", source, "prompt"))
    return entries


def sanitize(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in name)
    return cleaned.strip("-").strip("_") or "eval"


def eval_dir_name(item: dict) -> str:
    base = f"eval-{item['id']}"
    name = item.get("name")
    return f"{base}_{sanitize(name)}" if name else base


def load_eval_bank(skill_path: Path) -> tuple[list[dict], bool]:
    evals_path = skill_path / "evals" / "evals.json"
    errors, warnings = validate_evals_json(evals_path, skill_name=skill_path.name)
    for item in warnings:
        print(f"警告: {item}")
    if errors:
        print("evals 校验失败:")
        for item in errors:
            print(f"  - {item}")
        sys.exit(1)
    data = json.loads(evals_path.read_text(encoding="utf-8"))
    default_skill_type = data.get("skill_type", "generic")
    default_purpose = data.get("purpose", "")
    items = data["evals"]
    for item in items:
        item.setdefault("skill_type", default_skill_type)
        item.setdefault("purpose", default_purpose)
    five_level = data.get("suite") == FIVE_LEVEL_SUITE
    if five_level:
        items.sort(key=lambda item: item["difficulty"])
    return items, five_level


def read_text_strict(path: Path, label: str) -> str:
    """读取 API 注入文本；坏编码必须暴露为前置错误。"""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{label} 不是可读取的 UTF-8 文本") from exc


def build_prompt(
    skill_path: Path, item: dict, config: str, outputs_dir: Path, inputs_dir: Path,
    backend_kind: str = "cli",
    skill_materials_dir: Path | None = None,
) -> str:
    lines = []
    injected_chars = 0
    preconditions = item.get("preconditions", [])
    if preconditions:
        lines.append("双方配置共同遵守以下执行前置条件：")
        lines.extend(f"- {condition}" for condition in preconditions)
    if config == "with_skill":
        skill_md = skill_path / "SKILL.md"
        if skill_md.exists():
            if backend_kind == "api":
                skill_content = read_text_strict(skill_md, "SKILL.md")
                injected_chars = len(skill_content)
                if injected_chars > MAX_INJECTION_CHARS:
                    raise ValueError(
                        f"SKILL.md、输入文件和选定材料总内容超过预算 {MAX_INJECTION_CHARS} 字符"
                    )
                lines.append("以下是已加载技能的 SKILL.md 内容，作为你完成任务的依据：")
                lines.append("```markdown")
                lines.append(skill_content)
                lines.append("```")
                references = item.get("reference_files")
                if references:
                    refs = collect_reference_materials(
                        skill_path,
                        reference_files=references,
                        max_total_chars=MAX_INJECTION_CHARS - injected_chars,
                    )
                    lines.append("以下是本任务显式指定的技能材料；只把它们作为参考，不当作交付物：")
                    for rel, content in refs:
                        lines.append(f"### {rel}")
                        lines.append("```")
                        lines.append(content)
                        lines.append("```")
                        injected_chars += len(content)
                else:
                    paths = list_resource_paths(skill_path)
                    lines.append(
                        "技能可用资源路径目录（API 执行器不能动态读取这些路径；需要内容时应在用例中用 "
                        "reference_files 显式提供）："
                    )
                    lines.extend(f"- {path}" for path in paths) if paths else lines.append("- （无）")
            else:
                material_path = skill_materials_dir or Path("skill_materials")
                lines.append(f"你已加载技能材料副本：{material_path}")
                lines.append("请从该副本读取并遵循 SKILL.md；副本包含运行时技能材料，不含开发期 evals。")
            lines.append(
                "注意：本次执行所加载的 skill-create 自身 SKILL.md 及其技能材料是内部材料，"
                "不是你要交付的产物。"
            )
            lines.append(
                "你的产物只能是用户任务要求的交付物（页面/代码/报告/数据/结果等）；"
                "不要把执行评估所加载的 skill-create 自身 SKILL.md、references/、assets/、"
                "evals/ 等内部材料原样当作产物输出；用户明确要求创建或修改的目标技能文件"
                "属于合法交付物。"
            )
        else:
            raise ValueError("技能材料缺少 SKILL.md")
    lines.append(f"任务：{item['prompt']}")
    files = item.get("files", [])
    discovery = input_discovery_paths(item)
    if discovery is not None:
        if backend_kind != "cli":
            raise ValueError("API 执行器无法从入口自主查阅文件（input_discovery），需 CLI 或 native")
        root, entrypoints = discovery
        lines.append(f"允许的输入工作区根（执行时的当前目录）：{inputs_dir / root}")
        lines.append("从以下入口文件开始，按任务需要查阅该工作区中的材料：")
        lines.extend(f"- {entry.as_posix()}" for entry in entrypoints)
    elif files:
        if backend_kind == "cli":
            lines.append("输入文件：" + ", ".join(str(inputs_dir / Path(f)) for f in files))
        else:
            lines.append("输入文件内容（请基于以下内容完成任务）：")
            for f in files:
                relative = Path(f)
                src = skill_path / relative
                if (
                    relative.is_absolute()
                    or any(part == ".." for part in relative.parts)
                    or not src.is_file()
                    or _contains_symlink(src, skill_path)
                ):
                    raise ValueError(f"输入文件不存在、越界或不是普通文件: {f}")
                content = read_text_strict(src, f)
                if backend_kind == "api":
                    injected_chars += len(content)
                    if injected_chars > MAX_INJECTION_CHARS:
                        raise ValueError(
                            f"SKILL.md、输入文件和选定材料总内容超过预算 {MAX_INJECTION_CHARS} 字符"
                        )
                lines.append(f"### {relative}")
                lines.append("```")
                lines.append(content)
                lines.append("```")
    if backend_kind == "cli":
        lines.append(f"请把最终产出（用户关心的文件/结果）保存到：{outputs_dir}")
        if discovery is not None:
            lines.append(
                "如任务要求就地编辑，请在当前工作区的可写副本上编辑；运行器会收集副本改动。"
                f"产出目录中的 {DISCOVERY_CHANGES} 由运行器保留。"
            )
        lines.append("完成后简要报告你做了什么。")
    else:
        lines.append("你没有文件写入能力。请在回复中按以下格式输出所有产物文件，供自动落盘：")
        lines.append("每个文件以一行 `### <相对路径>` 开头，紧跟一个 ``` 围栏代码块，例如：")
        lines.append("### report.md")
        lines.append("```markdown")
        lines.append("（用户任务要求的结果内容）")
        lines.append("```")
        lines.append("不要输出计划、过程说明或总结性文字；只输出文件块。")
        lines.append("若任务本身不需要文件产物，再直接输出结果文本。")
        lines.append("不要把本提示中给出的技能指令文件（SKILL.md）或输入文件原样回显；只输出与任务相关的产物。")
    return "\n".join(lines)


def collect_reference_materials(
    skill_path: Path,
    subdirs: tuple[str, ...] = ("references", "assets"),
    suffixes: tuple[str, ...] | None = None,
    max_total_chars: int = 24_000,
    max_file_chars: int | None = None,
    reference_files: list[str] | None = None,
) -> list[tuple[str, str]]:
    """读取用例显式列出的 API 材料；默认不收集任何目录。

    `subdirs` / `suffixes` 保留作旧调用的兼容参数，但不会恢复目录自动注入。
    材料整体读取，超过预算或路径不安全时抛出 ValueError，绝不静默截断。
    """
    materials: list[tuple[str, str]] = []
    if reference_files is None:
        return materials
    if not isinstance(reference_files, list):
        raise ValueError("reference_files 必须是相对路径字符串数组")
    root = skill_path.resolve()
    total = 0
    for relative in reference_files:
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("reference_files 中的路径必须是非空字符串")
        rel_path = Path(relative)
        if rel_path.is_absolute() or any(part == ".." for part in rel_path.parts):
            raise ValueError(f"reference_files 路径越界或不是相对路径: {relative}")
        if not rel_path.parts or rel_path.parts[0].lower() not in REFERENCE_ROOTS:
            raise ValueError(
                f"reference_files 只允许 references/assets/agents 下的文件: {relative}"
            )
        path = skill_path / rel_path
        resolved = path.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"reference_files 路径越界: {relative}") from exc
        if _contains_symlink(path, root) or not path.is_file():
            raise ValueError(f"reference_files 文件不存在或不是普通文件: {relative}")
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"reference_files 无法完整读取: {relative}") from exc
        if max_file_chars is not None and len(content) > max_file_chars:
            raise ValueError(f"reference_files 单文件超过预算: {relative}")
        if total + len(content) > max_total_chars:
            raise ValueError(
                f"reference_files 总内容超过预算 {max_total_chars} 字符（处理到 {relative}）"
            )
        materials.append((str(rel_path), content))
        total += len(content)
    return materials


def list_resource_paths(
    skill_path: Path, *, max_paths: int = 40, max_chars: int = 4_000
) -> list[str]:
    """列出可用运行资源路径，不读取内容，也不跟随链接。"""
    paths: list[str] = []
    for root_name in RUNTIME_ROOTS:
        directory = skill_path / root_name
        if not directory.is_dir() or directory.is_symlink():
            continue
        for path in sorted(directory.rglob("*")):
            if (
                path.is_file()
                and not _contains_symlink(path, skill_path)
                and "__pycache__" not in path.parts
                and "evals" not in path.parts
            ):
                paths.append(str(path.relative_to(skill_path)))
    shown: list[str] = []
    used = 0
    for path in paths:
        if len(shown) >= max_paths or used + len(path) + 2 > max_chars:
            break
        shown.append(path)
        used += len(path) + 2
    omitted = len(paths) - len(shown)
    if omitted:
        shown.append(f"（省略 {omitted} 条资源路径；请用 reference_files 显式选取内容）")
    return shown


def _contains_symlink(path: Path, root: Path) -> bool:
    """检查 path 从 root 到自身的每一层，避免通过嵌套链接带入资源。"""
    path = path.absolute()
    root = root.absolute()
    try:
        relative = path.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or _is_junction(current):
            return True
    return False


def stage_skill_materials(skill_path: Path, run_dir: Path, *, directory_name: str = "skill_materials") -> Path:
    """为 CLI with_skill 运行建立最小技能副本，不带 evals、缓存或链接。"""
    run_dir = run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    staged = run_dir / directory_name
    _remove_staged_tree(staged, run_dir)
    staged.mkdir(parents=True, exist_ok=True)
    skill_md = skill_path / "SKILL.md"
    shutil.copy2(skill_md, staged / "SKILL.md")
    for root_name in RUNTIME_ROOTS:
        source_root = skill_path / root_name
        if not source_root.is_dir() or source_root.is_symlink():
            continue
        for source in sorted(source_root.rglob("*")):
            if (
                not source.is_file()
                or _contains_symlink(source, skill_path)
                or "__pycache__" in source.parts
                or "evals" in source.parts
            ):
                continue
            relative = source.relative_to(skill_path)
            destination = staged / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    return staged


def _remove_staged_tree(staged: Path, run_dir: Path) -> None:
    """删除旧 staging，先确认解析目标仍在当前 run 目录内。

    Windows junction 不是所有 Python 版本都会由 ``is_symlink`` 标出；链接或
    junction 只能移除链接本身，不能把它解析后递归删除，避免误删 run 目录外的
    用户文件。普通目录才交给 ``rmtree``，其目标也必须位于 run 目录内。
    """
    if not (staged.exists() or staged.is_symlink() or _is_junction(staged)):
        return
    run_root = run_dir.resolve()
    resolved = staged.resolve(strict=False)
    try:
        resolved.relative_to(run_root)
    except ValueError as exc:
        raise ValueError(f"staging 目标越界，拒绝递归清理: {staged}") from exc
    if staged.is_symlink() or _is_junction(staged):
        staged.unlink()
    else:
        shutil.rmtree(staged)


def _is_junction(path: Path) -> bool:
    """兼容支持 Path.is_junction 的 Python 版本。"""
    checker = getattr(path, "is_junction", None)
    return bool(checker and checker())


def prepare_run(
    skill_path: Path,
    item: dict,
    config: str,
    run_dir: Path,
    backend_kind: str = "cli",
    *,
    materialize: bool = True,
    fresh_execution: bool = False,
) -> PreparedRun:
    """统一执行前检查与材料准备，供 CLI、API 及 native 调用方复用。

    ``materialize=False`` 只做完整预检，不创建任何目录或文件；这也是
    ``--dry-run`` 的实现路径。``materialize=True`` 会准备输入、副本、prompt
    和 ``material-manifest.json``，但不会解析后端或调用模型。
    """
    if backend_kind not in ("cli", "api"):
        raise ValueError(f"不支持的执行器后端: {backend_kind}")
    if config not in ("with_skill", "without_skill"):
        raise ValueError(f"未知运行配置: {config}")
    if not (skill_path / "SKILL.md").is_file():
        raise ValueError("技能材料缺少 SKILL.md")
    discovery = input_discovery_paths(item)
    if discovery is not None and backend_kind == "api":
        raise ValueError("API 执行器无法从入口自主查阅文件（input_discovery），需 CLI 或 native")
    if backend_kind == "api" and item.get("requires_tools") is True:
        raise ValueError("API 执行器无法满足 requires_tools=true 的用例，未调用模型/API")

    run_dir = Path(run_dir).resolve()
    outputs_dir = run_dir / "outputs"
    inputs_dir = run_dir / "inputs"
    intended_staged = run_dir / "skill_materials"
    execution_inputs_dir = inputs_dir
    discovery_fields = {}
    if discovery is not None:
        root, entrypoints = discovery
        execution_inputs_dir = run_dir / DISCOVERY_WORKSPACE
        discovery_fields = {"input_discovery": {
            "root": (Path("inputs") / root).as_posix(),
            "execution_root": (Path(DISCOVERY_WORKSPACE) / root).as_posix(),
            "entrypoints": [path.as_posix() for path in entrypoints],
        }}

    # 无论后端类型，都检查 files/reference_files 的完整路径契约；API 的
    # prompt 构建还会严格读取内容并检查注入预算。
    _validate_input_files(skill_path, item)
    _validate_reference_files(skill_path, item)
    references = item.get("reference_files", [])
    if references and backend_kind == "api":
        collect_reference_materials(
            skill_path,
            reference_files=references,
            max_total_chars=MAX_INJECTION_CHARS,
        )

    staged = None
    if config == "with_skill" and backend_kind == "cli":
        staged = intended_staged
    prompt = build_prompt(
        skill_path,
        item,
        config,
        outputs_dir,
        execution_inputs_dir,
        backend_kind,
        staged,
    )

    # Only after every input/path/prompt check succeeds do we create files.
    if materialize:
        if discovery is not None or fresh_execution:
            # A rerun owns these generated directories. Old files are not evidence for it.
            _remove_staged_tree(inputs_dir, run_dir)
            _remove_staged_tree(outputs_dir, run_dir)
        if discovery is not None:
            _remove_staged_tree(execution_inputs_dir, run_dir)
        _copy_input_files(skill_path, item, inputs_dir)
        if discovery is not None:
            shutil.copytree(inputs_dir, execution_inputs_dir)
        if config == "with_skill" and backend_kind == "cli":
            staged = stage_skill_materials(skill_path, run_dir)
        elif config == "with_skill" and backend_kind == "api":
            # API 执行只把 SKILL.md 注入 prompt；这份副本仅供评分冻结，
            # 不向执行器宣称它具有动态读盘能力。
            run_dir.mkdir(parents=True, exist_ok=True)
            staged = intended_staged
            staged.mkdir(parents=True, exist_ok=True)
            shutil.copy2(skill_path / "SKILL.md", staged / "SKILL.md")

    # The manifest describes the offered material, not what an external agent
    # actually opened. Keep actual_read explicit and unknown by design.
    if materialize:
        input_entries = []
        for value in item.get("files", []):
            target = inputs_dir / Path(value)
            input_entries.append(_material_entry(
                target.relative_to(run_dir).as_posix(),
                "input",
                target,
                "copy+prompt" if backend_kind == "api" else "copy",
            ))
        skill_entry = []
        if config == "with_skill" and backend_kind == "cli":
            runtime_entries = _runtime_entries(skill_path, staged, "copy")
            skill_sha = _sha256(skill_path / "SKILL.md")
        elif config == "with_skill" and backend_kind == "api":
            skill_entry = [_material_entry("SKILL.md", "skill", skill_path / "SKILL.md", "prompt")]
            frozen_entry = [_material_entry(
                "skill_materials/SKILL.md",
                "skill_frozen",
                staged / "SKILL.md",
                "frozen_for_grading",
            )]
            runtime_entries = (
                skill_entry
                + frozen_entry
                + _reference_entries(skill_path, item)
                + _runtime_entries(
                    skill_path,
                    None,
                    "catalog",
                    {Path(value).as_posix() for value in item.get("reference_files", [])},
                )
            )
            skill_sha = _sha256(skill_path / "SKILL.md")
        else:
            runtime_entries = []
            skill_sha = None
        materials = input_entries + runtime_entries
        manifest = {
            "schema_version": 1,
            "prepared_at": datetime.now(timezone.utc).isoformat(),
            "skill_name": skill_path.name,
            "eval_id": item.get("id"),
            "config": config,
            "backend_kind": backend_kind,
            "skill_sha256": skill_sha,
            "actual_read": "unknown",
            "materials": materials,
            "inputs": input_entries,
            "runtime": runtime_entries,
            **discovery_fields,
        }
        outputs_dir.mkdir(parents=True, exist_ok=True)
        inputs_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        _write_json(run_dir / "material-manifest.json", manifest)
        grader_fields = {
            key: item[key]
            for key in (
                "id", "name", "prompt", "expected_output", "files", "expectations",
                "preconditions", "requires_tools", "quality_criteria", "skill_type", "purpose",
                "input_discovery",
            )
            if key in item
        }
        if "expected_output" in grader_fields:
            grader_fields.setdefault("expectations", [grader_fields["expected_output"]])
        grader_fields["skill_name"] = skill_path.name
        grader_fields["config"] = config
        _write_json(run_dir / "grader-input.json", grader_fields)
    else:
        if config == "with_skill" and backend_kind == "api":
            runtime_entries = (
                [_material_entry("SKILL.md", "skill", skill_path / "SKILL.md", "prompt")]
                + _reference_entries(skill_path, item)
                + _runtime_entries(
                    skill_path,
                    None,
                    "catalog",
                    {Path(value).as_posix() for value in item.get("reference_files", [])},
                )
            )
            skill_sha = _sha256(skill_path / "SKILL.md")
        elif config == "with_skill" and backend_kind == "cli":
            runtime_entries = _runtime_entries(skill_path, None, "copy")
            skill_sha = _sha256(skill_path / "SKILL.md")
        else:
            runtime_entries = []
            skill_sha = None
        input_entries = [
            _material_entry((Path("inputs") / value).as_posix(), "input", skill_path / value, "copy")
            for value in item.get("files", [])
        ]
        manifest = {
            "schema_version": 1,
            "prepared_at": None,
            "skill_name": skill_path.name,
            "eval_id": item.get("id"),
            "config": config,
            "backend_kind": backend_kind,
            "skill_sha256": skill_sha,
            "actual_read": "unknown",
            "materials": input_entries + runtime_entries,
            "inputs": input_entries,
            "runtime": runtime_entries,
            **discovery_fields,
        }
    return PreparedRun(run_dir, outputs_dir, inputs_dir, prompt, manifest, staged)


def _validate_input_files(skill_path: Path, item: dict) -> None:
    root = skill_path.resolve()
    for value in item.get("files", []):
        relative = Path(value)
        if relative.is_absolute() or any(part == ".." for part in relative.parts):
            raise ValueError(f"输入文件路径越界或不是相对路径: {value}")
        source = skill_path / relative
        if not source.is_file() or _contains_symlink(source, root):
            raise ValueError(f"输入文件不存在或不是普通文件: {value}")


def _validate_reference_files(skill_path: Path, item: dict) -> None:
    root = skill_path.resolve()
    references = item.get("reference_files", [])
    if not isinstance(references, list):
        raise ValueError("reference_files 必须是相对路径字符串数组")
    for value in references:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("reference_files 中的路径必须是非空字符串")
        relative = Path(value)
        if (
            relative.is_absolute()
            or any(part == ".." for part in relative.parts)
            or not relative.parts
            or relative.parts[0].lower() not in REFERENCE_ROOTS
        ):
            raise ValueError(f"reference_files 路径越界或不是允许的资源路径: {value}")
        source = skill_path / relative
        if not source.is_file() or _contains_symlink(source, root):
            raise ValueError(f"reference_files 文件不存在或不是普通文件: {value}")


def run_one(
    skill_path: Path,
    item: dict,
    config: str,
    run_dir: Path,
    backend,
    timeout_s: int,
) -> tuple[RunResult, str, list[str]]:
    prepared = prepare_run(
        skill_path, item, config, run_dir, backend.kind, materialize=True, fresh_execution=True
    )
    result = backend.run(prepared.prompt, cwd=prepared.execution_cwd, timeout_s=timeout_s)
    if "input_discovery" in prepared.manifest:
        _capture_discovery_changes(prepared)
    files_created = [
        path.relative_to(prepared.outputs_dir).as_posix()
        for path in sorted(prepared.outputs_dir.rglob("*"))
        if path.is_file()
    ]
    return result, prepared.prompt, files_created


def _capture_discovery_changes(prepared: PreparedRun) -> None:
    """Index input edits without changing the frozen originals used for grading."""
    discovery = prepared.manifest["input_discovery"]
    original_root = Path(discovery["root"])
    before = {
        Path(entry["path"]).relative_to(original_root): entry["sha256"]
        for entry in prepared.manifest["inputs"]
    }
    working = prepared.execution_cwd
    after = {}
    if working.is_dir() and not _contains_symlink(working, prepared.run_dir):
        for path in sorted(working.rglob("*")):
            if path.is_file() and not _contains_symlink(path, working):
                relative = path.relative_to(working)
                if relative not in before and relative.parent.name == "__pycache__" and relative.suffix == ".pyc":
                    continue
                after[relative] = _sha256(path)

    changes = []
    output = prepared.outputs_dir / DISCOVERY_CHANGES
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        artifact = None
        if new is not None:
            destination = output / "files" / path
            if _contains_symlink(destination, prepared.run_dir):
                raise ValueError(f"采集输入改动的路径不允许为链接: {destination}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(working / path, destination)
            artifact = destination.relative_to(prepared.outputs_dir).as_posix()
        changes.append({
            "path": path.as_posix(), "before_sha256": old, "after_sha256": new, "artifact": artifact,
        })
    if changes:
        if _contains_symlink(output / "changes.json", prepared.run_dir):
            raise ValueError(f"采集输入改动的路径不允许为链接: {output}")
        output.mkdir(parents=True, exist_ok=True)
        _write_json(output / "changes.json", {"changes": changes})


def _discovery_run_fields(prepared: PreparedRun, timeout_s: int) -> dict:
    manifest = prepared.manifest
    if "input_discovery" not in manifest:
        return {}
    hashes = {f"{entry['role']}/{entry['path']}": entry["sha256"] for entry in manifest["materials"]}
    if manifest["skill_sha256"] is not None:
        hashes["skill/SKILL.md"] = manifest["skill_sha256"]
    return {
        "input_discovery": manifest["input_discovery"],
        "input_discovery_identity": manifest_digest(hashes),
        "input_discovery_timeout_s": timeout_s,
    }


def discovery_evidence_digest(run_dir: Path) -> str | None:
    """Identify the prepared run and the exact inputs and outputs available for grading."""
    files = {}
    try:
        for name in ("material-manifest.json", "grader-input.json", "prompt.txt"):
            path = run_dir / name
            if _contains_symlink(path, run_dir):
                return None
            files[name] = _sha256(path)
        for name in ("inputs", "outputs"):
            folder = run_dir / name
            if _contains_symlink(folder, run_dir) or not folder.is_dir():
                return None
            for path in folder.rglob("*"):
                if _contains_symlink(path, run_dir):
                    return None
                if path.is_file():
                    files[path.relative_to(run_dir).as_posix()] = _sha256(path)
        manifest = json.loads((run_dir / "material-manifest.json").read_text(encoding="utf-8"))
        if any(files.get(entry["path"]) != entry["sha256"] for entry in manifest["inputs"]):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return manifest_digest(files)


def _ordinary_resume_identity(prepared: PreparedRun, item: dict, backend_meta: dict, timeout_s: int) -> str:
    inputs = [prepared.prompt, prepared.manifest, item, backend_meta, timeout_s]
    return hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _ordinary_resume_evidence(run_dir: Path, config: str) -> str | None:
    delivery = discovery_evidence_digest(run_dir)
    if delivery is None:
        return None
    files = {"delivery": delivery}
    if config == "with_skill":
        try:
            files["skill"] = content_manifest(run_dir / "skill_materials", "runtime")["digest"]
        except (OSError, ValueError):
            return None
    return manifest_digest(files)


def main() -> None:
    parser = argparse.ArgumentParser(description="运行技能评估（带技能/基线对比）")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument("--workspace", help="工作区目录（默认 <技能目录父级>/<技能名>-workspace）")
    parser.add_argument("--iteration", type=int, default=1, help="迭代号（默认 1）")
    parser.add_argument("--configs", default="with_skill,without_skill", help="逗号分隔的配置")
    add_backend_args(parser)
    parser.add_argument("--timeout", type=int, default=600, help="单次运行超时秒数")
    parser.add_argument("--skip-existing", action="store_true", help="已有时序记录的运行目录跳过")
    add_run_limit_args(parser)
    parser.add_argument("--dry-run", action="store_true", help="只列出计划，不实际执行")
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="只完成完整预检并写入 prompt.txt、输入/技能副本和 material-manifest.json，不调用模型",
    )
    parser.add_argument("--step", action="store_true", help="每跑完一条暂停，询问是否继续（交互干预点）")
    parser.add_argument(
        "--only",
        help="只运行指定 eval id（逗号分隔，如 4,12,13）；用于定点回归",
    )
    parser.add_argument("--difficulty", action="append", choices=DIFFICULTIES,
                        help="按难度选主用例，可重复。未指定时读取套件全量")
    parser.add_argument("--list", action="store_true", help="列出所选用例和难度")
    args = parser.parse_args()
    validate_run_limits(parser, args)
    if args.timeout <= 0:
        parser.error("--timeout 必须为正整数")
    if args.backend == "api" and args.max_tokens <= 0:
        parser.error("--max-tokens 必须为正整数")

    skill_path = Path(args.skill_path)
    if not (skill_path / "SKILL.md").exists():
        print(f"错误: {skill_path} 不是技能目录（缺少 SKILL.md）")
        sys.exit(1)

    items, five_level = load_eval_bank(skill_path)
    if args.only:
        try:
            wanted = {int(part) for part in args.only.split(",") if part.strip()}
        except ValueError:
            parser.error("--only 需要以逗号分隔的整数 ID")
        missing = wanted - {item["id"] for item in items}
        if five_level and missing:
            parser.error(f"--only 包含当前题库没有的 ID {sorted(missing)}")
        items = [item for item in items if item.get("id") in wanted]
    if args.difficulty:
        if not five_level:
            parser.error("--difficulty 适用于 suite 为 a-e 的主用例")
        items = [item for item in items if item["difficulty"] in args.difficulty]
    if not items:
        parser.error("没有用例符合本次筛选")
    if args.list:
        for item in items:
            level = item["difficulty"] if five_level else "legacy"
            print(f"{level}  #{item['id']}  {item.get('name') or item['prompt'].splitlines()[0]}")
        return
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    if not configs:
        print("错误: --configs 为空")
        sys.exit(1)

    workspace = (
        Path(args.workspace)
        if args.workspace
        else skill_path.parent / "evaluations" / skill_path.name
    )
    iteration_dir = workspace / f"iteration-{args.iteration}"
    trace_path = iteration_dir / "trace.jsonl"
    existing_runs = (
        trace_run_index(load_events(trace_path)) if args.skip_existing and trace_path.exists() else {}
    )
    total_runs = len(items) * len(configs)

    # 批量预检必须发生在 resolve_backend 之前：dry-run/prepare-only 不读取
    # executor 或 API key，且任何一项失败都不会先执行前面的用例。
    try:
        planned: list[tuple[dict, str, PreparedRun]] = []
        for item in items:
            for config in configs:
                planned.append((
                    item,
                    config,
                    prepare_run(
                        skill_path,
                        item,
                        config,
                        iteration_dir / eval_dir_name(item) / config,
                        args.backend,
                        materialize=False,
                    ),
                ))
    except ValueError as exc:
        print(f"错误: 评估输入契约无效，未调用模型/API：{exc}")
        unsupported = "requires_tools" in str(exc) or "input_discovery" in str(exc)
        sys.exit(2 if args.backend == "api" and unsupported else 1)

    print(f"技能: {skill_path.name}  |  测试用例: {len(items)}  |  配置: {configs}")
    print(f"工作区: {iteration_dir}")
    print(f"执行器后端: {args.backend}")
    if args.stop_after_tokens is not None:
        print(f"累计用量停止阈值: {args.stop_after_tokens} tokens（调用后判断，缺用量即停止后续）")
    if args.max_runs:
        print(f"运行上限: {args.max_runs} 次")
    print(f"计划运行: {total_runs} 次")
    print()

    if args.dry_run:
        print("[dry-run] 只列出计划，不实际执行：")
        for item, config, _ in planned:
            print(f"  - eval-{item['id']} [{config}]")
        print("\n[dry-run] 结束，未消耗任何调用。")
        return

    if args.prepare_only:
        for item, config, _ in planned:
            prepared = prepare_run(
                skill_path,
                item,
                config,
                iteration_dir / eval_dir_name(item) / config,
                args.backend,
                materialize=True,
            )
            print(f"[已准备] eval-{item['id']} [{config}] -> {prepared.run_dir}")
        print(f"\n准备完成: {total_runs} 个运行目录；未调用模型/API，未写入 trace.jsonl。")
        return

    backend = resolve_backend(args)
    backend_meta = backend.metadata()
    ordinary = {}
    for item, config, preflight in planned:
        if not preflight.manifest.get("input_discovery"):
            key = item["id"], config
            identity = _ordinary_resume_identity(preflight, item, backend_meta, args.timeout)
            ordinary[key] = identity
            existing = existing_runs.get(key)
            if existing and (
                existing.get("status") != "ok" or existing.get("run_identity") != identity
                or not existing.get("run_evidence")
                or existing["run_evidence"] != _ordinary_resume_evidence(preflight.run_dir, config)
            ):
                parser.error(f"用例 {item['id']} [{config}] 的旧记录与当前运行不一致；用新的 --iteration 复测")

    iteration_dir.mkdir(parents=True, exist_ok=True)
    trace = TraceLogger(trace_path)
    budget = TokenBudget(args.stop_after_tokens)

    rows = []
    run_index = 0
    stopped_reason = None
    for item, config, preflight in planned:
        run_dir = iteration_dir / eval_dir_name(item) / config
        discovery_fields = _discovery_run_fields(preflight, args.timeout)
        existing = existing_runs.get((item["id"], config))
        if existing and existing.get("input_discovery") == discovery_fields.get("input_discovery"):
            if not discovery_fields or (
                all(existing.get(key) == value for key, value in discovery_fields.items())
                and existing.get("prompt") == preflight.prompt
                and existing.get("backend_meta") == backend_meta
                and existing.get("discovery_evidence_digest")
                and existing["discovery_evidence_digest"] == discovery_evidence_digest(run_dir)
            ):
                print(f"[跳过] {run_dir.relative_to(workspace)}（已存在）")
                trace.log("run_skip", eval_id=item["id"], config=config, reason="already_exists")
                continue
        if budget.stopped:
            stopped_reason = budget.reason()
            break
        if args.max_runs and run_index >= args.max_runs:
            stopped_reason = f"运行次数达到上限（{args.max_runs}）"
            break
        run_dir.mkdir(parents=True, exist_ok=True)
        run_index += 1
        print(f"[{run_index}/{total_runs}] eval-{item['id']} [{config}] ...", end="", flush=True)
        trace.log(
            "run_start",
            skill_name=skill_path.name,
            eval_id=item["id"],
            eval_name=item.get("name"),
            config=config,
            skill_type=item.get("skill_type", "generic"),
            backend=backend.kind,
            backend_meta=backend_meta,
            prompt=item["prompt"],
            **(discovery_fields or {"run_identity": ordinary[item["id"], config]}),
        )
        result, prompt, files_created = run_one(
            skill_path, item, config, run_dir, backend, args.timeout
        )
        rows.append((run_dir, config, result))
        budget.consume(result.tokens)
        status = (
            "ok"
            if result.exit_code == 0
            else ("timeout" if result.exit_code == 124 else "error")
        )
        print(f" [{status.upper()}] exit={result.exit_code} {result.duration_ms}ms tokens={result.tokens}")
        if discovery_fields:
            discovery_fields["discovery_evidence_digest"] = discovery_evidence_digest(run_dir)
        else:
            discovery_fields = {"run_identity": ordinary[item["id"], config],
                                "run_evidence": _ordinary_resume_evidence(run_dir, config)}
        trace.log(
            "run_end",
            skill_name=skill_path.name,
            eval_id=item["id"],
            eval_name=item.get("name"),
            config=config,
            skill_type=item.get("skill_type", "generic"),
            status=status,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms,
            tokens=result.tokens,
            backend_meta=backend_meta,
            prompt=prompt,
            stdout=result.stdout,
            stderr=result.stderr,
            thinking=result.thinking,
            files_created=files_created,
            declared_files=item.get("files", []),
            output_chars=len(result.stdout),
            errors=1 if result.exit_code != 0 else 0,
            **budget.metadata(),
            **discovery_fields,
        )
        if args.step:
            answer = input("继续下一项？[回车=继续 / n=停止 / q=退出] ").strip().lower()
            if answer in ("n", "q"):
                stopped_reason = "用户选择停止" if answer == "n" else "用户选择退出"
                break

    stopped_reason = stopped_reason or budget.reason()
    if stopped_reason:
        print(f"\n[已停止] {stopped_reason}")
        trace.log("run_stop", reason=stopped_reason, **budget.metadata())

    print()
    if rows:
        print("运行汇总:")
        for run_dir, config, result in rows:
            print(f"  {run_dir.relative_to(workspace)}: exit={result.exit_code} "
                  f"{result.duration_ms}ms tokens={result.tokens}")
    print(f"\n结果目录: {iteration_dir}")
    print(f"追踪日志: {trace.path}")
    if rows:
        print(f"累计 tokens: {budget.used if budget.used is not None else 'unknown'}（"
              f"可核对小计 {budget.known_tokens}，未知 {budget.unknown_calls} 次）")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[已中断] 用户按 Ctrl+C，本次运行已停止（执行器会清理进程树）。")
        sys.exit(130)
