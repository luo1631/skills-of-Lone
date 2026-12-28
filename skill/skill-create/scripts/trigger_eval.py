#!/usr/bin/env python3
"""描述触发评估：核对给定目录下的技能选用自报。

可对照相邻技能。有效的 SKILLS_USED 自报用于计算检出率；
原始输出另供复核读取证据和实际交付。

用法：
    python scripts/trigger_eval.py ../my-skill \
        --queries ../my-skill/evals/trigger.json \
        --executor "codex exec --json" --executor-mode arg --runs 3
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from eval_runner import stage_skill_materials
from executor import add_backend_args, json_records, resolve_backend
from skill_manifest import content_manifest
from skill_transaction import atomic_write
from skillmd import parse_frontmatter
from trace import TokenBudget, TraceLogger, add_run_limit_args, validate_run_limits

_SKILLS_USED_RE = re.compile(r"SKILLS_USED[ \t]*[:：][ \t]*(.*)", re.IGNORECASE)
REPORT_SCHEMA = 2
VALID_STATUSES = ("used", "not_used")
STATUSES = (*VALID_STATUSES, "report_missing", "report_invalid", "execution_failed")


def read_description(skill_path: Path) -> tuple[str, str]:
    text = (skill_path / "SKILL.md").read_text(encoding="utf-8")
    fields, err = parse_frontmatter(text)
    if err:
        print(f"错误: {skill_path}/SKILL.md {err}")
        sys.exit(1)
    if not fields.get("description"):
        print(f"错误: {skill_path}/SKILL.md 缺少 description")
        sys.exit(1)
    return fields["description"], text


def query_id(item: dict, position: int):
    return item["id"] if item.get("id") is not None else position


def validate_trigger_set(
    data: dict, skill_name: str | None = None
) -> tuple[list[str], list[str]]:
    """校验触发查询集，返回 (错误列表, 警告列表)。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(data, dict):
        return ["trigger.json 顶层必须是 JSON 对象"], []

    if (
        "skill_name" not in data
        or not isinstance(data["skill_name"], str)
        or not data["skill_name"].strip()
    ):
        errors.append("缺少 skill_name（字符串，必须等于技能的 name）")
    elif skill_name and data["skill_name"] != skill_name:
        errors.append(
            f"skill_name（{data['skill_name']!r}）与技能 name（{skill_name!r}）不一致"
        )

    queries = data.get("queries")
    if not isinstance(queries, list) or not queries:
        errors.append("queries 必须是包含至少 1 条查询的数组")

    true_count = false_count = 0
    seen_ids: set = set()
    if isinstance(queries, list):
        for idx, item in enumerate(queries):
            prefix = f"queries[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} 必须是对象")
                continue
            qid = query_id(item, idx + 1)
            if type(qid) is not int:
                errors.append(f"{prefix}.id 必须是整数（可选）")
            elif qid in seen_ids:
                errors.append(f"{prefix}.id 与显式或默认编号重复: {qid}")
            else:
                seen_ids.add(qid)
            if not isinstance(item.get("query"), str) or not item["query"].strip():
                errors.append(f"{prefix}.query 必须是非空字符串")
            if not isinstance(item.get("should_trigger"), bool):
                errors.append(f"{prefix}.should_trigger 必须是布尔值")
            elif item["should_trigger"]:
                true_count += 1
            else:
                false_count += 1

    if true_count == 0:
        errors.append("queries 中应触发（should_trigger=true）的查询为 0，至少需要一条")
    elif true_count < 5:
        warnings.append(f"应触发查询只有 {true_count} 条，检查易混淆的任务是否覆盖")
    if false_count == 0:
        errors.append("queries 中不应触发（should_trigger=false）的查询为 0，至少需要一条")
    elif false_count < 5:
        warnings.append(f"不应触发查询只有 {false_count} 条，检查易混淆的任务是否覆盖")
    return errors, warnings


def parse_skills_used(stdout: str) -> list[str] | None:
    """Read the footer of the final reply, including supported JSON CLI output."""
    reply = stdout
    for record in json_records(stdout):
        item = record.get("item")
        if record.get("type") == "item.completed" and isinstance(item, dict):
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                reply = item["text"]
        elif record.get("type") == "result" and isinstance(record.get("result"), str):
            reply = record["result"]
    lines = reply.rstrip().splitlines()
    match = _SKILLS_USED_RE.fullmatch(lines[-1].strip()) if lines else None
    if match is None:
        return None
    raw = match.group(1).strip().lower()
    if raw == "none":
        return []
    return [part.strip() for part in re.split(r"[,，]", raw)]


