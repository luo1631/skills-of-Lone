#!/usr/bin/env python3
"""Auditable skill improvement lifecycle.

The CLI separates proposal generation, persistent candidate preparation and
receipt driven source application.  ``apply_changes`` remains a low level
compatibility helper for the existing selftest, but the CLI never uses it as
an unguarded write path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from analyze import collect_run_items  # compatibility import
from executor import add_backend_args, resolve_backend
from skill_transaction import SkillTransaction
from trace import TraceLogger, load_events
from validate_skill import validate_skill

SCHEMA_VERSION = 1
MAX_SKILLMD_CHARS = 12000  # retained for callers that imported this constant


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _content_manifest(root: Path, profile: str = "source") -> dict:
    from skill_manifest import content_manifest  # type: ignore
    return content_manifest(root, profile=profile)


def _digest(root: Path, profile: str = "source") -> str:
    return str(_content_manifest(root, profile).get("digest", ""))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, label: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 无法读取合法 JSON: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是 JSON 对象: {path}")
    return value


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def latest_analysis(events: list[dict]) -> dict | None:
    return next((event for event in reversed(events) if event.get("event") == "analysis"), None)


def latest_skill_review(events: list[dict]) -> dict | None:
    return next((event for event in reversed(events) if event.get("event") == "skill_review"), None)


def collect_feedback(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("event") == "feedback"]


def authoring_principles() -> str:
    """Read the same authoring guidance that maintainers see in this Skill."""
    body = (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8-sig")
    section = re.search(r"^## 创作与回收[ \t]*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
    if section is None or not section[1].strip():
        raise ValueError("skill-create/SKILL.md 缺少创作与回收准则")
    return section[1].strip()


def build_offline_proposal(skill_name: str, analysis: dict, feedbacks: list[dict], skill_review: dict | None = None) -> dict:
    lines = [f"# 改进提案: {skill_name}", "", "- 模式: offline（未调用模型，未自动生成 changes）",
             f"- 分析摘要: {analysis.get('summary', '')}", "", "## 依据（统一 trace 流）", ""]
    if skill_review:
        lines.append("### skill_review 事件（技能质量评审，核心依据）")
        for dimension in skill_review.get("dimensions", []):
            mark = "PASS" if dimension.get("passed") else "FAIL"
            lines.append(f"- [{mark}] {dimension.get('name')} ({dimension.get('score', '—')}/5): {dimension.get('evidence', '')} 建议: {'; '.join(dimension.get('suggestions', []))}")
        for fix in skill_review.get("overall", {}).get("priority_fixes", []):
            lines.append(f"- 优先修复: {fix}")
        lines.append("")
    lines.append("### analysis 事件")
    for finding in analysis.get("findings", []):
        lines.append(f"- [{finding.get('severity')}] {finding.get('category')}: {finding.get('description')}（证据: {finding.get('evidence')}）")
    for recommendation in analysis.get("recommendations", []):
        lines.append(f"- 建议 [{recommendation.get('priority')}] {recommendation.get('target')}: {recommendation.get('action')}")
    lines.append("")
    if feedbacks:
        lines.append("### feedback 事件（人工反馈）")
        for feedback in feedbacks:
            lines.append(f"- run_id={feedback.get('run_id')}: {feedback.get('feedback', '')}")
    else:
        lines.append("（暂无人工反馈；可打开 review.html 填写后重新运行 review.py 同步）")
    lines += ["", "## 创作与回收", "", authoring_principles(), "", "## 待办", "",
              "- [ ] 依上述准则决定是否修改 SKILL.md、evals 或 scripts，可用 --mode llm 生成 changes",
              "- [ ] 改动后用原题复测（eval_runner --iteration <N+1>）", ""]
    summary = "\n".join(lines)
    return {"schema_version": SCHEMA_VERSION, "skill_name": skill_name, "mode": "offline", "changes": [],
            "summary": summary, "rationale": summary, "evidence": {"source": "trace.analysis", "feedback_count": len(feedbacks)}}


def build_llm_prompt(skill_name: str, skill_path: Path, analysis: dict, feedbacks: list[dict], skill_review: dict | None = None, reference_files: list[Path] | None = None) -> str:
    current = (skill_path / "SKILL.md").read_text(encoding="utf-8") if (skill_path / "SKILL.md").exists() else ""
    lines = ["依据评估和人工反馈提出技能改进。", "", "## 创作与回收", "", authoring_principles(), "", f"待改进的技能 {skill_name}", ""]
    if skill_review:
        lines += ["### 技能质量评审（skill_review 事件，核心依据，优先处理）", json.dumps({"summary": skill_review.get("summary"), "dimensions": skill_review.get("dimensions", []), "overall": skill_review.get("overall", {})}, ensure_ascii=False, indent=2), ""]
    lines += ["### 当前 SKILL.md（完整）", "```markdown", current, "```", "", "### 评估分析（analysis 事件）", json.dumps({"summary": analysis.get("summary"), "findings": analysis.get("findings", []), "recommendations": analysis.get("recommendations", []), "assertion_fixes": analysis.get("assertion_fixes", [])}, ensure_ascii=False, indent=2), "", "### 人工反馈（feedback 事件）"]
    lines.extend([f"- run_id={feedback.get('run_id')}: {feedback.get('feedback', '')}" for feedback in feedbacks] or ["（无）"])
    for reference in reference_files or []:
        if not reference.is_file() or reference.is_symlink():
            raise ValueError(f"reference-file 不存在: {reference}")
        lines += ["", f"### 参考资源（完整）：{reference}", "```", reference.read_text(encoding="utf-8"), "```"]
    lines += ["", "输出要求：", "1. 只输出一个 JSON 对象：", '{"changes": [{"file": "SKILL.md", "section": "改动针对的章节", "action": "replace|append|delete", "before": "replace/delete 必填：原文中精确且唯一出现的片段", "after": "新文本", "rationale": "依据哪个发现/反馈"}], "summary": "总体说明", "rationale": "改动理由", "evidence": "依据引用"}', "2. 每条 before 必须在原文中精确出现且唯一，否则无法落盘；", "3. 只改与分析发现、人工反馈直接相关的部分，不要顺手重写无关内容；", "4. 不得改动 frontmatter 的 name，description 若改要保持 1024 字符以内；", "5. changes 为空数组表示本轮不需要修改。"]
    return "\n".join(lines)


def _edit_candidate(skill_path: Path, changes: list[dict]) -> tuple[list[dict], list[dict]]:
    applied, skipped = [], []
    root = skill_path.resolve()
    for change in changes:
        if not isinstance(change, dict):
            skipped.append({"reason": "change 不是对象"})
            continue
        name = str(change.get("file", "SKILL.md"))
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            skipped.append({**change, "reason": f"文件越界: {name}"})
            continue
        if not target.is_file():
            skipped.append({**change, "reason": f"文件不存在: {name}"})
            continue
        text = target.read_text(encoding="utf-8")
        action, before, after = change.get("action"), change.get("before", ""), change.get("after", "")
        if not isinstance(before, str) or not isinstance(after, str):
            skipped.append({**change, "reason": "before/after 必须是字符串"})
            continue
        if action in ("replace", "delete") and (not before or text.count(before) != 1):
            skipped.append({**change, "reason": f"before 出现 {text.count(before)} 次（需要恰好 1 次），未落盘"})
            continue
        if action == "replace":
            text = text.replace(before, after, 1)
        elif action == "append":
            text = text.rstrip() + "\n\n" + after.strip() + "\n"
        elif action == "delete":
            text = text.replace(before, "", 1)
        else:
            skipped.append({**change, "reason": f"未知 action: {action}"})
            continue
        target.write_text(text, encoding="utf-8")
        applied.append({key: change.get(key) for key in ("file", "section", "action", "rationale")})
    return applied, skipped


def apply_changes(skill_path: Path, changes: list[dict]) -> tuple[list[dict], list[dict]]:
    """Low-level transaction retained for the existing selftest."""
    if not isinstance(changes, list):
        raise ValueError("changes 必须是数组")
    if not changes:
        return [], []
    transaction = SkillTransaction(skill_path)
    with transaction as candidate:
        applied, skipped = _edit_candidate(candidate, changes)
        if skipped:
            raise ValueError("提案未完整应用，原技能未修改: " + "; ".join(item["reason"] for item in skipped))
    for item in transaction.warnings:
        print(f"警告: {item}")
    return applied, []


def _validate_proposal(proposal: dict, skill_name: str, native: bool = False) -> dict:
    if not isinstance(proposal, dict) or not isinstance(proposal.get("changes"), list):
        raise ValueError("提案必须含 changes 数组")
    if proposal.get("skill_name") not in (None, skill_name):
        raise ValueError("提案 skill_name 不匹配")
    rationale = proposal.get("rationale") or proposal.get("summary")
    evidence = proposal.get("evidence") or proposal.get("feedback") or proposal.get("feedback_reference") or proposal.get("evidence_reference")
    if native and (not isinstance(rationale, str) or not rationale.strip() or not evidence):
        raise ValueError("native proposal 必须含非空 rationale 与 feedback/evidence reference")
    result = dict(proposal)
    result["schema_version"] = SCHEMA_VERSION
    result["skill_name"] = skill_name
    result.setdefault("rationale", rationale or "")
    result.setdefault("evidence", evidence or {"source": "generated"})
    return result


def _validate_llm_targets(proposal: dict, skill_path: Path, reference_files: list[Path]) -> None:
    """Require every non-SKILL.md LLM target to have been supplied in full."""
    supplied = set()
    for reference in reference_files:
        reference = reference.resolve()
        if not reference.is_file() or reference.is_symlink():
            raise ValueError(f"reference-file 必须是普通文件: {reference}")
        supplied.add(reference)
    for change in proposal.get("changes", []):
        target = (skill_path / str(change.get("file", "SKILL.md"))).resolve()
        if target != (skill_path / "SKILL.md").resolve() and target not in supplied:
            raise ValueError(f"LLM 提案目标未通过 --reference-file 完整提供: {change.get('file')}")


def _candidate_location(iteration_dir: Path, skill_name: str) -> tuple[Path, Path]:
    root = iteration_dir.resolve() / "candidate"
    return root / skill_name, iteration_dir.resolve() / "candidate.json"


def _prepare_paths(skill_path: Path, iteration_dir: Path) -> tuple[Path, Path, Path]:
    """Validate a new candidate's paths before any proposal side effect."""
    if skill_path.is_symlink() or (getattr(skill_path, "is_junction", lambda: False)()):
        raise ValueError("source 技能根不能是符号链接或联接点")
    source = skill_path.resolve()
    if not (source / "SKILL.md").is_file():
        raise ValueError(f"源技能缺少 SKILL.md: {source}")
    candidate, metadata_path = _candidate_location(iteration_dir, source.name)
    if source == iteration_dir.resolve() or source in iteration_dir.resolve().parents:
        raise ValueError("iteration 不能位于 source 技能目录内")
    try:
        candidate.resolve().relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("candidate 不能位于 source 技能目录内")
    if candidate.exists() or metadata_path.exists():
        raise ValueError("iteration 已有 candidate/candidate.json；请使用新的 iteration 目录以保留失败证据")
    return source, candidate, metadata_path


