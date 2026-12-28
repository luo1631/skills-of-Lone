#!/usr/bin/env python3
"""技能质量评审（核心）：评审评估中创建出来的技能本身，而不是评分过程。

对每个 materialize 落盘出的技能根，用 LLM（agents/skill_reviewer.md）或离线启发式
做五维评审：结构规范 / 描述触发力 / 确定性脚本 / 测试集质量 / 渐进披露。
结果写 skill_review 事件进统一 trace 流，并生成 skill_review.json / skill_review.md，
供用户（review.html）与改进代理（improve.py）消费。

用法：
    python scripts/skill_review.py <iteration-dir> --mode offline
    python scripts/skill_review.py <iteration-dir> --mode llm --provider anthropic --model deepseek-v4-flash
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from executor import add_backend_args, resolve_backend
from skillmd import MAX_BODY_LINES, MAX_DESCRIPTION_LEN, parse_frontmatter
from trace import TraceLogger, load_events
from validate_evals import validate_evals_json
from validate_skill import validate_skill

REVIEWER_MD = Path(__file__).resolve().parent.parent / "agents" / "skill_reviewer.md"
SCHEMA_VERSION = 1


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


def collect_skill_roots(iteration_dir: Path) -> list[dict]:
    """从 trace 的 materialize 事件收集技能根。"""
    trace_path = iteration_dir / "trace.jsonl"
    events = load_events(trace_path) if trace_path.exists() else []
    roots: list[dict] = []
    latest_by_run: dict[tuple, dict] = {}
    for event in events:
        if event.get("event") != "materialize":
            continue
        latest_by_run[(event.get("eval_id"), event.get("config"))] = event
    for event in latest_by_run.values():
        for root in event.get("roots", []):
            path = Path(root)
            if not (path / "SKILL.md").is_file():
                continue
            roots.append(
                {
                    "root": path,
                    "eval_id": event.get("eval_id"),
                    "config": event.get("config"),
                }
            )
    return roots


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def offline_review(root: Path) -> dict:
    """确定性启发式评审：不调用模型，用于冒烟与离线兜底。"""
    errors, warnings = validate_skill(root)
    md_text = (root / "SKILL.md").read_text(encoding="utf-8")
    fields, ferr = parse_frontmatter(md_text)
    description = str(fields.get("description", "")) if not ferr else ""
    dimensions = []

    # 1 结构规范
    dimensions.append(
        {
            "name": "结构规范",
            "passed": errors == [],
            "score": 5 if errors == [] else 1,
            "evidence": f"validate_skill 错误 {len(errors)} 条" if errors else "validate_skill 通过",
            "issues": errors[:10],
            "suggestions": ["修复上述校验错误"] if errors else [],
        }
    )

    # 2 描述触发力
    desc_ok = (
        not ferr
        and bool(description)
        and has_cjk(description)
        and any(ch.isascii() and ch.isalpha() for ch in description)
        and len(description) <= MAX_DESCRIPTION_LEN
    )
    dimensions.append(
        {
            "name": "描述触发力",
            "passed": desc_ok,
            "score": 5 if desc_ok else 1,
            "evidence": f"description={description[:80]!r}" if description else "description 缺失",
            "issues": [] if desc_ok else ["缺中文或英文关键词 / 超长 / 为空"],
            "suggestions": ["补充中英双语触发词与具体场景"] if not desc_ok else [],
        }
    )

    # 3 确定性脚本
    scripts_dir = root / "scripts"
    has_scripts = scripts_dir.is_dir() and any(scripts_dir.iterdir())
    dimensions.append(
        {
            "name": "确定性脚本",
            "passed": has_scripts,
            "score": 5 if has_scripts else 1,
            "evidence": "scripts/ 存在且有文件" if has_scripts else "scripts/ 缺失或为空",
            "issues": [] if has_scripts else ["确定性任务没有脚本支撑"],
            "suggestions": ["为确定性任务补充 scripts/ 脚本并写明调用方式"] if not has_scripts else [],
        }
    )

    # 4 测试集质量
    evals_path = root / "evals" / "evals.json"
    evals_ok = False
    evals_errors: list[str] = []
    if evals_path.is_file():
        evals_errors, _ = validate_evals_json(evals_path, skill_name=fields.get("name"))
        evals_ok = evals_errors == []
    if not evals_path.is_file():
        evidence = "evals/evals.json 缺失"
    elif evals_errors:
        evidence = f"evals/evals.json 错误 {len(evals_errors)} 条"
    else:
        evidence = "evals/evals.json 通过校验"
    dimensions.append(
        {
            "name": "测试集质量",
            "passed": evals_ok,
            "score": 5 if evals_ok else 1,
            "evidence": evidence,
            "issues": evals_errors[:10],
            "suggestions": ["补充/修正 evals/evals.json 并跑 validate_evals"] if not evals_ok else [],
        }
    )

    # 5 渐进披露
    lines = md_text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    body_lines = len(lines) - end - 1 if end is not None else len(lines)
    body_ok = body_lines <= MAX_BODY_LINES
    dimensions.append(
        {
            "name": "渐进披露",
            "passed": body_ok,
            "score": 5 if body_ok else 1,
            "evidence": f"正文 {body_lines} 行（建议 ≤ {MAX_BODY_LINES}）",
            "issues": [] if body_ok else ["正文过长"],
            "suggestions": ["把细节移入 references/"] if not body_ok else [],
        }
    )

    overall_score = round(sum(d["score"] for d in dimensions) / len(dimensions), 2)
    return {
        "dimensions": dimensions,
        "overall": {
            "score": overall_score,
            "strengths": [d["name"] for d in dimensions if d["passed"]],
            "weaknesses": [d["name"] for d in dimensions if not d["passed"]],
            "priority_fixes": [
                s
                for d in dimensions
                if not d["passed"]
                for s in d["suggestions"]
            ],
        },
        "summary": (
            f"离线评审总分 {overall_score}/5，"
            f"{len([d for d in dimensions if d['passed']])}/{len(dimensions)} 个维度通过"
        ),
        "mode": "offline",
    }


def build_llm_prompt(root: Path, reference_files: list[Path] | None = None) -> str:
    reviewer = REVIEWER_MD.read_text(encoding="utf-8")
    lines = [
        "你是技能质量评审员。请严格按以下指令工作：",
        "",
        reviewer,
        "",
        "## 技能目录树",
    ]
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(root)
        lines.append(f"- {rel}（{path.stat().st_size} bytes）")
    lines += ["", "## 文件内容"]
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines += ["", f"### {rel}", "", "```", content, "```"]
    for reference in reference_files or []:
        if not reference.is_file() or reference.is_symlink():
            raise ValueError(f"reference-file 不存在: {reference}")
        lines += ["", f"### 参考资源（完整）：{reference}", "", "```", reference.read_text(encoding="utf-8"), "```"]
    lines.append("")
    lines.append("只输出 JSON。")
    return "\n".join(lines)


def render_markdown(review: dict, source: str) -> str:
    overall = review.get("overall", {})
    lines = [f"# 技能质量评审: {source}", ""]
    lines.append(f"- 模式: {review.get('mode')}")
    lines.append(f"- 总分: {overall.get('score', '—')} / 5")
    lines.append(f"- 总结: {review.get('summary', '')}")
    lines.append("")
    lines.append("| 维度 | 结果 | 得分 | 证据 |")
    lines.append("|---|---|---|---|")
    for d in review.get("dimensions", []):
        mark = "PASS" if d.get("passed") else "FAIL"
        lines.append(
            f"| {d.get('name')} | {mark} | {d.get('score', '—')} "
            f"| {str(d.get('evidence', '')).replace('|', '\\|')} |"
        )
    lines.append("")
    lines.append("## 优点")
    for s in overall.get("strengths", []):
        lines.append(f"- {s}")
    lines.append("")
    lines.append("## 短板")
    for w in overall.get("weaknesses", []):
        lines.append(f"- {w}")
    lines.append("")
    lines.append("## 优先修复")
    for fix in overall.get("priority_fixes", []):
        lines.append(f"- {fix}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="评审评估中创建出来的技能质量")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--mode", choices=("llm", "offline"), default="llm")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--retries", type=int, default=2, help="JSON 解析失败时的重试次数")
    parser.add_argument("--candidate-path", type=Path, help="直接评审持久化 candidate（仅 offline 诊断）")
    parser.add_argument("--reviewer-id", default="offline-diagnostic-reviewer")
    parser.add_argument("--implementer-id", default="candidate-author")
    parser.add_argument("--reference-file", action="append", type=Path, default=[])
    parser.add_argument("--prompt-budget", "--max-prompt-chars", dest="prompt_budget", type=int)
    add_backend_args(parser)
    args = parser.parse_args()
    if args.prompt_budget is not None and args.prompt_budget <= 0:
        parser.error("--prompt-budget 必须是有限正数")
    args.reference_file = [reference.resolve() for reference in args.reference_file]

    iteration_dir = Path(args.iteration_dir)
    trace_path = iteration_dir / "trace.jsonl"
    if args.candidate_path:
        if args.mode != "offline":
            raise ValueError("direct candidate 只支持 offline 诊断")
        candidate = args.candidate_path.resolve()
        if not (candidate / "SKILL.md").is_file():
            raise ValueError(f"candidate 缺少 SKILL.md: {candidate}")
        if args.reviewer_id == args.implementer_id:
            raise ValueError("reviewer_id 与 implementer_id 必须不同")
        try:
            from skill_manifest import content_manifest
            candidate_digest = content_manifest(candidate, profile="source")["digest"]
        except (ImportError, OSError, ValueError) as exc:
            raise ValueError(f"无法计算 candidate digest: {exc}") from exc
        report = offline_review(candidate)
        findings = [issue for dimension in report["dimensions"] for issue in dimension.get("issues", [])]
        evidence = [f"offline diagnostic candidate digest: {candidate_digest}", report.get("summary", "")]
        review = {"schema_version": SCHEMA_VERSION, "skill_name": candidate.name, "candidate_path": str(candidate),
                  "candidate_digest": candidate_digest, "reviewer_id": args.reviewer_id,
                  "implementer_id": args.implementer_id, "status": "passed" if not findings else "failed",
                  "findings": findings, "evidence": evidence, "reviewed_at": datetime.now(timezone.utc).isoformat(),
                  "mode": "offline", "diagnostic": True, "overall": report.get("overall", {}), "summary": report.get("summary", "")}
        iteration_dir.mkdir(parents=True, exist_ok=True)
        (iteration_dir / "skill_review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (iteration_dir / "skill_review.md").write_text(render_markdown(report, f"candidate:{candidate}"), encoding="utf-8")
        print(f"已生成离线诊断评审: {iteration_dir / 'skill_review.json'}")
        return
    roots = collect_skill_roots(iteration_dir)
    if not roots:
        reasons = []
        if trace_path.exists():
            events = load_events(trace_path)
            types = {
                e.get("skill_type")
                for e in events
                if e.get("event") == "run_start" and e.get("skill_type")
            }
            non_reviewable = sorted(
                t for t in types if t in {"design", "engineering", "document", "data"}
            )
            if non_reviewable:
                reasons.append(
                    "技能类型为 " + "/".join(non_reviewable)
                    + "：该类技能的评估产出不是技能目录，skill_review 仅评审技能类产出"
                )
        if reasons:
            trace = TraceLogger(trace_path)
            trace.log(
                "skill_review", status="skipped", reason="; ".join(reasons), roots=[]
            )
            print(f"提示: {reasons[0]}；已记录跳过事件（评分与聚合不受影响）")
        else:
            print("提示: 没有落盘的技能可评审（先运行 materialize.py；无文件说明没有实际交付物）")
        return

    trace = TraceLogger(trace_path)
    reports: list[dict] = []
    failed: list[dict] = []
    for entry in roots:
        root = entry["root"]
        source = f"eval-{entry['eval_id']}-{entry['config']}"
        if args.mode == "offline":
            review = offline_review(root)
        else:
            backend = resolve_backend(args)
            prompt = build_llm_prompt(root, args.reference_file)
            if args.prompt_budget is not None and len(prompt) > args.prompt_budget:
                raise ValueError(f"prompt 超出预算（{len(prompt)} > {args.prompt_budget}），模型尚未调用")
            data = None
            result = None
            for attempt in range(args.retries + 1):
                if attempt > 0:
                    prompt += (
                        "\n\n注意：你上次没有返回合法 JSON。"
                        "请只输出一个 JSON 对象，不要 markdown 围栏、不要任何其他文字。"
                    )
                result = backend.run(prompt, cwd=root, timeout_s=args.timeout)
                if result.exit_code != 0:
                    print(f"错误: 执行器退出码 {result.exit_code}（{root}）")
                    print(result.stderr[:2000])
                    break
                data = extract_json(result.stdout)
                if data is not None and "dimensions" in data:
                    break
            if data is None or "dimensions" not in data:
                print(f"警告: 未能解析出 dimensions（{root}），跳过该技能")
                if result:
                    print(result.stdout[:2000])
                failed.append({"source": source, "root": str(root)})
                continue
            review = data
            review["mode"] = "llm"
            review["backend"] = backend.metadata()

        trace.log(
            "skill_review",
            skill_root=str(root),
            eval_id=entry["eval_id"],
            config=entry["config"],
            mode=review.get("mode"),
            backend=review.get("backend"),
            summary=review.get("summary", ""),
            dimensions=review.get("dimensions", []),
            overall=review.get("overall", {}),
        )
        reports.append({"source": source, "review": review})

    out_json = {
        "reports": [
            {"source": r["source"], "review": r["review"]} for r in reports
        ]
    }
    (iteration_dir / "skill_review.json").write_text(
        json.dumps(out_json, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_lines = []
    for r in reports:
        md_lines.append(render_markdown(r["review"], r["source"]))
        md_lines.append("")
    (iteration_dir / "skill_review.md").write_text(
        "\n".join(md_lines), encoding="utf-8"
    )
    print(f"已生成: {iteration_dir / 'skill_review.json'}")
    print(f"已生成: {iteration_dir / 'skill_review.md'}")
    if failed:
        print(f"警告: {len(failed)} 个技能评审失败被跳过: {[f['source'] for f in failed]}")
    for r in reports:
        overall = r["review"].get("overall", {})
        print(
            f"{r['source']}: 总分 {overall.get('score', '—')}/5 | "
            + ", ".join(d.get("name", "") for d in r["review"].get("dimensions", []) if not d.get("passed"))
            or "全部通过"
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[已中断] 本次评审已停止。")
        sys.exit(130)
    except (OSError, ValueError) as exc:
        print(f"skill_review failed: {exc}", file=sys.stderr)
        sys.exit(2)