def build_trigger_prompt(
    skill_name: str, description: str, query: str, *,
    additional: dict[str, str] | None = None, staged: bool = False,
) -> str:
    # The target must not be identifiable by its position in a shared catalog.
    skills = {skill_name: description, **(additional or {})}
    lines = ["可用技能目录："]
    for name, desc in sorted(skills.items()):
        entry = f"- {name}：{desc}"
        if staged:
            entry += f"（入口 {name}/SKILL.md）"
        lines.append(entry)
    lines.append("只在任务需要时选用目录中的技能。")
    if staged:
        lines.append("选用后读取该技能入口，按需查阅副本资源，保持技能副本只读。")
    lines.extend([
        "",
        f"用户任务：{query}",
        "",
        "完成任务后，在最终回复最后单独一行报告 SKILLS_USED: <目录中的技能名，以逗号分隔；未使用则 none>",
    ])
    return "\n".join(lines)


def run_status(stdout: str, exit_code: int, target: str, catalog: dict[str, str]) -> tuple[str, bool | None, list[str] | None]:
    if exit_code != 0:
        return "execution_failed", None, None
    used = parse_skills_used(stdout)
    if used is None:
        return "report_missing", None, None
    if any(name not in catalog for name in used) or len(set(used)) != len(used):
        return "report_invalid", None, used
    triggered = target in used
    return ("used" if triggered else "not_used"), triggered, used


