#!/usr/bin/env python3
"""给一次迭代的运行结果评分，产出 grading.json。

两种模式：
- llm（默认）：把 agents/grader.md + 期望 + 输出组装成提示，用 --executor 调用模型评分
- keyword：内置关键词匹配，仅用于快速冒烟，不推荐正式使用

用法：
    python scripts/grade.py <skill>-workspace/iteration-1 --executor "claude -p"
    python scripts/grade.py <skill>-workspace/iteration-1 --mode keyword
"""

import argparse
import hashlib
import json
import math
import re
import statistics
import sys
from pathlib import Path

from executor import add_backend_args, resolve_backend
from eval_runner import discovery_evidence_digest
from trace import TraceLogger, grade_index, load_events, run_index, score_index

GRADER_MD = Path(__file__).resolve().parent.parent / "agents" / "grader.md"
RUBRIC_MD = Path(__file__).resolve().parent.parent / "agents" / "rubric.md"
MAX_OUTPUT_CHARS = 20_000
MAX_RUBRIC_CHARS = 24_000
MAX_MATERIAL_CHARS = 40_000
MAX_MATERIAL_FILE_CHARS = 20_000
ABSOLUTE_RUBRIC_VERSION = "absolute_quality_v2"
TERMINAL_STATUSES = frozenset(
    ("ok", "error", "timeout", "completed", "failed", "cancelled", "canceled", "aborted", "stopped")
)
RUBRIC_DIMENSIONS = (
    "任务完成度", "正确性", "技能规范符合度", "可用性与可维护性", "使命契合", "证据可验证性",
)
COMMON_DIMENSIONS = ("任务完成度", "正确性", "可用性与可维护性", "证据可验证性")