def prepare_candidate(skill_path: Path, iteration_dir: Path, proposal: dict, proposal_path: Path) -> dict:
    source, candidate, metadata_path = _prepare_paths(skill_path, iteration_dir)
    source_before = _digest(source, "source")
    candidate.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, candidate)
    applied, skipped = _edit_candidate(candidate, proposal.get("changes", []))
    if skipped:
        raise ValueError("候选修改未完整应用: " + "; ".join(item["reason"] for item in skipped))
    errors, _warnings = validate_skill(candidate)
    if errors:
        raise ValueError("候选副本校验失败: " + "; ".join(errors))
    if _digest(source, "source") != source_before:
        raise ValueError("准备候选期间源技能发生变化")
    proposal_path = proposal_path.resolve()
    metadata = {"schema_version": SCHEMA_VERSION, "skill_name": source.name, "source_path": str(source), "source_digest": source_before,
                "candidate_path": str(candidate.resolve()), "candidate_digest": _digest(candidate, "source"), "runtime_digest": _digest(candidate, "runtime"),
                "proposal": {"path": str(proposal_path), "sha256": _sha256(proposal_path)}, "applied": applied, "prepared_at": _now()}
    _write_json(metadata_path, metadata)
    return metadata


def _validate_review(path: Path, skill_name: str, candidate: Path, candidate_digest: str) -> dict:
    review = _read_json(path, "review")
    required = ("schema_version", "skill_name", "candidate_path", "candidate_digest", "reviewer_id", "implementer_id", "status", "findings", "evidence", "reviewed_at")
    if any(key not in review for key in required):
        raise ValueError("review 缺少必需身份/状态字段")
    if type(review["schema_version"]) is not int or review["schema_version"] != SCHEMA_VERSION or review["skill_name"] != skill_name or Path(str(review["candidate_path"])).resolve() != candidate.resolve() or review["candidate_digest"] != candidate_digest:
        raise ValueError("review identity 不匹配")
    if not isinstance(review["reviewer_id"], str) or not review["reviewer_id"].strip() or not isinstance(review["implementer_id"], str) or not review["implementer_id"].strip() or review["reviewer_id"] == review["implementer_id"]:
        raise ValueError("reviewer_id 与 implementer_id 必须是不同的非空标识")
    if review["status"] != "passed" or review["findings"] != [] or not isinstance(review["evidence"], list) or not review["evidence"] or not isinstance(review["reviewed_at"], str) or not review["reviewed_at"].strip():
        raise ValueError("review 必须是 passed，且含非空 evidence")
    if review.get("diagnostic") or review.get("mode") == "offline":
        raise ValueError("offline/diagnostic review 只能作诊断，不能用于 apply")
    return review


