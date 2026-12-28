#!/usr/bin/env python3
"""Generate a description proposal and route writes through improve's receipt lifecycle."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from executor import add_backend_args, resolve_backend
from improve import (_digest, _now, _prepare_paths, _read_json, _sha256, _write_json,
                     extract_json, main as improve_main)
from skillmd import write_description
from trigger_eval import read_description


def _report_lines(skill_name: str, current: str, report: dict) -> list[str]:
    meta = report.get("metadata")
    if not isinstance(meta, dict) or meta.get("skill_name") != skill_name:
        raise ValueError("触发报告的 skill_name 缺失或不匹配")
    if meta.get("description") != current:
        raise ValueError("触发报告的 description 缺失或已过期，请核对被测版本")
    results = report.get("results")
    if not isinstance(results, list):
        raise ValueError("触发报告缺少 results 数组")
    lines = []
    for index, row in enumerate(results):
        if (not isinstance(row, dict) or not isinstance(row.get("query"), str)
                or not row["query"].strip() or type(row.get("should_trigger")) is not bool):
            raise ValueError(f"results[{index}] 缺少查询或预期方向")
        hits, valid, attempts = (row.get(k) for k in ("triggered_count", "valid_runs", "runs"))
        if not all(type(n) is int for n in (hits, valid, attempts)) or not 0 <= hits <= valid <= attempts:
            raise ValueError(f"results[{index}] 触发次数、有效自报数或尝试次数有误")
        if valid:
            expected = "应选" if row["should_trigger"] else "不应选"
            lines.append(f"- {row['query']} | {expected} | 选用 {hits}/{valid} 份有效自报，尝试 {attempts} 次")
    if not lines:
        raise ValueError("触发报告没有有效自报，请先核对执行与采集")
    return ["自报只反映本轮目录与提示下的选择。平台实际触发、正文读取和任务质量需要另行核实。",
            f"已略过 {len(results) - len(lines)} 条无有效自报的查询。", *lines]


def build_prompt(skill_name: str, current: str, report: dict | None = None, reference_files: list[Path] | None = None) -> str:
    lines = [f"审查技能 {skill_name} 的 description。", f"原文：{current}"]
    if report is not None:
        lines.extend(_report_lines(skill_name, current, report))
    for reference in reference_files or []:
        if not reference.is_file() or reference.is_symlink():
            raise ValueError(f"reference-file 不存在: {reference}")
        lines += ["", f"### 参考资源（完整）：{reference}", "```", reference.read_text(encoding="utf-8"), "```"]
    lines += ["", "用用户会说的话点明任务和交付物。易混淆时指出会改变选择的条件，兼顾漏选和误选，避免堆词或照抄测试题。",
              "仅修改有依据的问题，证据不足或原文已合适时保留原文。description 限 1024 字符。只输出一个 JSON 对象。",
              '{"description": "建议文本或原文", "rationale": "修改或保留的理由", "evidence": "依据引用"}']
    return "\n".join(lines)


def build_generic_prompt(skill_name: str, current: str, reference_files: list[Path] | None = None) -> str:
    return build_prompt(skill_name, current, reference_files=reference_files)


def _proposal_from_description(skill_name: str, current: str, description: str, rationale: str, evidence) -> dict:
    if not isinstance(description, str) or not description.strip():
        raise ValueError("description 必须是非空字符串")
    description = " ".join(description.strip().splitlines())
    if not isinstance(rationale, str) or not rationale.strip() or not evidence:
        raise ValueError("description proposal 必须含非空 rationale 与 evidence")
    change = {"file": "SKILL.md", "section": "frontmatter.description", "action": "replace", "before": current, "after": description, "rationale": rationale}
    return {"schema_version": 1, "skill_name": skill_name, "mode": "native", "changes": [change], "summary": rationale, "rationale": rationale, "evidence": evidence}


def prepare_description_candidate(skill_path: Path, iteration_dir: Path, proposal: dict, proposal_path: Path | None = None) -> dict:
    source, candidate, metadata_path = _prepare_paths(skill_path, iteration_dir)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    source_digest = _digest(source, "source")
    import shutil
    shutil.copytree(source, candidate)
    change = proposal["changes"][0]
    if change["after"] != change.get("before"):
        write_description(candidate / "SKILL.md", change["after"])
    from validate_skill import validate_skill
    errors, _warnings = validate_skill(candidate)
    if errors:
        raise ValueError("候选副本校验失败: " + "; ".join(errors))
    if _digest(source, "source") != source_digest:
        raise ValueError("准备 description candidate 期间源技能发生变化")
    proposal_path = (proposal_path or (iteration_dir / "improvement.json")).resolve()
    metadata = {"schema_version": 1, "skill_name": source.name, "source_path": str(source), "source_digest": source_digest,
                "candidate_path": str(candidate.resolve()), "candidate_digest": _digest(candidate, "source"), "runtime_digest": _digest(candidate, "runtime"),
                "proposal": {"path": str(proposal_path), "sha256": _sha256(proposal_path)}, "applied": [{"file": "SKILL.md", "section": "frontmatter.description", "action": "replace", "rationale": proposal["rationale"]}], "prepared_at": _now()}
    _write_json(metadata_path, metadata)
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="半自动优化技能描述")
    parser.add_argument("skill_path")
    parser.add_argument("--report")
    parser.add_argument("--iteration", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--prepare-candidate", action="store_true")
    parser.add_argument("--acceptance-file")
    parser.add_argument("--proposal-file")
    parser.add_argument("--reference-file", action="append", type=Path, default=[])
    parser.add_argument("--prompt-budget", "--max-prompt-chars", dest="prompt_budget", type=int)
    parser.add_argument("--timeout", type=int, default=300)
    add_backend_args(parser)
    args = parser.parse_args(argv)
    if args.prompt_budget is not None and args.prompt_budget <= 0:
        parser.error("--prompt-budget 必须是有限正数")
    args.reference_file = [reference.resolve() for reference in args.reference_file]
    skill_path, iteration_dir = Path(args.skill_path).resolve(), Path(args.iteration).resolve()
    try:
        if args.apply:
            # All candidates use the same receipt and transaction path.
            commit = [str(skill_path), "--iteration", str(iteration_dir), "--apply"]
            if args.acceptance_file:
                commit.extend(["--acceptance-file", args.acceptance_file])
            if args.proposal_file:
                commit.extend(["--proposal-file", args.proposal_file])
            return improve_main(commit)

        _prepare_paths(skill_path, iteration_dir)
        current, _ = read_description(skill_path)
        proposal_path = Path(args.proposal_file).resolve() if args.proposal_file else None
        if proposal_path:
            raw = _read_json(proposal_path, "proposal")
            if raw.get("skill_name", skill_path.name) != skill_path.name:
                raise ValueError("提案 skill_name 不匹配")
            description = raw.get("description")
            if "changes" in raw:
                # A saved proposal is bound to one precise frontmatter edit.
                changes = raw["changes"]
                if not isinstance(changes, list) or len(changes) != 1 or not isinstance(changes[0], dict):
                    raise ValueError("描述提案应仅含一项改动")
                edit = changes[0]
                if (edit.get("file"), edit.get("section"), edit.get("action")) != (
                        "SKILL.md", "frontmatter.description", "replace"):
                    raise ValueError("提案不是 description 替换")
                if edit.get("before") != current:
                    raise ValueError("描述原文已变化，请重新核对提案")
                if "description" in raw and description != edit.get("after"):
                    raise ValueError("提案含冲突的 description")
                description = edit.get("after")
            proposal = _proposal_from_description(skill_path.name, current, description, raw.get("rationale", raw.get("summary", "")), raw.get("evidence") or raw.get("feedback") or raw.get("feedback_reference"))
        else:
            report = _read_json(Path(args.report), "trigger report") if args.report else None
            prompt = build_prompt(skill_path.name, current, report, args.reference_file)
            if args.prompt_budget is not None and len(prompt) > args.prompt_budget:
                raise ValueError(f"prompt 超出预算（{len(prompt)} > {args.prompt_budget}），模型尚未调用")
            backend = resolve_backend(args)
            result = backend.run(prompt, cwd=skill_path, timeout_s=args.timeout)
            if result.exit_code != 0:
                raise ValueError(f"执行器退出码 {result.exit_code}: {result.stderr[:3000]}")
            data = extract_json(result.stdout)
            if data is None or not isinstance(data.get("description"), str) or not data["description"].strip():
                raise ValueError("未能从输出解析出 description")
            proposal = _proposal_from_description(skill_path.name, current, data["description"].strip(), data.get("rationale"), data.get("evidence"))
            proposal["backend"] = backend.metadata()
        iteration_dir.mkdir(parents=True, exist_ok=True)
        generated = iteration_dir / "improvement.json"
        if generated != proposal_path:
            _write_json(generated, proposal)
        (iteration_dir / "improvement.md").write_text(f"# 改进提案: {skill_path.name}\n\n- 说明: {proposal['rationale']}\n\n- 新 description: {proposal['changes'][0]['after']}\n", encoding="utf-8")
        print(f"已生成: {generated}")
        if args.prepare_candidate:
            metadata = prepare_description_candidate(skill_path, iteration_dir, proposal, proposal_path)
            print(f"已准备 candidate: {metadata['candidate_path']}")
        else:
            print("（未应用。确认后先 --prepare-candidate，再用 acceptance + --apply）")
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"improve_description failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