def _nonempty_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_score(value) -> bool:
    return type(value) in (int, float) and 1 <= value <= 5 and math.isfinite(value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _overall_fields(scores: list[float]) -> dict:
    """派生字段由程序计算，阈值与 agents/rubric.md 一致。"""
    score = round(statistics.mean(scores), 2)
    verdict = "优秀" if score >= 4.5 else "合格" if score >= 3.5 else "不合格"
    return {"score": score, "passed": score >= 3.5, "verdict": verdict}


def find_runs(iteration_dir: Path) -> list[tuple[Path, int]]:
    runs: list[tuple[Path, int]] = []
    for eval_dir in sorted(iteration_dir.glob("eval-*")):
        if not eval_dir.is_dir():
            continue
        match = re.match(r"^eval-(\d+)", eval_dir.name)
        if not match:
            continue
        for config_dir in sorted(eval_dir.iterdir()):
            if config_dir.is_dir():
                runs.append((config_dir, int(match.group(1))))
    return runs


def load_frozen_grader_input(run_dir: Path) -> dict | None:
    """读取 prepare_run 固定的评分输入；旧运行没有时返回 None。"""
    path = run_dir / "grader-input.json"
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    if type(value.get("id")) is not int or not _nonempty_text(value.get("prompt")) \
            or not _nonempty_text(value.get("expected_output")):
        return None
    if not isinstance(value.get("expectations"), list) or not value["expectations"]:
        return None
    if not all(isinstance(exp, str) and exp.strip() for exp in value["expectations"]):
        return None
    return value


def validate_frozen_run(
    run_dir: Path,
    eval_id: int,
    trace_event: dict | None,
) -> tuple[dict | None, str | None]:
    """校验冻结评分输入、运行身份和技能材料 hash。

    返回 ``(None, None)`` 只表示文件不存在，允许旧迭代走兼容回退；文件
    一旦存在但损坏或与目录/manifest/trace 不一致，必须明确阻断评分。
    """
    grader_path = run_dir / "grader-input.json"
    if not grader_path.exists():
        return None, None
    item = load_frozen_grader_input(run_dir)
    if item is None:
        return None, "grader-input.json 格式无效或存在空字段"
    if item.get("id") != eval_id:
        return None, f"grader-input.json id={item.get('id')!r} 与目录 eval-{eval_id} 不一致"
    if not _nonempty_text(item.get("config")) or item.get("config") != run_dir.name:
        return None, f"grader-input.json config={item.get('config')!r} 与目录 {run_dir.name!r} 不一致"
    skill_name = item.get("skill_name")
    if not isinstance(skill_name, str) or not skill_name.strip():
        return None, "grader-input.json 缺少非空 skill_name"
    if trace_event and trace_event.get("skill_name") and trace_event["skill_name"] != skill_name:
        return None, "grader-input.json skill_name 与 trace skill_name 不一致"

    manifest_path = run_dir / "material-manifest.json"
    if not manifest_path.is_file():
        return None, "冻结评分输入缺少 material-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "material-manifest.json 无法读取或不是合法 UTF-8 JSON"
    if not isinstance(manifest, dict):
        return None, "material-manifest.json 顶层必须是对象"
    if manifest.get("eval_id") != eval_id or manifest.get("config") != run_dir.name:
        return None, "material-manifest.json 身份与运行目录不一致"
    if manifest.get("skill_name") != skill_name:
        return None, "grader-input.json skill_name 与 manifest skill_name 不一致"
    if run_dir.name == "with_skill":
        frozen_skill = run_dir / "skill_materials" / "SKILL.md"
        expected_hash = manifest.get("skill_sha256")
        try:
            actual_hash = _sha256(frozen_skill) if frozen_skill.is_file() else None
        except OSError:
            actual_hash = None
        if actual_hash is None or not isinstance(expected_hash, str) or actual_hash != expected_hash:
            return None, "冻结 SKILL.md 缺失或与 material-manifest.json skill_sha256 不一致"
    elif manifest.get("skill_sha256") is not None:
        return None, "without_skill 的 material-manifest.json 不应包含 skill_sha256"
    return item, None


def validate_discovery_evidence(
    run_dir: Path, trace_event: dict | None
) -> tuple[str | None, str | None]:
    """Return the completed discovery evidence identity, or a reason to block it."""
    event = trace_event or {}
    if any(key in event for key in ("input_discovery", "input_discovery_identity", "discovery_evidence_digest")):
        recorded = event.get("discovery_evidence_digest")
        if not recorded or recorded != discovery_evidence_digest(run_dir):
            return None, "自主发现运行材料缺失、已重备或已改变，需要重新执行后评分"
        frozen, issue = validate_frozen_run(run_dir, event.get("eval_id"), event)
        if frozen is None:
            return None, issue or "自主发现运行缺少冻结评分输入"
        return recorded, None

    # A discovery preparation writes no trace. Its on-disk mode can supersede
    # an ordinary run_end and any legacy scores belonging to that run.
    for name in ("grader-input.json", "material-manifest.json"):
        try:
            prepared = json.loads((run_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(prepared, dict) and "input_discovery" in prepared:
            return None, "自主发现材料已准备，需要对应的完整结束记录后评分"
    return None, None


def collect_materials(
    run_dir: Path,
    trace_event: dict | None = None,
    declared_files: list[str] | None = None,
) -> dict:
    """收集评分材料并记录完整性问题，不把损坏材料静默变成证据。

    ``declared_files`` 是运行用例冻结的输入声明；旧运行没有该参数时保持
    兼容。正式 llm/rubric 评分由 ``material_issues`` 闸门决定是否可发布分数。
    """
    materials = {
        "prompt": "", "stdout": "", "stderr": "", "outputs": [], "inputs": [],
        "status": None, "exit_code": None, "material_notes": [], "material_issues": [],
    }
    evidence, issue = validate_discovery_evidence(run_dir, trace_event)
    materials["discovery_evidence_digest"] = evidence
    materials["discovery_evidence_issue"] = issue
    if issue:
        materials["material_issues"].append(issue)
        return materials
    if trace_event:
        materials["stdout"] = trace_event.get("stdout") or ""
        materials["stderr"] = trace_event.get("stderr") or ""
        materials["prompt"] = trace_event.get("prompt") or ""
        materials["status"] = trace_event.get("status")
        materials["exit_code"] = trace_event.get("exit_code")
        if materials["status"] not in TERMINAL_STATUSES:
            materials["material_issues"].append(
                "缺少完整终止记录" if materials["status"] is None
                else f"运行状态 {materials['status']!r} 不是已知终止状态"
            )
    else:
        materials["material_issues"].append("缺少完整终止记录，不能对未执行或未完成运行正式评分")
    for name in ("prompt.txt", "stdout.txt", "stderr.txt"):
        path = run_dir / name
        key = name.replace(".txt", "")
        if path.exists() and not materials.get(key):
            try:
                materials[key] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                materials["material_issues"].append(f"{name} 不是 UTF-8 文本")
                materials["material_notes"].append(f"{name} 不是 UTF-8 文本，不能作为评分证据")
            except OSError as exc:
                materials["material_issues"].append(f"{name} 无法读取: {exc}")
    used = 0
    material_files: list[tuple[str, Path, str]] = []
    for dirname, key in (("inputs", "inputs"), ("outputs", "outputs")):
        root = run_dir / dirname
        if root.is_dir():
            for path in sorted(p for p in root.rglob("*") if p.is_file()):
                material_files.append((key, path, path.relative_to(run_dir).as_posix()))
    for key, path, relative in material_files:
        if used >= MAX_MATERIAL_CHARS:
            materials["material_notes"].append(
                f"材料总字符预算 {MAX_MATERIAL_CHARS} 已用尽，未收集 {relative}"
            )
            materials["material_issues"].append(f"材料总字符预算耗尽，未收集 {relative}")
            continue
        try:
            content = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            marker = f"### 文件 {relative}\n[未收集：文件不是 UTF-8 文本，不能作为评分证据]"
            materials[key].append(marker)
            materials["material_notes"].append(
                f"{relative} 不是 UTF-8 文本，已跳过内容，不能作为评分证据"
            )
            materials["material_issues"].append(f"{relative} 不是 UTF-8 文本")
            continue
        except OSError as exc:
            materials["material_notes"].append(f"{relative} 无法读取: {exc}")
            materials["material_issues"].append(f"{relative} 无法读取")
            continue
        remaining = MAX_MATERIAL_CHARS - used
        limit = min(MAX_MATERIAL_FILE_CHARS, remaining)
        marker = ""
        if len(content) > limit:
            marker = f"\n[材料已截断：{len(content)} 字符，仅保留 {limit} 字符]"
            if len(marker) > remaining:
                limit = max(0, remaining - len(marker))
                marker = f"\n[材料已截断：{len(content)} 字符，仅保留 {limit} 字符]"
            materials["material_notes"].append(
                f"{relative} 超过单文件或总字符预算，已截断至 {limit} 字符"
            )
            materials["material_issues"].append(f"{relative} 材料已截断")
        clipped = content[:limit]
        entry = f"### 文件 {relative}\n{clipped}{marker}"
        materials[key].append(entry)
        used += len(clipped) + len(marker)
    if materials["material_notes"]:
        materials["material_notes"].insert(
            0, f"材料收集总字符预算: {MAX_MATERIAL_CHARS}（单文件上限: {MAX_MATERIAL_FILE_CHARS}）"
        )
    if declared_files:
        for value in declared_files:
            relative = Path(value)
            candidate = run_dir / "inputs" / relative
            if relative.is_absolute() or ".." in relative.parts or not candidate.is_file():
                materials["material_issues"].append(f"声明输入文件缺失: {value}")
                materials["material_notes"].append(f"声明输入文件缺失，无法作为评分证据: {value}")
    if trace_event and "files_created" in trace_event:
        for value in trace_event.get("files_created") or []:
            relative = Path(value)
            candidate = run_dir / "outputs" / relative
            if relative.is_absolute() or ".." in relative.parts or not candidate.is_file():
                materials["material_issues"].append(f"声明产物文件缺失: {value}")
                materials["material_notes"].append(f"声明产物文件缺失，无法作为评分证据: {value}")
    return materials


def formal_material_issues(materials: dict, skill_path: Path | None = None) -> list[str]:
    """返回正式评分前必须阻断的材料问题。

    stdout-only 用例允许没有输出文件；只有明确声明的文件缺失才构成
    产物材料错误。提示组装本身的截断也纳入闸门，避免截断文本被当完整证据。
    """
    issues = list(dict.fromkeys(materials.get("material_issues", [])))
    if len(materials.get("stdout", "")) > MAX_OUTPUT_CHARS:
        issues.append(f"stdout 超过正式评分材料上限 {MAX_OUTPUT_CHARS}，将被截断")
    if len(materials.get("stderr", "")) > 5000:
        issues.append("stderr 超过正式评分材料上限 5000，将被截断")
    if skill_path:
        md = skill_path / "SKILL.md"
        if md.exists():
            try:
                if len(md.read_text(encoding="utf-8")) > MAX_RUBRIC_CHARS:
                    issues.append(f"SKILL.md 超过正式评分材料上限 {MAX_RUBRIC_CHARS}，将被截断")
            except UnicodeDecodeError:
                issues.append("SKILL.md 不是 UTF-8 文本")
            except OSError:
                issues.append("SKILL.md 无法读取")
    return list(dict.fromkeys(issues))


def expectation_texts(item: dict) -> list[str]:
    return [e for e in item.get("expectations", []) if isinstance(e, str) and e.strip()]


def _prompt_material(text: str, limit: int, label: str) -> str:
    """截断转录时保留明确标记，避免模型把片段误当完整证据。"""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[材料已截断：{label} 原字符数 {len(text)}，仅展示前 {limit} 字符]"


_KEYWORD_STOPWORDS = {
    "输出", "包含", "需要", "应该", "使用", "要求", "必须", "设计", "页面",
    "代码", "文件", "产物", "完整", "可运行", "说明", "给出", "提供", "体现",
    "并且", "以及", "是否", "检查", "问题", "建议", "处理", "采用", "符合",
    "明确", "包含在", "相关",
}


def write_grade(
    trace: TraceLogger, eval_id: int, config: str, graded: list[dict], graded_by: str,
    evidence_fields: dict,
) -> None:
    passed = sum(1 for g in graded if g["passed"])
    summary = {
        "passed": passed,
        "failed": len(graded) - passed,
        "total": len(graded),
    }
    summary["pass_rate"] = round(passed / len(graded), 2) if graded else 0.0
    trace.log(
        "grade",
        eval_id=eval_id,
        config=config,
        graded_by=graded_by,
        expectations=graded,
        summary=summary,
        **evidence_fields,
    )


def grade_keyword(item: dict, materials: dict) -> list[dict]:
    """关键词冒烟评分：期望拆成词元（过滤停用词），命中即 PASS（精度有限，勿用于正式结论）。"""
    text = materials["stdout"] + "\n" + "\n".join(materials["outputs"])
    graded = []
    for exp in expectation_texts(item):
        keywords = [
            k
            for k in re.findall(r"[\w\u4e00-\u9fff]{2,}", exp)
            if k not in _KEYWORD_STOPWORDS
        ]
        matched = [k for k in keywords if k in text]
        graded.append(
            {
                "text": exp,
                "passed": bool(matched),
                "evidence": f"命中关键词: {matched[:5]}" if matched else "未命中任何关键词",
            }
        )
    return graded


def build_llm_prompt(skill_name: str, item: dict, config: str, materials: dict) -> str:
    grader = GRADER_MD.read_text(encoding="utf-8")
    lines = [
        "你是评分代理。请严格按以下指令工作：",
        "",
        grader,
        "",
        "## 本次运行材料",
        f"技能：{skill_name}",
        f"配置：{config}",
        f"执行终止记录：status={materials.get('status')!r}, exit_code={materials.get('exit_code')!r}",
        f"技能类型（skill_type）：{item.get('skill_type', 'generic')}",
        f"技能使命（该技能应当达成的目标）：{item.get('purpose') or '未声明，按 prompt 与期望判断'}",
        f"用户原始任务（以此为准，不使用 trace 中的执行提示）：{item['prompt']}",
        f"前置条件：{json.dumps(item.get('preconditions', []), ensure_ascii=False)}",
        f"requires_tools：{item.get('requires_tools', False)}",
        f"质量标准：{json.dumps(item.get('quality_criteria', {}), ensure_ascii=False)}",
        "",
        "期望列表：",
    ]
    for exp in expectation_texts(item):
        lines.append(f"- {exp}")
    lines += ["", "运行输出（stdout）：", _prompt_material(materials["stdout"], MAX_OUTPUT_CHARS, "stdout")]
    if materials["stderr"].strip():
        lines += ["", "运行错误输出（stderr）：", materials["stderr"][:5000]]
    if materials["outputs"]:
        lines += ["", "输出文件："] + materials["outputs"]
    if materials.get("inputs"):
        lines += ["", "原始输入文件（仅供核对任务）："] + materials["inputs"]
    if materials.get("material_notes"):
        lines += [
            "",
            "材料收集说明（未收集或已截断的内容不能作为已完成或满分证据）：",
        ] + [f"- {note}" for note in materials["material_notes"]]
    lines.append("")
    lines.append("只输出 JSON。")
    return "\n".join(lines)


def extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def validate_grading(data: dict, expected: list[str] | None = None) -> tuple[list[dict], bool]:
    """逐条检查原文、布尔值与证据；不把字符串或数字转换成布尔值。"""
    if not isinstance(data, dict):
        return [], False
    expectations = data.get("expectations")
    if not isinstance(expectations, list) or not expectations:
        return [], False
    graded = []
    for exp in expectations:
        if (
            not isinstance(exp, dict)
            or not _nonempty_text(exp.get("text"))
            or type(exp.get("passed")) is not bool
            or not _nonempty_text(exp.get("evidence"))
        ):
            return [], False
        graded.append(
            {
                "text": exp["text"],
                "passed": exp["passed"],
                "evidence": exp["evidence"],
            }
        )
    texts = [item["text"] for item in graded]
    if len(texts) != len(set(texts)):
        return [], False
    if expected is not None:
        if len(expected) != len(set(expected)) or set(texts) != set(expected):
            return [], False
        by_text = {item["text"]: item for item in graded}
        graded = [by_text[text] for text in expected]
    return graded, True


def validate_rubric(data: dict, config: str | None = None) -> tuple[list[dict], dict] | None:
    """校验模型输入并归一派生字段；不证明证据真实或两个配置的总分可比。"""
    if not isinstance(data, dict):
        return None
    dims = data.get("dimensions")
    if not isinstance(dims, list) or not dims:
        return None
    names = []
    for dim in dims:
        if (
            not isinstance(dim, dict)
            or not _nonempty_text(dim.get("name"))
            or not _valid_score(dim.get("score"))
            or type(dim.get("passed")) is not bool
            or not _nonempty_text(dim.get("evidence"))
        ):
            return None
        issues = dim.get("issues", [])
        if not isinstance(issues, list) or not all(_nonempty_text(item) for item in issues):
            return None
        names.append(dim["name"])
    if len(names) != len(set(names)):
        return None
    if config is None:
        config = "with_skill" if set(names) == set(RUBRIC_DIMENSIONS) else "without_skill"
    required = {"with_skill": RUBRIC_DIMENSIONS, "without_skill": COMMON_DIMENSIONS}.get(config)
    if required is None or set(names) != set(required):
        return None
    overall = data.get("overall")
    if (
        not isinstance(overall, dict)
        or not _valid_score(overall.get("score"))
        or type(overall.get("passed")) is not bool
        or overall.get("verdict") not in ("优秀", "合格", "不合格")
        or not _nonempty_text(overall.get("summary"))
    ):
        return None
    by_name = {dim["name"]: dim for dim in dims}
    normalized = [dict(by_name[name], passed=by_name[name]["score"] >= 4) for name in required]
    derived = _overall_fields([dim["score"] for dim in normalized])
    normalized_overall = dict(overall, **derived)
    if any(overall[key] != value for key, value in derived.items()):
        normalized_overall["reported"] = {key: overall[key] for key in derived}
    return normalized, normalized_overall


def aggregate_rubric(
    results: list[tuple[list[dict], dict]], config: str | None = None
) -> tuple[list[dict], dict]:
    """按完整且相同的维度取均值，重新派生判定，保留各轮证据。"""
    if not results:
        raise ValueError("没有可聚合的 rubric 评分")
    checked = [validate_rubric({"dimensions": dims, "overall": overall}, config) for dims, overall in results]
    if any(result is None for result in checked):
        raise ValueError("rubric 评分格式、维度或证据不合法")
    names = [dim["name"] for dim in checked[0][0]]
    if any([dim["name"] for dim in dims] != names for dims, _ in checked):
        raise ValueError("重复评分的维度集合不一致")
    avg_dims: list[dict] = []
    for name in names:
        entries = [next(dim for dim in dims if dim["name"] == name) for dims, _ in checked]
        vals = [dim["score"] for dim in entries]
        score = round(statistics.mean(vals), 2)
        avg_dims.append(
            {
                "name": name,
                "score": score,
                "passed": score >= 4,
                "evidence": "\n".join(f"第 {i + 1} 轮：{dim['evidence']}" for i, dim in enumerate(entries)),
                "issues": list(dict.fromkeys(issue for dim in entries for issue in dim.get("issues", []))),
                "repeat_scores": vals,
                "repeat_evidence": [dim["evidence"] for dim in entries],
            }
        )
    scores = [overall["score"] for _, overall in checked]
    avg_overall = {
        **_overall_fields([dim["score"] for dim in avg_dims]),
        "summary": f"按 {len(checked)} 轮的逐维均值重新计算总分与判定；各轮意见见 repeat_summaries。",
        "repeat_scores": scores,
        "repeat_summaries": [overall["summary"] for _, overall in checked],
        "reported_overalls": [overall.get("reported") for _, overall in checked],
    }
    return avg_dims, avg_overall


def build_rubric_prompt(
    skill_name: str,
    item: dict,
    config: str,
    materials: dict,
    skill_path: Path | None = None,
) -> str:
    rubric = RUBRIC_MD.read_text(encoding="utf-8")
    lines = [
        "你是质量评分代理。请严格按以下指令工作：",
        "",
        rubric,
        "",
        "## 本次运行材料",
        f"技能：{skill_name}",
        f"配置：{config}",
        f"执行终止记录：status={materials.get('status')!r}, exit_code={materials.get('exit_code')!r}",
        f"技能类型（skill_type）：{item.get('skill_type', 'generic')}",
        f"技能使命（该技能应当达成的目标）：{item.get('purpose') or '未声明，按 prompt 与期望判断'}",
        f"用户原始任务（以此为准，不使用 trace 中的执行提示）：{item['prompt']}",
        f"前置条件：{json.dumps(item.get('preconditions', []), ensure_ascii=False)}",
        f"requires_tools：{item.get('requires_tools', False)}",
        f"质量标准：{json.dumps(item.get('quality_criteria', {}), ensure_ascii=False)}",
        "",
    ]
    if config == "with_skill" and skill_path:
        md = skill_path / "SKILL.md"
        if md.exists():
            lines += [
                "技能指令（SKILL.md，仅用于判断 with_skill 的'技能规范符合度'；不是交付物）：",
                "```markdown",
                _prompt_material(
                    md.read_text(encoding="utf-8"), MAX_RUBRIC_CHARS, "SKILL.md"
                ),
                "```",
                "",
            ]
    lines += [
        f"期望结果：{item.get('expected_output', '')}",
        "",
        "运行输出（stdout）：",
        _prompt_material(materials["stdout"], MAX_RUBRIC_CHARS, "stdout"),
    ]
    if materials["stderr"].strip():
        lines += ["", "运行错误输出（stderr）：", _prompt_material(materials["stderr"], 5000, "stderr")]
    if materials["outputs"]:
        lines += ["", "输出文件："] + materials["outputs"]
    if materials.get("inputs"):
        lines += ["", "原始输入文件（仅供核对任务）："] + materials["inputs"]
    if materials.get("material_notes"):
        lines += [
            "",
            "材料收集说明（未收集或已截断的内容不能作为已完成或满分证据）：",
        ] + [f"- {note}" for note in materials["material_notes"]]
    lines.append("")
    lines.append("只输出 JSON。")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="评分一次迭代的运行结果")
    parser.add_argument("iteration_dir", help="迭代目录，如 <workspace>/iteration-N")
    add_backend_args(parser)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument(
        "--mode", choices=("llm", "keyword", "staged", "rubric"), default="llm"
    )
    parser.add_argument("--force", action="store_true", help="重新评分已存在的运行")
    parser.add_argument("--retries", type=int, default=1, help="评分 JSON 解析失败时的重试次数")
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="rubric 评分重复次数，取均值（开发期 1 次省成本，稳定期 3 次降噪声）",
    )
    args = parser.parse_args()
    if args.repeat < 1 or args.retries < 0:
        parser.error("--repeat 必须至少为 1，--retries 不能为负数")

    iteration_dir = Path(args.iteration_dir)
    if not iteration_dir.is_dir():
        print(f"错误: {iteration_dir} 不是目录")
        sys.exit(1)

    trace_path = iteration_dir / "trace.jsonl"
    events = load_events(trace_path) if trace_path.exists() else []
    trace_index = run_index(events)

    skill_name = None
    for event in events:
        if event.get("skill_name"):
            skill_name = event["skill_name"]
            break
    # 回退：旧迭代从 run_metadata.json 取
    if not skill_name:
        metadata_files = list(iteration_dir.rglob("run_metadata.json"))
        if metadata_files:
            skill_name = json.loads(metadata_files[0].read_text(encoding="utf-8")).get("skill_name")

    skill_path = None
    if skill_name:
        for candidate in (iteration_dir.parent.parent, iteration_dir.parent.parent.parent):
            if (candidate / skill_name / "SKILL.md").exists():
                skill_path = candidate / skill_name
                break

    items_by_id: dict = {}
    if skill_path:
        evals_path = skill_path / "evals" / "evals.json"
        if evals_path.exists():
            evals_data = json.loads(evals_path.read_text(encoding="utf-8"))
            default_skill_type = evals_data.get("skill_type", "generic")
            items_by_id = {
                item["id"]: item
                for item in evals_data["evals"]
            }
            for item in items_by_id.values():
                item.setdefault("skill_type", default_skill_type)
                item.setdefault("purpose", evals_data.get("purpose", ""))
                if not item.get("purpose"):
                    md = skill_path / "SKILL.md"
                    if md.exists():
                        from skillmd import parse_frontmatter

                        fields, _ = parse_frontmatter(md.read_text(encoding="utf-8"))
                        item["purpose"] = fields.get("description", "")

    runs = find_runs(iteration_dir)
    if not runs:
        print(f"错误: {iteration_dir} 下没有 eval-* 运行目录")
        sys.exit(1)

    frozen_items: dict[tuple[int, str], dict] = {}
    invalid_frozen: dict[tuple[int, str], str] = {}
    for run_dir, eval_id in runs:
        frozen, frozen_error = validate_frozen_run(
            run_dir, eval_id, trace_index.get((eval_id, run_dir.name))
        )
        if frozen is not None:
            frozen_items[(eval_id, run_dir.name)] = frozen
            if not skill_name and frozen.get("skill_name"):
                skill_name = frozen["skill_name"]
        elif frozen_error:
            invalid_frozen[(eval_id, run_dir.name)] = frozen_error

    trace = TraceLogger(trace_path)
    had_failures = False

    def reject(eval_id, config: str, mode: str, reason: str, **details) -> None:
        nonlocal had_failures
        had_failures = True
        trace.log("score_error" if mode == "rubric" else "grade_error",
                  eval_id=eval_id, config=config, graded_by=mode, reason=reason, **details)
        print(f"错误: eval-{eval_id}/{config}: {reason}")

    def evidence_still_current(run_dir: Path, key: tuple, evidence: str | None) -> bool:
        if evidence is None:
            return True
        completion = run_index(load_events(trace_path)).get(key)
        digest, issue = validate_discovery_evidence(run_dir, completion)
        return issue is None and digest == evidence

    def run_pass(mode: str, force: bool) -> None:
        """按指定模式评一轮：keyword（系统初步）或 llm（正式）。"""
        nonlocal_trace = trace
        current_events = load_events(trace_path) if trace_path.exists() else []
        current_index = (
            score_index(current_events) if mode == "rubric" else grade_index(current_events)
        )
        backend = None
        if mode in ("llm", "rubric"):
            if args.backend == "cli" and not args.executor:
                print(f"错误: {mode} 模式需要 --executor（或改用 --backend api）")
                sys.exit(1)
            backend = resolve_backend(args)
        for run_dir, eval_id in runs:
            config = run_dir.name
            key = (eval_id, config)
            if key in invalid_frozen:
                reject(
                    eval_id,
                    config,
                    mode,
                    "冻结评分输入无效，拒绝回退到可漂移的旧评分输入",
                    frozen_error=invalid_frozen[key],
                )
                continue
            item = frozen_items.get(key) or items_by_id.get(eval_id)
            if not item:
                reject(eval_id, config, mode, "找不到对应测试用例，无法评分")
                continue
            trace_event = trace_index.get(key)
            existing = current_index.get(key)
            if existing and not force:
                valid = (
                    validate_rubric(existing, config) is not None if mode == "rubric"
                    else existing.get("graded_by") == mode and validate_grading(existing, expectation_texts(item))[1]
                )
                if valid and trace_event is not None:
                    evidence, issue = validate_discovery_evidence(run_dir, trace_event)
                    if issue:
                        reject(eval_id, config, mode, issue)
                        continue
                    if existing.get("discovery_evidence_digest") == evidence:
                        print(f"跳过（已评分）: {run_dir.relative_to(iteration_dir)}")
                        continue
                print(f"警告: 旧评分不对应当前运行或格式，将重新评分: {run_dir.relative_to(iteration_dir)}")
            if config not in ("with_skill", "without_skill"):
                reject(eval_id, config, mode, "未知运行配置")
                continue
            declared_files = list(item.get("files") or [])
            if not declared_files and trace_event:
                declared_files = trace_event.get("declared_files", [])
            materials = collect_materials(
                run_dir,
                trace_event,
                declared_files=declared_files or [],
            )
            if materials["discovery_evidence_issue"]:
                reject(eval_id, config, mode, materials["discovery_evidence_issue"])
                continue
            evidence = materials["discovery_evidence_digest"]
            evidence_fields = {"discovery_evidence_digest": evidence} if evidence else {}
            if mode == "keyword":
                graded = grade_keyword(item, materials)
                if not evidence_still_current(run_dir, key, evidence):
                    reject(eval_id, config, mode, "评分期间自主发现运行或冻结材料已改变")
                    continue
                write_grade(nonlocal_trace, eval_id, config, graded, "keyword", evidence_fields)
                print(f"已评分(keyword): {run_dir.relative_to(iteration_dir)}")
                continue

            rubric_skill_path = skill_path
            staged_skill = run_dir / "skill_materials"
            if config == "with_skill" and (staged_skill / "SKILL.md").is_file():
                rubric_skill_path = staged_skill
            material_issues = formal_material_issues(
                materials,
                rubric_skill_path if mode == "rubric" and config == "with_skill" else None,
            )
            if mode == "rubric" and config == "with_skill" and (
                rubric_skill_path is None or not (rubric_skill_path / "SKILL.md").is_file()
            ):
                material_issues.append("with_skill 缺少可供评分的 SKILL.md 材料")
            if material_issues:
                reject(
                    eval_id,
                    config,
                    mode,
                    "评分材料不完整，未发布正式分数",
                    material_issues=material_issues,
                )
                continue

            if mode == "rubric":
                base_prompt = build_rubric_prompt(
                    skill_name or "?", item, config, materials, skill_path=rubric_skill_path
                )
                parsed_results: list[tuple[list[dict], dict]] = []
                result = None
                nonlocal_trace.log("score_start", eval_id=eval_id, config=config,
                                   graded_by="rubric", repeat_requested=args.repeat)
                for round_no in range(args.repeat):
                    prompt = base_prompt
                    parsed = None
                    for attempt in range(args.retries + 1):
                        if attempt > 0:
                            prompt += (
                                "\n\n上次调用失败或评分不符合格式。请只输出 JSON 对象："
                                "使用当前配置的完整标准维度，分数为 1–5 的整数或有依据的 0.5，"
                                "passed 为 JSON 布尔值，evidence 与 summary 为非空字符串。"
                            )
                        result = backend.run(prompt, cwd=run_dir, timeout_s=args.timeout)
                        data = extract_json(result.stdout) if result.exit_code == 0 else None
                        parsed = validate_rubric(data, config) if data is not None else None
                        if parsed is not None:
                            break
                    if parsed is None:
                        break
                    parsed_results.append(parsed)
                if len(parsed_results) != args.repeat:
                    reject(
                        eval_id, config, mode, "重复评分未完成，不发布正式分数",
                        repeat_requested=args.repeat, repeat_completed=len(parsed_results),
                        backend_exit_code=result.exit_code if result else None,
                    )
                    continue
                if not evidence_still_current(run_dir, key, evidence):
                    reject(eval_id, config, mode, "评分期间自主发现运行或冻结材料已改变")
                    continue
                dims, overall = aggregate_rubric(parsed_results, config)
                nonlocal_trace.log(
                    "score",
                    eval_id=eval_id,
                    config=config,
                    graded_by="rubric",
                    rubric_version=ABSOLUTE_RUBRIC_VERSION,
                    dimensions=dims,
                    overall=overall,
                    repeat=len(parsed_results),
                    repeat_requested=args.repeat,
                    repeat_overall_scores=[
                        float(o.get("score", 0)) for _, o in parsed_results
                    ],
                    backend=backend.metadata(),
                    **evidence_fields,
                )
                print(
                    f"已评分(rubric): {run_dir.relative_to(iteration_dir)} "
                    f"总分 {overall.get('score')} "
                    f"({','.join(str(s) for s in [float(o.get('score', 0)) for _, o in parsed_results])})"
                )
                continue

            prompt = build_llm_prompt(skill_name or "?", item, config, materials)
            nonlocal_trace.log("grade_start", eval_id=eval_id, config=config, graded_by="llm")
            graded, ok = [], False
            result = None
            for attempt in range(args.retries + 1):
                if attempt > 0:
                    prompt += "\n\n上次调用或评分格式不合法。请只输出 JSON，完整保留每条期望原文，不得增删或重复；passed 必须为布尔值，evidence 必须非空。"
                result = backend.run(prompt, cwd=run_dir, timeout_s=args.timeout)
                data = extract_json(result.stdout) if result.exit_code == 0 else None
                if data is not None:
                    graded, ok = validate_grading(data, expectation_texts(item))
                if ok:
                    break
            if not ok:
                reject(eval_id, config, mode, "调用失败或断言评分格式不符",
                       backend_exit_code=result.exit_code if result else None)
                continue
            if not evidence_still_current(run_dir, key, evidence):
                reject(eval_id, config, mode, "评分期间自主发现运行或冻结材料已改变")
                continue
            write_grade(nonlocal_trace, eval_id, config, graded, "llm", evidence_fields)
            print(f"已评分(llm): {run_dir.relative_to(iteration_dir)}")

    if args.mode == "staged":
        print("分级评分：keyword（系统初步，不调模型）→ LLM（正式，逐条证据）")
        run_pass("keyword", force=True)
        run_pass("llm", force=True)
    else:
        run_pass(args.mode, args.force)
    if had_failures:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[已中断] 用户按 Ctrl+C，本次运行已停止（执行器会清理进程树）。")
        sys.exit(130)
