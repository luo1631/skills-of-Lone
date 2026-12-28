#!/usr/bin/env python3
"""把评估输出中的技能文件落盘到 outputs/，把“文本产出”变成“实际技能文件”。

API 后端只产出文本，评分前先用本脚本把 stdout 里的文件块提取落盘，
LLM 评分与人工审查就能看到真实的 SKILL.md / scripts / evals / references 文件。

提取规则（宽容但只认明确结构）：
- 文件头形如 `### SKILL.md`、`### 文件 scripts/x.py`，后跟一个 ``` 围栏代码块
- 落盘路径必须是相对路径，禁止 .. / 绝对路径
- 落盘后自动对 outputs/ 下的技能根跑 validate_skill.py，结果写 materialize 事件进 trace

用法：
    python scripts/materialize.py <iteration-dir>
    python scripts/materialize.py <iteration-dir> --eval-id 3 --config with_skill
"""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from skillmd import parse_frontmatter
from trace import TraceLogger, load_events, run_index
from validate_skill import validate_skill
from verify_deliverable import verify_deliverable

HEADER_RE = re.compile(r"^#{2,6}\s*(?:文件\s*:?\s*)?([A-Za-z0-9_./\-]+\.\w+)\s*$")
FENCE_RE = re.compile(r"^```(\w*)\s*$")
PLACEHOLDER_CHARS = {"", "...", "…", "···", "。。。"}


def extract_files(stdout: str) -> dict[str, str]:
    """从输出文本提取 {相对路径: 内容}。"""
    files: dict[str, str] = {}
    pending: str | None = None
    in_fence = False
    buf: list[str] = []
    for line in stdout.splitlines():
        m = HEADER_RE.match(line.strip())
        if m and not in_fence:
            pending = m.group(1)
            continue
        fm = FENCE_RE.match(line.strip())
        if fm:
            if not in_fence:
                in_fence = True
                buf = []
            else:
                in_fence = False
                if pending:
                    content = "\n".join(buf)
                    # 跳过占位块（"..." 等），避免把计划文本当交付物；后续真实块会覆盖同名键
                    if content.strip() not in PLACEHOLDER_CHARS and len(content.strip()) >= 20:
                        files[pending] = content
                pending = None
            continue
        if in_fence:
            buf.append(line)
    return files


def safe_relative(path: str) -> Path | None:
    p = Path(path)
    if p.is_absolute() or ".." in p.parts:
        return None
    return p


def materialize_run(
    run_dir: Path, stdout: str, trace: TraceLogger, eval_id: int, config: str
) -> dict:
    """把一次运行的输出落盘到 run_dir/outputs/，返回摘要。"""
    files = extract_files(stdout)
    safe_files: dict[Path, str] = {}
    for raw, content in files.items():
        rel = safe_relative(raw)
        if rel is not None:
            safe_files[rel] = content

    outputs_dir = run_dir / "outputs"
    written: list[str] = []
    for rel, content in safe_files.items():
        target = outputs_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(str(rel))

    # 按 SKILL.md frontmatter 的 name 归位：validate_skill 要求目录名 = 技能名
    relocate_under_skill_name(outputs_dir)

    roots: list[str] = []
    validation: list[dict] = []
    if (outputs_dir / "SKILL.md").is_file():
        roots.append(str(outputs_dir))
    else:
        for candidate in sorted(outputs_dir.rglob("SKILL.md")):
            roots.append(str(candidate.parent))
    for root in roots:
        errors, warnings = validate_skill(Path(root))
        validation.append(
            {
                "root": root,
                "ok": errors == [],
                "errors": errors[:20],
                "warnings": warnings[:20],
            }
        )
    deliverables: list[dict] = []
    for root in roots:
        deliverables.append(verify_deliverable(Path(root)))

    summary = {
        "eval_id": eval_id,
        "config": config,
        "files": written,
        "roots": roots,
        "validation": validation,
        "deliverable": deliverables,
    }
    existing = [
        e
        for e in load_events(trace.path)
        if e.get("event") == "materialize"
        and e.get("eval_id") == eval_id
        and e.get("config") == config
        and e.get("files") == written
        and e.get("roots") == [str(r) for r in roots]
    ]
    if not existing:
        trace.log("materialize", **summary)
    return summary


def relocate_under_skill_name(outputs_dir: Path) -> None:
    """把平铺在 outputs/ 下的技能文件移到 outputs/<skill-name>/（若 name 与目录名不符）。"""
    skill_md = outputs_dir / "SKILL.md"
    if not skill_md.is_file():
        return
    try:
        fields, err = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return
    if err or not fields.get("name"):
        return
    name = fields["name"]
    if name == outputs_dir.name:
        return
    dest = outputs_dir / name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir()
    for child in list(outputs_dir.iterdir()):
        if child == dest:
            continue
        shutil.move(str(child), str(dest / child.name))


def main() -> None:
    parser = argparse.ArgumentParser(description="把评估输出落盘为实际技能文件")
    parser.add_argument("iteration_dir", help="迭代目录")
    parser.add_argument("--eval-id", type=int, help="只处理指定 eval_id")
    parser.add_argument("--config", choices=("with_skill", "without_skill"), help="只处理指定配置")
    args = parser.parse_args()

    iteration_dir = Path(args.iteration_dir)
    trace_path = iteration_dir / "trace.jsonl"
    if not trace_path.exists():
        print(f"错误: 找不到 {trace_path}")
        sys.exit(1)

    events = load_events(trace_path)
    run_ends = run_index(events)
    trace = TraceLogger(trace_path)
    total_files = 0
    done = 0
    for (rid, cfg), event in run_ends.items():
        if args.eval_id is not None and rid != args.eval_id:
            continue
        if args.config and cfg != args.config:
            continue
        eval_name = event.get("eval_name") or ""
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in str(eval_name))
        safe_name = safe_name.strip("-").strip("_") or "eval"
        run_dir = iteration_dir / f"eval-{rid}_{safe_name}" / cfg
        run_dir.mkdir(parents=True, exist_ok=True)
        summary = materialize_run(run_dir, event.get("stdout") or "", trace, rid, cfg)
        total_files += len(summary["files"])
        done += 1
        status = "落盘" if summary["files"] else "无文件"
        print(
            f"eval-{rid} [{cfg}] {status}: {', '.join(summary['files']) or '—'}"
            + (f" 校验: {len(summary['validation'])} 个技能根" if summary["validation"] else "")
        )
        if not summary["files"] and len(event.get("stdout") or "") > 20000:
            print("  ⚠ 输出超长但无文件块：疑似模型把推理/计划写进了正文（可检查 max_tokens 与 thinking）")
        for v in summary["validation"]:
            print(f"  - {v['root']}: {'通过' if v['ok'] else '未通过'} {v['errors'][:5]}")

    print(f"\n处理 {done} 次运行，共落盘 {total_files} 个文件")
    if total_files == 0:
        print("提示：没有任何可提取的文件——输出可能是计划文本而非完整技能包，这正是评分要抓的问题")


if __name__ == "__main__":
    main()