def _validate_verify_record(path: Path, candidate: Path, candidate_digest: str) -> None:
    data = _read_json(path, "verify result")
    if data.get("dry_run") is not False or data.get("status") != "passed" or not isinstance(data.get("runs"), list) or not data["runs"]:
        raise ValueError("verify_run 必须是实际 passed 结果，不能是 dry-run")
    if Path(str(data.get("candidate_path", ""))).resolve() != candidate.resolve() or data.get("candidate_digest_before") != candidate_digest or data.get("candidate_digest_after") != candidate_digest or data.get("mutation_detected") is not False:
        raise ValueError("verify_run candidate identity/digest 不匹配或检查期间发生 mutation")
    for run in data["runs"]:
        if run.get("status") != "passed" or not isinstance(run.get("checks"), list) or not run["checks"] or any(check.get("passed") is not True for check in run["checks"]):
            raise ValueError("verify_run 存在未通过的 run/check")


def _validate_acceptance(path: Path, source: Path, metadata: dict, proposal_path: Path | None) -> dict:
    acceptance = _read_json(path, "acceptance")
    required = ("schema_version", "skill_name", "source_digest", "candidate_path", "candidate_digest", "proposal_sha256", "checks", "review")
    if type(acceptance.get("schema_version")) is not int or acceptance.get("schema_version") != SCHEMA_VERSION or any(key not in acceptance for key in required):
        raise ValueError("acceptance schema 不完整")
    candidate = Path(str(metadata.get("candidate_path", ""))).resolve()
    iteration_dir = candidate.parent.parent
    expected_candidate, _ = _candidate_location(iteration_dir, source.name)
    if metadata.get("source_path") != str(source) or acceptance["skill_name"] != source.name or candidate != expected_candidate.resolve() or Path(str(acceptance["candidate_path"])).resolve() != candidate:
        raise ValueError("acceptance candidate root 或 skill identity 不匹配")
    if _digest(source, "source") != acceptance["source_digest"] or _digest(source, "source") != metadata.get("source_digest"):
        raise ValueError("源技能已变化，candidate/acceptance 已过期")
    if _digest(candidate, "source") != acceptance["candidate_digest"] or _digest(candidate, "source") != metadata.get("candidate_digest"):
        raise ValueError("candidate 内容已变化或记录损坏")
    proposal = metadata.get("proposal")
    if not isinstance(proposal, dict) or not proposal.get("path") or not proposal.get("sha256"):
        raise ValueError("candidate.json 缺少 proposal identity")
    proposal_file = Path(str(proposal["path"])).resolve()
    if proposal_path is not None and proposal_file != proposal_path.resolve():
        raise ValueError("proposal path 与 candidate.json 不匹配")
    if not proposal_file.is_file() or _sha256(proposal_file) != proposal["sha256"] or acceptance["proposal_sha256"] != proposal["sha256"]:
        raise ValueError("proposal 缺失或内容已变化")
    checks = acceptance["checks"]
    if not isinstance(checks, list) or not checks:
        raise ValueError("acceptance.checks 必须是非空数组")
    verify_found = False
    for item in checks:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("sha256"), str):
            raise ValueError("acceptance.checks 项无效")
        check_path = Path(item["path"]).resolve()
        if not check_path.is_file() or _sha256(check_path) != item["sha256"]:
            raise ValueError(f"验收证据缺失/篡改: {check_path}")
        try:
            value = json.loads(check_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            value = None
        if isinstance(value, dict) and "runs" in value:
            _validate_verify_record(check_path, candidate, _digest(candidate, "source"))
            verify_found = True
    if not verify_found:
        raise ValueError("acceptance 必须引用实际 verify_run 结果")
    review_ref = acceptance["review"]
    if not isinstance(review_ref, dict) or not isinstance(review_ref.get("path"), str) or not isinstance(review_ref.get("sha256"), str):
        raise ValueError("acceptance.review 无效")
    review_path = Path(review_ref["path"]).resolve()
    if not review_path.is_file() or _sha256(review_path) != review_ref["sha256"]:
        raise ValueError("review 证据缺失或哈希不匹配")
    _validate_review(review_path, source.name, candidate, _digest(candidate, "source"))
    return acceptance


def _commit_and_release(source: Path, candidate: Path, iteration_dir: Path, acceptance_path: Path, metadata: dict) -> dict:
    before, candidate_digest = _digest(source, "source"), _digest(candidate, "source")
    if before != metadata["source_digest"] or candidate_digest != metadata["candidate_digest"]:
        raise ValueError("提交前 source/candidate 已变化")
    if before != candidate_digest:
        transaction = SkillTransaction(source, source=candidate)
        with transaction:
            pass
    new_digest = _digest(source, "source")
    release = {"schema_version": SCHEMA_VERSION, "skill_name": source.name, "source_path": str(source), "source_digest": new_digest,
               "candidate_path": str(candidate), "candidate_digest": candidate_digest, "runtime_digest": _digest(source, "runtime"),
               "acceptance": {"path": str(acceptance_path.resolve()), "sha256": _sha256(acceptance_path)}, "status": "unsynced", "runtime_path": None, "package": None}
    try:
        _write_json(iteration_dir / "release.json", release)
    except OSError as exc:
        print(f"源技能已提交（source_digest={new_digest}），但 release.json 写入失败；请勿重复 apply: {exc}", file=sys.stderr)
        raise
    return release


def render_proposal(skill_name: str, proposal: dict) -> str:
    if proposal.get("mode") == "offline" and proposal.get("summary", "").startswith("#"):
        return proposal["summary"]
    lines = [f"# 改进提案: {skill_name}", "", f"- 模式: {proposal.get('mode')}", f"- 说明: {proposal.get('summary', proposal.get('rationale', ''))}", ""]
    for change in proposal.get("changes", []):
        lines += [f"## {change.get('file', '?')} / {change.get('section', '?')}", f"- 动作: {change.get('action')}"]
        if change.get("before"):
            lines.append(f"- 原文: {change['before']}")
        if change.get("after"):
            lines.append(f"- 新文: {change['after']}")
        lines += [f"- 依据: {change.get('rationale', '')}", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="基于统一 trace 流生成并应用技能改进")
    parser.add_argument("skill_path")
    parser.add_argument("--iteration", required=True)
    parser.add_argument("--mode", choices=("llm", "offline"), default="offline")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--prepare-candidate", action="store_true")
    parser.add_argument("--acceptance-file")
    parser.add_argument("--proposal-file")
    parser.add_argument("--reference-file", action="append", type=Path, default=[])
    parser.add_argument("--prompt-budget", "--max-prompt-chars", dest="prompt_budget", type=int)
    parser.add_argument("--timeout", type=int, default=600)
    add_backend_args(parser)
    args = parser.parse_args(argv)
    if args.prompt_budget is not None and args.prompt_budget <= 0:
        parser.error("--prompt-budget 必须是有限正数")
    args.reference_file = [reference.resolve() for reference in args.reference_file]
    skill_path, iteration_dir = Path(args.skill_path).resolve(), Path(args.iteration).resolve()
    skill_name = skill_path.name
    if not (skill_path / "SKILL.md").is_file():
        print(f"错误: {skill_path} 不是技能目录（缺少 SKILL.md）", file=sys.stderr)
        return 1
    trace_path = iteration_dir / "trace.jsonl"
    proposal_path = Path(args.proposal_file).resolve() if args.proposal_file else None
    try:
        if not args.apply:
            # Reject an unsafe/reused iteration before reading feedback, calling a
            # backend, or writing improvement.json/improvement.md.
            _prepare_paths(skill_path, iteration_dir)
        if args.apply:
            if not args.acceptance_file:
                raise ValueError("--apply 必须提供 --acceptance-file")
            metadata = _read_json(iteration_dir / "candidate.json", "candidate")
            candidate, _ = _candidate_location(iteration_dir, skill_name)
            if metadata.get("skill_name") != skill_name or Path(str(metadata.get("candidate_path", ""))).resolve() != candidate.resolve() or not candidate.is_dir():
                raise ValueError("candidate.json 缺失、损坏或 candidate root 错误")
            acceptance_path = Path(args.acceptance_file).resolve()
            _validate_acceptance(acceptance_path, skill_path, metadata, proposal_path)
            release = _commit_and_release(skill_path, candidate, iteration_dir, acceptance_path, metadata)
            if trace_path.exists():
                TraceLogger(trace_path).log("improve", skill_name=skill_name, iteration_dir=str(iteration_dir), mode="receipt", applied=[], skipped=[], status="passed", release=release)
            print(f"已按 acceptance 提交 source；release: {iteration_dir / 'release.json'}")
            return 0

        events = load_events(trace_path) if trace_path.exists() else []
        analysis_event = latest_analysis(events)
        skill_review_event = latest_skill_review(events)
        feedbacks = collect_feedback(events)
        if proposal_path:
            proposal = _validate_proposal(_read_json(proposal_path, "proposal"), skill_name, native=True)
        else:
            if analysis_event is None:
                raise ValueError("未提供 native proposal；需要含 analysis 的 trace，或使用 --proposal-file")
            analysis = {"summary": analysis_event.get("summary"), "findings": analysis_event.get("findings", []), "recommendations": analysis_event.get("recommendations", []), "assertion_fixes": analysis_event.get("assertion_fixes", [])}
            skill_review = {"summary": skill_review_event.get("summary"), "dimensions": skill_review_event.get("dimensions", []), "overall": skill_review_event.get("overall", {})} if skill_review_event else None
            if args.mode == "offline":
                proposal = build_offline_proposal(skill_name, analysis, feedbacks, skill_review)
            else:
                prompt = build_llm_prompt(skill_name, skill_path, analysis, feedbacks, skill_review, args.reference_file)
                if args.prompt_budget is not None and len(prompt) > args.prompt_budget:
                    raise ValueError(f"prompt 超出预算（{len(prompt)} > {args.prompt_budget}），模型尚未调用")
                backend = resolve_backend(args)
                result = backend.run(prompt, cwd=skill_path, timeout_s=args.timeout)
                if result.exit_code != 0:
                    raise ValueError(f"执行器退出码 {result.exit_code}: {result.stderr[:3000]}")
                data = extract_json(result.stdout)
                if data is None or not isinstance(data.get("changes"), list):
                    raise ValueError("未能从输出解析出 changes")
                proposal = _validate_proposal({"skill_name": skill_name, "mode": "llm", "changes": data["changes"], "summary": data.get("summary", ""), "rationale": data.get("rationale", data.get("summary", "")), "evidence": data.get("evidence", {"source": "trace"}), "backend": backend.metadata()}, skill_name)
                _validate_llm_targets(proposal, skill_path, args.reference_file)
        proposal.setdefault("mode", "native" if proposal_path else args.mode)
        iteration_dir.mkdir(parents=True, exist_ok=True)
        generated_path = iteration_dir / "improvement.json"
        _write_json(generated_path, proposal)
        (iteration_dir / "improvement.md").write_text(render_proposal(skill_name, proposal), encoding="utf-8")
        print(f"已生成: {iteration_dir / 'improvement.md'}")
        print(f"已生成: {generated_path}")
        if args.prepare_candidate:
            metadata = prepare_candidate(skill_path, iteration_dir, proposal, proposal_path or generated_path)
            print(f"已准备 candidate: {metadata['candidate_path']}")
        elif args.acceptance_file:
            raise ValueError("--acceptance-file 仅用于 --apply")
        else:
            print("\n（未应用。确认后先 --prepare-candidate，再用 acceptance + --apply）")
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"improve failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n[已中断] 本次改进已停止。", file=sys.stderr)
        raise SystemExit(130)