def write_json(path: Path, record: dict) -> None:
    atomic_write(path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def read_cached_run(run_dir: Path, identity: str, target: str, catalog: dict[str, str]) -> dict | None:
    try:
        record = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or (
            record.get("schema_version") != REPORT_SCHEMA
            or record.get("execution_identity") != identity
            or record.get("status") not in VALID_STATUSES
            or record.get("exit_code") != 0
        ):
            return None
        stream = (run_dir / "stdout.txt").read_bytes()
        if hashlib.sha256(stream).hexdigest() != record.get("stdout_sha256"):
            return None
        expected = run_status(stream.decode("utf-8"), 0, target, catalog)
        if (record.get("status"), record.get("triggered"), record.get("skills_used")) == expected:
            return record
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        pass
    return None


def trigger_rate(hits: int, count: int) -> float | None:
    return round(hits / count, 2) if count else None


def render_markdown(report: dict) -> str:
    meta = report["metadata"]
    summary = report["summary"]
    lines = [f"# 触发评估: {meta['skill_name']}", ""]
    lines.append(f"- 查询集: {meta['queries_file']}")
    lines.append(f"- 每查询运行: {meta['runs_per_query']} 次")
    lines.append(f"- 同时展示: {', '.join(meta['offered_skills'])}")
    lines.append(f"- 有效 / 尝试 / 计划: {summary['valid_runs']} / {summary['attempted_runs']} / {summary['planned_runs']}")
    lines.append(f"- 状态计数: {summary['status_counts']}")
    lines.append(
        f"- recall={summary['recall']} / "
        f"false_positive_rate={summary['false_positive_rate']} / "
        f"overall={summary['overall_trigger_rate']}"
    )
    lines.append("")
    lines.append("比率以有效自报为分母。各次 stdout/stderr 供人工核对读取和交付。")
    lines.append("")
    lines.append("| id | 应触发 | 触发率 | 触发 / 有效 / 尝试 | 查询 |")
    lines.append("|---|---|---|---|---|")
    for r in report["results"]:
        flag = "是" if r["should_trigger"] else "否"
        query = " ".join(r["query"].splitlines()).replace("|", r"\|")
        lines.append(f"| {r['query_id']} | {flag} | {r['trigger_rate']} | "
                     f"{r['triggered_count']} / {r['valid_runs']} / {r['runs']} | {query} |")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="描述触发评估")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument("--queries", required=True, help="触发查询集 JSON（evals/trigger.json）")
    parser.add_argument("--also-offer", action="append", type=Path, default=[], metavar="SKILL_PATH",
                        help="同时展示的相邻技能目录，可以重复指定")
    add_backend_args(parser)
    parser.add_argument("--runs", type=int, default=3, help="每条查询运行次数（默认 3）")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--workspace", help="工作区目录（默认 <技能目录父级>/<技能名>-workspace）")
    parser.add_argument("--iteration", type=int, default=1)
    parser.add_argument("--skip-existing", action="store_true")
    add_run_limit_args(parser)
    parser.add_argument("--dry-run", action="store_true", help="只列出计划，不实际执行")
    parser.add_argument("--step", action="store_true", help="每跑完一条暂停，询问是否继续（交互干预点）")
    args = parser.parse_args()
    validate_run_limits(parser, args)
    if args.runs <= 0 or args.timeout <= 0 or args.iteration <= 0:
        parser.error("--runs、--timeout 和 --iteration 必须为正整数")
    if args.backend == "api" and args.max_tokens <= 0:
        parser.error("--max-tokens 必须为正整数")

    skill_path = Path(args.skill_path).resolve()
    skill_name = skill_path.name
    skill_paths = {}
    catalog = {}
    staged = bool(args.also_offer) and args.backend == "cli"
    catalog_materials = {}
    for path in [skill_path, *args.also_offer]:
        path = path.resolve()
        name = path.name
        if name in skill_paths:
            parser.error(f"重复提供技能 {name}")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            parser.error(f"技能目录名无效: {name}")
        try:
            catalog[name], _ = read_description(path)
            if staged:
                catalog_materials[name] = content_manifest(path, "runtime")["digest"]
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        skill_paths[name] = path
    catalog = dict(sorted(catalog.items()))
    description = catalog[skill_name]
    additional = {name: desc for name, desc in catalog.items() if name != skill_name}

    queries_path = Path(args.queries)
    try:
        data = json.loads(queries_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, FileNotFoundError) as exc:
        print(f"错误: 无法读取查询集 {queries_path}: {exc}")
        sys.exit(1)
    errors, warnings = validate_trigger_set(data, skill_name=skill_name)
    for item in warnings:
        print(f"警告: {item}")
    if errors:
        print("查询集校验失败:")
        for item in errors:
            print(f"  - {item}")
        sys.exit(1)

    queries = data["queries"]
    workspace = (
        Path(args.workspace)
        if args.workspace
        else skill_path.parent / "evaluations" / skill_name
    )
    trigger_dir = workspace / f"iteration-{args.iteration}" / "trigger"
    total_runs = len(queries) * args.runs

    print(f"技能: {skill_name}  |  查询: {len(queries)}  |  每查询 {args.runs} 次")
    print(f"工作区: {trigger_dir}")
    print(f"同时展示: {', '.join(catalog)}")
    if args.stop_after_tokens is not None:
        print(f"累计用量停止阈值: {args.stop_after_tokens} tokens（调用后判断，缺用量即停止后续）")
    if args.max_runs:
        print(f"运行上限: {args.max_runs} 次")
    print(f"计划运行: {total_runs} 次")
    print()

    if args.dry_run:
        print("[dry-run] 只列出计划，不实际执行：")
        for idx, item in enumerate(queries, start=1):
            qid = query_id(item, idx)
            print(f"  - q{qid} x{args.runs}（应触发={item['should_trigger']}）")
        print("\n[dry-run] 结束，未消耗任何调用。")
        return

    try:
        backend = resolve_backend(args)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"执行器: {backend.describe()}")
    backend_meta = backend.metadata()
    trace = TraceLogger(trigger_dir / "trace.jsonl")
    budget = TokenBudget(args.stop_after_tokens)
    results = []
    run_index = 0
    reused = 0
    stopped_reason = None
    for position, item in enumerate(queries, start=1):
        qid = query_id(item, position)
        prompt = build_trigger_prompt(skill_name, description, item["query"], additional=additional, staged=staged)
        attempts = []
        for run_no in range(1, args.runs + 1):
            run_dir = trigger_dir / f"query-{qid}" / f"run-{run_no}"
            inputs = {
                "schema_version": REPORT_SCHEMA,
                "target": skill_name,
                "query_id": qid,
                "run": run_no,
                "should_trigger": item["should_trigger"],
                "prompt": prompt,
                "backend": backend_meta,
                "timeout_s": args.timeout,
                "skill_materials": catalog_materials,
            }
            identity = hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            cached = read_cached_run(run_dir, identity, skill_name, catalog) if args.skip_existing else None
            if cached is not None:
                attempts.append(cached)
                reused += 1
                trace.log("run_skip", query_id=qid, run=run_no, reason="matching_result", execution_identity=identity)
                continue
            if stopped_reason:
                continue
            if budget.stopped:
                stopped_reason = budget.reason()
                continue
            if args.max_runs and run_index >= args.max_runs:
                stopped_reason = f"运行次数达到上限（{args.max_runs}）"
                continue
            run_dir.mkdir(parents=True, exist_ok=True)
            cwd = run_dir
            if staged:
                cwd = run_dir / f"execution-{identity[:16]}"
                for name, path in skill_paths.items():
                    stage_skill_materials(path, cwd, directory_name=name)
            run_index += 1
            (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
            print(f"[{run_index}/{total_runs}] q{qid} run-{run_no} ...", end="", flush=True)
            trace.log("run_start", query_id=qid, run=run_no, backend=backend.kind,
                      query=item["query"][:200], execution_identity=identity)
            started = datetime.now(timezone.utc)
            result = backend.run(prompt, cwd=cwd, timeout_s=args.timeout)
            finished = datetime.now(timezone.utc)
            stream = result.stdout.encode("utf-8")
            (run_dir / "stdout.txt").write_bytes(stream)
            (run_dir / "stderr.txt").write_text(result.stderr, encoding="utf-8")
            status, triggered, used = run_status(result.stdout, result.exit_code, skill_name, catalog)
            budget.consume(result.tokens)
            print(f" {status} exit={result.exit_code} {result.duration_ms}ms")
            run_result = {
                "schema_version": REPORT_SCHEMA,
                "execution_identity": identity,
                "stdout_sha256": hashlib.sha256(stream).hexdigest(),
                "status": status,
                "triggered": triggered,
                "skills_used": used,
                "exit_code": result.exit_code,
                "tokens": result.tokens,
                "duration_ms": result.duration_ms,
                "actual_read": "unknown",
            }
            timing = {
                "total_tokens": result.tokens,
                "duration_ms": result.duration_ms,
                "total_duration_seconds": round(result.duration_ms / 1000, 1),
                "executor_start": started.isoformat(),
                "executor_end": finished.isoformat(),
            }
            write_json(run_dir / "timing.json", timing)
            write_json(run_dir / "result.json", run_result)
            trace.log("run_end", query_id=qid, run=run_no, **run_result, **budget.metadata())
            attempts.append(run_result)
            if args.step and not budget.stopped and (args.max_runs is None or run_index < args.max_runs):
                answer = input("继续下一项？[回车=继续 / n=停止 / q=退出] ").strip().lower()
                if answer in ("n", "q"):
                    stopped_reason = "用户选择停止" if answer == "n" else "用户选择退出"

        counts = Counter(attempt["status"] for attempt in attempts)
        valid = counts["used"] + counts["not_used"]
        results.append(
            {
                "query_id": qid,
                "query": item["query"],
                "should_trigger": item["should_trigger"],
                "runs": len(attempts),
                "valid_runs": valid,
                "triggered_count": counts["used"],
                "trigger_rate": trigger_rate(counts["used"], valid),
                "run_triggered": [attempt["triggered"] for attempt in attempts],
                "status_counts": {status: counts[status] for status in STATUSES},
            }
        )
    stopped_reason = stopped_reason or budget.reason()
    if stopped_reason:
        print(f"\n[已停止] {stopped_reason}")
        trace.log("run_stop", reason=stopped_reason, **budget.metadata())

    true_runs = sum(r["valid_runs"] for r in results if r["should_trigger"])
    false_runs = sum(r["valid_runs"] for r in results if not r["should_trigger"])
    true_hits = sum(r["triggered_count"] for r in results if r["should_trigger"])
    false_hits = sum(r["triggered_count"] for r in results if not r["should_trigger"])
    report = {
        "metadata": {
            "schema_version": REPORT_SCHEMA,
            "skill_name": skill_name,
            "description": description,
            "offered_skills": catalog,
            "staged_skill_materials": catalog_materials,
            "read_evidence": "unverified; consult raw execution output",
            "queries_file": str(queries_path),
            "executor": backend.describe(),
            "backend_metadata": backend_meta,
            "timeout_s": args.timeout,
            "runs_per_query": args.runs,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        "results": results,
        "summary": {
            "should_trigger_queries": sum(1 for r in results if r["should_trigger"]),
            "recall": trigger_rate(true_hits, true_runs),
            "should_not_trigger_queries": sum(1 for r in results if not r["should_trigger"]),
            "false_positive_rate": trigger_rate(false_hits, false_runs),
            "overall_trigger_rate": trigger_rate(true_hits + false_hits, true_runs + false_runs),
            "planned_runs": total_runs,
            "attempted_runs": run_index + reused,
            "valid_runs": true_runs + false_runs,
            "positive_valid_runs": true_runs,
            "negative_valid_runs": false_runs,
            "new_runs": run_index,
            "reused_runs": reused,
            "status_counts": {status: sum(r["status_counts"][status] for r in results) for status in STATUSES},
            "stop_reason": stopped_reason,
            **budget.metadata(),
        },
    }
    report_path = trigger_dir / "trigger_report.json"
    write_json(report_path, report)
    atomic_write(trigger_dir / "trigger_report.md", render_markdown(report).encode("utf-8"))

    summary = report["summary"]
    print(f"\n已生成: {report_path}")
    print(
        f"recall={summary['recall']} "
        f"false_positive_rate={summary['false_positive_rate']} "
        f"overall={summary['overall_trigger_rate']}"
    )
    for r in results:
        mark = ""
        if r["trigger_rate"] is None:
            mark = " [无有效结果]"
        elif r["trigger_rate"] == 0 and r["should_trigger"]:
            mark = " [漏触发]"
        elif r["trigger_rate"] > 0 and not r["should_trigger"]:
            mark = " [误触发]"
        print(
            f"  q{r['query_id']}: 应触发={r['should_trigger']} "
            f"触发率={r['trigger_rate']}{mark}"
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[已中断] 用户按 Ctrl+C，本次运行已停止（执行器会清理进程树）。")
        sys.exit(130)
