#!/usr/bin/env python3
"""自检脚本：验证 skill-create 核心组件（纯标准库，无外部依赖）。

覆盖：技能校验、CLI 后端、API 后端 key 解析、max_tokens、超时进程树清理、
     Windows 路径分词、令牌预算、追踪日志。

用法：
    python scripts/selftest.py
    python scripts/selftest.py --contract-only  # 仅创建 / 校验 / 分发，无模型调用
    python scripts/selftest.py --scoring-only   # 仅评分边界，后端为本地假实现
"""

import argparse
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import traceback
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import grade as grade_module
import eval_runner as eval_runner_module
from executor import ApiBackend, CliBackend, RunResult, parse_executor
from trace import TokenBudget, TraceLogger, grade_index, load_events, score_index
from validate_skill import validate_skill
from validate_evals import validate_evals_json
from verify_deliverable import verify_deliverable
from openai_yaml import validate_file as validate_openai_yaml, validate_interface

SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def check(name: str, fn) -> bool:
    try:
        ok, detail = fn()
    except Exception as exc:
        ok, detail = False, f"异常: {exc!r}\n{traceback.format_exc()}"
    mark = "PASS" if ok else "FAIL"
    suffix = f"  -- {detail}" if detail and not ok else ""
    print(f"[{mark}] {name}{suffix}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--contract-only", action="store_true", help="仅检查创建、校验、分发约定")
    selection.add_argument("--adapter-only", action="store_true", help="仅检查 agents/openai.yaml 适配器契约")
    selection.add_argument("--scoring-only", action="store_true", help="仅检查评分边界，不调用模型")
    selection.add_argument("--recovery-only", action="store_true", help="仅检查写回与安装恢复，使用临时目录")
    selection.add_argument("--lifecycle-only", action="store_true", help="仅检查内容身份与候选验收闭环")
    args = parser.parse_args()
    results: list[bool] = []

    def validate_skill_creator():
        errors, _ = validate_skill(SKILLS_ROOT / "skill-create")
        return errors == [], "; ".join(errors)

    def cli_echo():
        backend = CliBackend(["cmd", "/c", "echo", "hello"], task_via="stdin")
        result = backend.run("x", cwd=Path("."))
        return result.exit_code == 0 and "hello" in result.stdout, (
            f"exit={result.exit_code} stdout={result.stdout.strip()!r}"
        )

    def cli_timeout_kill():
        backend = CliBackend([PYTHON, "-c", "import time; time.sleep(30)"], task_via="stdin")
        start = time.time()
        result = backend.run("x", cwd=Path("."), timeout_s=2)
        elapsed = time.time() - start
        ok = result.exit_code == 124 and "已终止进程树" in result.stderr and elapsed < 8
        return ok, f"exit={result.exit_code} elapsed={elapsed:.1f}s"

    def api_key_resolution():
        # Use process-local dummy values so the selftest never depends on or
        # reads a user's real API credentials.
        with patch.dict(
            os.environ,
            {
                "ANTHROPIC_AUTH_TOKEN": "selftest-dummy",
                "DEEPSEEK_API_KEY": "selftest-dummy",
            },
            clear=True,
        ):
            anthropic = ApiBackend("anthropic")
            deepseek = ApiBackend("deepseek")
            return (
                anthropic.api_key == "selftest-dummy"
                and anthropic.max_tokens == 32768
                and deepseek.api_key == "selftest-dummy"
                and deepseek.provider == "deepseek"
            ), f"anthropic_key={bool(anthropic.api_key)} max_tokens={anthropic.max_tokens}"

    def backend_metadata_api():
        meta = ApiBackend("anthropic", model="test-model").metadata()
        ok = (
            meta["kind"] == "api"
            and meta["model"] == "test-model"
            and meta.get("provider") == "anthropic"
            and "api_key" not in meta
            and "api_key_set" in meta
        )
        return ok, repr(meta)

    def backend_metadata_cli():
        meta = CliBackend(["codex", "exec"], task_via="arg").metadata()
        return meta == {"kind": "cli", "command": ["codex", "exec"], "task_via": "arg"}, repr(meta)

    def eval_runner_records_backend():
        with tempfile.TemporaryDirectory() as tmp:
            run = run_script(
                "eval_runner.py",
                str(SKILLS_ROOT / "skill-create"),
                "--workspace", tmp,
                "--backend", "cli",
                "--executor", "cmd /c echo done",
                "--max-runs", "1",
                "--configs", "with_skill",
            )
            if run.returncode != 0:
                return False, run.stderr.strip()
            trace_path = Path(tmp) / "iteration-1" / "trace.jsonl"
            if not trace_path.exists():
                return False, "trace.jsonl 未生成"
            events = load_events(trace_path)
            metas = [e.get("backend_meta") for e in events if e.get("event") == "run_end"]
            ok = bool(metas) and isinstance(metas[0], dict) and metas[0].get("kind") == "cli"
            return ok, f"run_end backend_meta={metas[:1]}"

    def eval_runner_prepare_contract():
        """dry-run/prepare-only 不解析后端，并冻结可评分的准备材料。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-skill"
            (root / "evals").mkdir(parents=True)
            (root / "fixtures").mkdir()
            (root / "references").mkdir()
            (root / "agents").mkdir()
            (root / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: demo\n---\n\n# Demo\n", encoding="utf-8"
            )
            (root / "fixtures" / "input.txt").write_text("INPUT", encoding="utf-8")
            (root / "references" / "guide.md").write_text("GUIDE", encoding="utf-8")
            (root / "agents" / "helper.md").write_text("HELPER", encoding="utf-8")
            (root / "evals" / "evals.json").write_text(json.dumps({
                "skill_name": "demo-skill",
                "evals": [{
                    "id": 1, "name": "demo", "prompt": "处理输入",
                    "expected_output": "stdout", "files": ["fixtures/input.txt"],
                    "reference_files": ["references/guide.md"],
                    "expectations": ["输出结果"],
                }],
            }), encoding="utf-8")
            dry = run_script(
                "eval_runner.py", str(root), "--workspace", str(Path(tmp) / "dry"),
                "--backend", "cli", "--configs", "with_skill,without_skill", "--dry-run",
            )
            if dry.returncode != 0 or (Path(tmp) / "dry").exists():
                return False, f"dry-run 写入目录或失败: {dry.stdout}{dry.stderr}"
            prepared_root = Path(tmp) / "prepared"
            prepared = run_script(
                "eval_runner.py", str(root), "--workspace", str(prepared_root),
                "--backend", "api", "--configs", "with_skill,without_skill", "--prepare-only",
            )
            if prepared.returncode != 0:
                return False, prepared.stdout + prepared.stderr
            with_dir = prepared_root / "iteration-1" / "eval-1_demo" / "with_skill"
            without_dir = prepared_root / "iteration-1" / "eval-1_demo" / "without_skill"
            manifest = json.loads((with_dir / "material-manifest.json").read_text(encoding="utf-8"))
            baseline = json.loads((without_dir / "material-manifest.json").read_text(encoding="utf-8"))
            staged = with_dir / "skill_materials"
            frozen_item, frozen_error = grade_module.validate_frozen_run(with_dir, 1, None)
            tampered_manifest = copy.deepcopy(manifest)
            tampered_manifest["skill_sha256"] = "0" * 64
            (with_dir / "material-manifest.json").write_text(
                json.dumps(tampered_manifest), encoding="utf-8"
            )
            _, tamper_error = grade_module.validate_frozen_run(with_dir, 1, None)
            (with_dir / "material-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            ok = (
                (with_dir / "prompt.txt").is_file()
                and (with_dir / "grader-input.json").is_file()
                and (with_dir / "inputs" / "fixtures" / "input.txt").is_file()
                and (staged / "SKILL.md").is_file()
                and not (staged / "evals").exists()
                and any(m["path"] == "skill_materials/SKILL.md" and m["provided_via"] == "frozen_for_grading" for m in manifest["materials"])
                and manifest["skill_sha256"]
                and any(m["path"] == "SKILL.md" and m["provided_via"] == "prompt" for m in manifest["materials"])
                and any(m["path"] == "references/guide.md" and m["provided_via"] == "prompt" for m in manifest["materials"])
                and all(m["provided_via"] != "prompt" for m in manifest["runtime"] if m["role"] == "runtime")
                and frozen_item is not None
                and frozen_error is None
                and tamper_error is not None
                and baseline["skill_sha256"] is None
                and baseline["runtime"] == []
                and not (prepared_root / "iteration-1" / "trace.jsonl").exists()
            )
            item = json.loads((with_dir / "grader-input.json").read_text(encoding="utf-8"))
            direct_root = Path(tmp) / "direct"
            direct = eval_runner_module.prepare_run(
                root, item, "with_skill", direct_root, "cli", materialize=False
            )
            cli_root = Path(tmp) / "cli-prepared"
            cli = run_script(
                "eval_runner.py", str(root), "--workspace", str(cli_root),
                "--backend", "cli", "--configs", "with_skill", "--prepare-only",
            )
            cli_stage = cli_root / "iteration-1" / "eval-1_demo" / "with_skill" / "skill_materials"
            ok = (
                ok
                and direct.prompt
                and not direct_root.exists()
                and cli.returncode == 0
                and (cli_stage / "SKILL.md").is_file()
                and not (cli_stage / "evals").exists()
            )
            return ok, f"dry/prepare manifests={manifest.get('materials', [])[:2]}"

    def grading_material_gate_contract():
        """正式 llm/rubric 对截断、坏编码、声明缺失阻断，stdout-only 可评分。"""
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "iteration-1" / "eval-1_demo" / "with_skill"
            run.mkdir(parents=True)
            iteration = run.parents[1]
            TraceLogger(iteration / "trace.jsonl").log(
                "run_end", eval_id=1, config="with_skill", status="ok", stdout="stdout-only", stderr=""
            )
            (run / "grader-input.json").write_text(json.dumps({
                "id": 1, "skill_name": "demo-skill", "prompt": "task",
                "expected_output": "stdout", "files": ["missing.txt"],
                "expectations": ["输出结果"],
            }), encoding="utf-8")
            (run / "outputs").mkdir()
            calls = []

            class FakeBackend:
                def run(self, *args, **kwargs):
                    calls.append(1)
                    return RunResult("{}", "", 0, 1, 0)

                def metadata(self):
                    return {"kind": "selftest"}

            argv = ["grade.py", str(iteration), "--mode", "llm", "--backend", "cli",
                    "--executor", "selftest-fake", "--force"]
            with patch.object(grade_module, "resolve_backend", return_value=FakeBackend()), \
                 patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                try:
                    grade_module.main()
                    exit_code = 0
                except SystemExit as exc:
                    exit_code = exc.code
            events = load_events(iteration / "trace.jsonl")
            missing_ok = exit_code == 1 and not calls and events[-1]["event"] == "grade_error"

            clean = Path(tmp) / "clean"
            clean.mkdir()
            stdout_only = grade_module.collect_materials(
                clean, {"status": "completed", "exit_code": 0, "stdout": "answer", "stderr": ""}
            )
            pure_stdout_ok = not grade_module.formal_material_issues(stdout_only)
            unexecuted = grade_module.collect_materials(clean, None)
            unexecuted_rejected = bool(grade_module.formal_material_issues(unexecuted))
            failed = grade_module.collect_materials(
                clean,
                {"status": "error", "exit_code": 1, "stdout": "", "stderr": "真实错误详情"},
            )
            failed_scored = not grade_module.formal_material_issues(failed)
            missing_output = grade_module.collect_materials(
                clean,
                {"status": "completed", "exit_code": 0, "stdout": "", "stderr": "",
                 "files_created": ["expected.txt"]},
            )
            missing_output_rejected = bool(grade_module.formal_material_issues(missing_output))
            (clean / "outputs").mkdir()
            (clean / "outputs" / "bad.bin").write_bytes(b"\xff\x00")
            bad = grade_module.collect_materials(
                clean, {"status": "completed", "exit_code": 0, "stdout": "answer", "stderr": ""}
            )
            bad_ok = any("UTF-8" in issue for issue in grade_module.formal_material_issues(bad))
            return missing_ok and pure_stdout_ok and unexecuted_rejected and failed_scored and missing_output_rejected and bad_ok, (
                f"missing_exit={exit_code} backend_calls={len(calls)} issues={bad.get('material_issues')}"
            )

    def mini_iteration(tmp: str) -> Path:
        """构造一个含 run+grade 事件的最小迭代目录，供分析/改进/反馈链路测试。"""
        iteration_dir = Path(tmp) / "iteration-1"
        iteration_dir.mkdir(parents=True, exist_ok=True)
        trace = TraceLogger(iteration_dir / "trace.jsonl")
        for cfg in ("with_skill", "without_skill"):
            meta = {"kind": "api", "provider": "anthropic", "model": "demo"}
            trace.log(
                "run_start",
                eval_id=1,
                eval_name="demo",
                config=cfg,
                backend_meta=meta,
                prompt="p",
            )
            trace.log(
                "run_end",
                eval_id=1,
                eval_name="demo",
                config=cfg,
                status="ok",
                exit_code=0,
                duration_ms=1000,
                tokens=100,
                prompt="p",
                stdout="输出包含 scripts/ 与 evals/",
                stderr="",
                backend_meta=meta,
            )
            trace.log(
                "grade",
                eval_id=1,
                config=cfg,
                graded_by="keyword",
                summary={
                    "passed": 1,
                    "failed": 1,
                    "total": 2,
                    "pass_rate": 0.5,
                },
                expectations=[
                    {
                        "text": "输出包含 scripts/ 与 evals/",
                        "passed": True,
                        "evidence": "stdout 提到 scripts/ 与 evals/",
                    },
                    {
                        "text": "调用了脚本 Z 且结果正确",
                        "passed": False,
                        "evidence": "stdout 未出现脚本 Z 调用",
                    },
                ],
            )
        return iteration_dir

    def analyze_offline_writes_trace():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            run = run_script(
                "analyze.py", str(iteration_dir), "--mode", "offline", "--skill-path", str(SKILLS_ROOT / "front-style")
            )
            if run.returncode != 0:
                return False, run.stderr.strip()
            if not (iteration_dir / "analysis.json").exists():
                return False, "analysis.json 未生成"
            events = load_events(iteration_dir / "trace.jsonl")
            has_analysis = any(e.get("event") == "analysis" for e in events)
            analysis = json.loads((iteration_dir / "analysis.json").read_text(encoding="utf-8"))
            ok = has_analysis and analysis.get("findings") and analysis.get("mode") == "offline"
            return ok, f"findings={len(analysis.get('findings', []))}"

    def improve_offline_reports_proposal():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            trace.log(
                "analysis",
                skill_name="front-style",
                mode="offline",
                summary="测试摘要",
                findings=[
                    {
                        "id": 1,
                        "category": "assertion_issue",
                        "severity": "medium",
                        "evidence": "全部运行通过",
                        "description": "无区分度",
                    }
                ],
                recommendations=[],
                assertion_fixes=[],
            )
            run = run_script(
                "improve.py",
                str(SKILLS_ROOT / "front-style"),
                "--iteration", str(iteration_dir),
                "--mode", "offline",
            )
            if run.returncode != 0:
                return False, run.stderr.strip()
            return (iteration_dir / "improvement.md").exists(), run.stdout.strip()

    def review_syncs_feedback_to_trace():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            (iteration_dir / "feedback.json").write_text(
                json.dumps(
                    {
                        "reviews": [
                            {
                                "run_id": "eval-1_demo-with_skill",
                                "feedback": "技能输出缺少 scripts/ 文件内容，需要补全",
                                "timestamp": "2026-08-16T00:00:00Z",
                            }
                        ],
                        "status": "complete",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            first = run_script("review.py", str(iteration_dir), "--output", str(Path(tmp) / "review.html"))
            second = run_script("review.py", str(iteration_dir), "--output", str(Path(tmp) / "review2.html"))
            if first.returncode != 0 or second.returncode != 0:
                return False, (first.stderr + second.stderr).strip()
            events = load_events(iteration_dir / "trace.jsonl")
            feedbacks = [e for e in events if e.get("event") == "feedback"]
            ok = (
                len(feedbacks) == 1
                and feedbacks[0].get("source") == "human"
                and feedbacks[0].get("run_id") == "eval-1_demo-with_skill"
            )
            return ok, f"feedback_events={len(feedbacks)}"

    def materialize_extracts_files():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = Path(tmp) / "iteration-1"
            run_dir = iteration_dir / "eval-1_demo" / "with_skill"
            run_dir.mkdir(parents=True, exist_ok=True)
            stdout = (
                "### SKILL.md\n"
                "```markdown\n"
                "---\nname: demo-skill\n"
                "description: 演示技能。当用户需要演示时使用。\n"
                "---\n\n# 演示\n"
                "```\n"
                "### agents/openai.yaml\n"
                "```yaml\n"
                "interface:\n"
                '  display_name: "Demo Skill"\n'
                '  short_description: "演示技能，用于自检"\n'
                '  default_prompt: "使用 $skill-name 完成演示任务"\n'
                "```\n"
                "### scripts/x.py\n"
                "```python\nimport sys\nprint('ok')\n"
                "```\n"
            )
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            trace.log(
                "run_end",
                eval_id=1,
                eval_name="demo",
                config="with_skill",
                status="ok",
                stdout=stdout,
            )
            run = run_script("materialize.py", str(iteration_dir))
            if run.returncode != 0:
                return False, run.stderr.strip()
            skill_root = run_dir / "outputs" / "demo-skill"
            skill_md = skill_root / "SKILL.md"
            script_py = skill_root / "scripts" / "x.py"
            openai_yaml = skill_root / "agents" / "openai.yaml"
            events = load_events(iteration_dir / "trace.jsonl")
            has_event = any(e.get("event") == "materialize" for e in events)
            ok = skill_md.is_file() and script_py.is_file() and openai_yaml.is_file() and has_event
            return ok, (
                f"demo-skill/SKILL.md={skill_md.is_file()} "
                f"scripts/x.py={script_py.is_file()} "
                f"agents/openai.yaml={openai_yaml.is_file()} event={has_event}"
            )

    def aggregate_staged_summary():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            for cfg in ("with_skill", "without_skill"):
                trace.log(
                    "grade",
                    eval_id=1,
                    config=cfg,
                    graded_by="llm",
                    summary={"passed": 0, "failed": 1, "total": 1, "pass_rate": 0.0},
                    expectations=[
                        {
                            "text": "materialize 后存在 SKILL.md",
                            "passed": False,
                            "evidence": "outputs/ 中没有 SKILL.md",
                        }
                    ],
                )
            run = run_script("aggregate.py", str(iteration_dir), "--skill-name", "demo")
            if run.returncode != 2:
                return False, (
                    f"无 rubric 质量分时 aggregate 应退出码 2（实际 {run.returncode}）"
                )
            benchmark = json.loads((iteration_dir / "benchmark.json").read_text(encoding="utf-8"))
            summary = benchmark.get("run_summary", {})
            grading = benchmark.get("metadata", {}).get("grading", {})
            verdict = benchmark.get("verdict", {})
            ok_gate = (
                summary.get("preliminary") is not None
                and grading.get("final") == "llm"
                and grading.get("preliminary") == "keyword"
                and verdict.get("status") == "not_assessed"
            )
            ok_run = run_script(
                "aggregate.py", str(iteration_dir), "--skill-name", "demo", "--allow-incomplete"
            )
            ok = ok_gate and ok_run.returncode == 0
            return ok, (
                f"gate_exit={run.returncode} grading={grading} "
                f"verdict={verdict.get('status')} allow_incomplete_exit={ok_run.returncode}"
            )

    def skill_review_offline():
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "demo-skill"
            (skill_dir / "scripts").mkdir(parents=True)
            (skill_dir / "evals").mkdir(parents=True)
            (skill_dir / "agents").mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                "---\nname: demo-skill\n"
                "description: 演示技能。当用户需要演示 demo skill 时使用。\n"
                "---\n\n# 演示\n",
                encoding="utf-8",
            )
            (skill_dir / "agents" / "openai.yaml").write_text(
                "interface:\n"
                '  display_name: "Demo Skill"\n'
                '  short_description: "演示技能，用于自检"\n'
                '  default_prompt: "使用 $skill-name 完成演示任务"\n',
                encoding="utf-8",
            )
            (skill_dir / "scripts" / "x.py").write_text(
                "import sys\nprint('ok')\n", encoding="utf-8"
            )
            (skill_dir / "evals" / "evals.json").write_text(
                json.dumps(
                    {
                        "skill_name": "demo-skill",
                        "evals": [
                            {
                                "id": 1,
                                "name": "t",
                                "prompt": "请把 data.csv 转成 JSON",
                                "expected_output": "JSON",
                                "files": [],
                                "expectations": ["输出合法 JSON"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            iteration_dir = Path(tmp) / "iteration-1"
            iteration_dir.mkdir(parents=True)
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            trace.log(
                "materialize",
                eval_id=1,
                config="with_skill",
                files=["SKILL.md"],
                roots=[str(skill_dir)],
                validation=[],
            )
            run = run_script("skill_review.py", str(iteration_dir), "--mode", "offline")
            if run.returncode != 0:
                return False, run.stderr.strip()
            events = load_events(iteration_dir / "trace.jsonl")
            has_event = any(e.get("event") == "skill_review" for e in events)
            review_path = iteration_dir / "skill_review.json"
            ok = has_event and review_path.exists()
            if ok:
                data = json.loads(review_path.read_text(encoding="utf-8"))
                ok = bool(data.get("reports")) and bool(data["reports"][0]["review"].get("dimensions"))
            return ok, f"event={has_event} report={review_path.exists()}"

    def verify_deliverable_check():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-skill"
            (root / "evals").mkdir(parents=True)
            (root / "agents").mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\nname: demo-skill\n"
                "description: 演示技能。当用户需要演示 demo skill 时使用。\n"
                "---\n\n# 演示\n",
                encoding="utf-8",
            )
            (root / "agents" / "openai.yaml").write_text(
                "interface:\n"
                '  display_name: "Demo Skill"\n'
                '  short_description: "演示技能，用于自检"\n'
                '  default_prompt: "使用 $skill-name 完成演示任务"\n',
                encoding="utf-8",
            )
            (root / "evals" / "evals.json").write_text(
                json.dumps(
                    {
                        "skill_name": "demo-skill",
                        "evals": [
                            {
                                "id": 1,
                                "name": "t",
                                "prompt": "请把 data.csv 转成 JSON",
                                "expected_output": "JSON",
                                "files": [],
                                "expectations": ["输出合法 JSON"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (root / "evals" / "trigger.json").write_text(
                json.dumps(
                    {
                        "skill_name": "demo-skill",
                        "queries": [
                            {"query": "把 data.csv 转成 JSON", "should_trigger": True},
                            {"query": "把 JSON 转成 CSV", "should_trigger": False},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            evals_path = root / "evals" / "evals.json"
            data = json.loads(evals_path.read_text(encoding="utf-8"))
            data["evals"] = [dict(data["evals"][0], id=i) for i in range(1, 6)]
            evals_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            (root / "evals" / "trigger.json").unlink()
            ok_run = run_script("verify_deliverable.py", str(root))
            evals_path.unlink()
            bad_run = run_script("verify_deliverable.py", str(root))
            ok = ok_run.returncode == 0 and bad_run.returncode == 1
            return ok, f"valid_exit={ok_run.returncode} missing_evals_exit={bad_run.returncode}"

    def make_contract_skill(root: Path, count: int | None = None):
        (root / "agents").mkdir(parents=True)
        (root / "SKILL.md").write_text(
            f"---\nname: {root.name}\ndescription: 自检用技能。\n---\n\n# 自检\n",
            encoding="utf-8",
        )
        (root / "agents" / "openai.yaml").write_text(
            'interface:\n  display_name: "Demo Skill"\n'
            '  short_description: "演示技能，用于自检"\n'
            '  default_prompt: "使用 $skill-name 完成演示任务"\n', encoding="utf-8",
        )
        if count is not None:
            (root / "evals").mkdir()
            (root / "evals" / "evals.json").write_text(json.dumps({
                "skill_name": root.name,
                "evals": [{"id": i, "prompt": f"自检输入 {i}", "expected_output": "自检结果",
                           "expectations": ["输出自检结果"]}
                          for i in range(count)],
            }), encoding="utf-8")

    def adapter_contract():
        """离线覆盖实际 name、精确边界、兼容迁移和保真局部更新。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixture-directory"
            (root / "agents").mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\nname: demo\ndescription: 演示技能。\n---\n\n# Demo\n",
                encoding="utf-8",
            )
            adapter = root / "agents" / "openai.yaml"
            legacy = (
                "dependencies:\n"
                "  runtime: keep-me\n"
                "policy:\n"
                "  allow_implicit_invocation: false\n"
                "  rollout: keep-me\n"
                "interface:\n"
                '  display_name: "Demo"\n'
                '  short_description: "演示技能"\n'
                '  default_prompt: "使用 $skill-name 完成任务"\n'
                '  custom_field: "preserve-me"\n'
            )
            adapter.write_text(legacy, encoding="utf-8")
            before = adapter.read_bytes()
            strict = run_script("generate_openai_yaml.py", str(root), "--check")
            if strict.returncode != 1 or adapter.read_bytes() != before:
                return False, "--check 应严格拒绝旧占位符且只读"
            errors, warnings = validate_openai_yaml(root)
            if errors or not any("迁移" in warning for warning in warnings):
                return False, f"旧占位兼容未给迁移警告: {errors} {warnings}"
            _, integrated_warnings = validate_skill(root)
            if not any("迁移" in warning for warning in integrated_warnings):
                return False, "source 校验丢弃了适配器迁移警告"
            compat = run_script("generate_openai_yaml.py", str(root), "--check", "--allow-placeholder")
            if compat.returncode != 0 or "警告" not in compat.stdout:
                return False, "显式兼容开关未通过或缺少警告"

            generated = run_script("generate_openai_yaml.py", str(root))
            text = adapter.read_text(encoding="utf-8")
            if generated.returncode != 0 or "$demo" not in text or "$skill-name" in text:
                return False, f"已有配置未迁移实际 name: {generated.stdout} {generated.stderr}"
            for marker in ("runtime: keep-me", "rollout: keep-me", 'custom_field: "preserve-me"'):
                if marker not in text:
                    return False, f"局部生成丢失未知字段: {marker}"

            for bad_token in ("$demo-extra", "$demo_extra"):
                adapter.write_text(legacy.replace("$skill-name", bad_token), encoding="utf-8")
                wrong = run_script("generate_openai_yaml.py", str(root), "--check")
                if wrong.returncode != 1:
                    return False, f"$demo 不应匹配 {bad_token}"
            adapter.write_text(legacy.replace("$skill-name", "$demo"), encoding="utf-8")
            valid_before = adapter.read_bytes()
            valid = run_script("generate_openai_yaml.py", str(root), "--check")
            if valid.returncode != 0 or adapter.read_bytes() != valid_before:
                return False, "正确实际 token 的局部 check 失败或写入文件"
            if validate_interface(
                {
                    "display_name": "Demo",
                    "short_description": "演示技能",
                    "default_prompt": "使用 $demo-extra 完成任务",
                },
                skill_name="demo",
            ) == []:
                return False, "validate_interface 放过了前缀 token"

            duplicate = legacy.replace("$skill-name", "$demo") + "interface:\n  display_name: \"Duplicate\"\n"
            adapter.write_text(duplicate, encoding="utf-8")
            duplicate_before = adapter.read_bytes()
            duplicate_run = run_script("generate_openai_yaml.py", str(root))
            if duplicate_run.returncode != 1 or adapter.read_bytes() != duplicate_before:
                return False, "重复 interface 区块应拒写且保持原文件"

            fresh = Path(tmp) / "fixture-directory-2"
            (fresh / "agents").mkdir(parents=True)
            (fresh / "SKILL.md").write_text(
                "---\nname: actual-name\ndescription: 新技能。\n---\n",
                encoding="utf-8",
            )
            created = run_script("generate_openai_yaml.py", str(fresh))
            fresh_text = (fresh / "agents" / "openai.yaml").read_text(encoding="utf-8")
            return (
                created.returncode == 0 and "$actual-name" in fresh_text and "$fixture-directory-2" not in fresh_text,
                "实际 name / 前缀边界 / 旧占位迁移 / --check 只读 / 未知字段保留",
            )

    def validation_contract():
        # 检查用户可见的退出码与 JSON 报告，而非只比较两个内部实现。
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ("absent", None, None, False, True),
                ("empty", 0, None, False, False),
                ("one", 1, None, True, True),
                ("four", 4, None, True, True),
                ("five", 5, None, True, True),
                ("bad-yaml", 5, ("agents/openai.yaml", "interface: broken"), False, False),
                ("bad-name", 5, ("SKILL.md", "---\nname: Other\ndescription: demo\n---\n"), False, False),
                ("bad-evals", 5, ("evals/evals.json", "{"), False, False),
                ("bad-trigger", 5, ("evals/trigger.json", "{}"), False, False),
            ]
            for name, count, mutation, source_ok, runtime_ok in cases:
                root = Path(tmp) / name
                make_contract_skill(root, count)
                if mutation:
                    (root / mutation[0]).write_text(mutation[1], encoding="utf-8")
                for profile, expected in (("source", source_ok), ("runtime", runtime_ok)):
                    validation = run_script("validate_skill.py", str(root), "--profile", profile)
                    delivery = run_script("verify_deliverable.py", str(root), "--profile", profile, "--json")
                    report = json.loads(delivery.stdout)
                    wanted_exit = 0 if expected else 1
                    if validation.returncode != wanted_exit or delivery.returncode != wanted_exit or report["ok"] != expected:
                        return False, f"{name}/{profile}: {validation.stdout} {delivery.stdout} {delivery.stderr}"
            root = Path(tmp) / "five"
            for profile in ("source", "runtime"):
                report = verify_deliverable(root, profile=profile, require_trigger=True)
                if report["ok"] or "evals/trigger.json" not in report["missing"]:
                    return False, f"缺少 trigger 时未拦截: {profile}"
            (root / "evals" / "trigger.json").write_text(json.dumps({
                "skill_name": root.name,
                "queries": [{"query": "请执行自检", "should_trigger": True},
                            {"query": "今天星期几", "should_trigger": False}],
            }), encoding="utf-8")
            report = verify_deliverable(root, require_trigger=True)
            if not report["ok"] or not report["warnings"]:
                return False, "合法的小触发集应通过格式检查并保留覆盖不足警告"
            for dirname in ("scripts", "references", "assets"):
                option = {f"require_{dirname}": True}
                if verify_deliverable(root, **option)["ok"]:
                    return False, f"未检查必需目录: {dirname}"
                (root / dirname).mkdir()
                if verify_deliverable(root)["ok"]:
                    return False, f"空目录未拦截: {dirname}"
                (root / dirname / "sample.txt").write_text("fixture", encoding="utf-8")
                if not verify_deliverable(root, **option)["ok"]:
                    return False, f"非空目录被错误拦截: {dirname}"
            return True, ""

    def init_evals_contract():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-skill"
            make_contract_skill(root)
            init = run_script("init_evals.py", str(root))
            evals_path = root / "evals" / "evals.json"
            trigger_path = root / "evals" / "trigger.json"
            if init.returncode or not evals_path.is_file() or trigger_path.exists():
                return False, "默认初始化应只生成 evals.json"
            generated = json.loads(evals_path.read_text(encoding="utf-8"))
            if generated.get("suite") != "a-e" or [case.get("difficulty") for case in generated["evals"]] != list("ABCDE"):
                return False, "默认生成器应给 A 至 E 各一道主用例骨架"
            if not validate_skill(root)[0]:
                return False, "占位骨架不应通过源码门禁"
            original = evals_path.read_bytes()
            init = run_script("init_evals.py", str(root), "--with-trigger")
            if init.returncode or not trigger_path.is_file() or evals_path.read_bytes() != original:
                return False, "显式生成 trigger 时不应覆盖已有 evals"
            trigger_original = trigger_path.read_bytes()
            for flag in ((), ("--no-trigger",), ("--force",)):
                result = run_script("init_evals.py", str(root), *flag)
                if result.returncode or trigger_path.read_bytes() != trigger_original:
                    return False, "未请求 trigger 时不应修改已有触发集"
            invalid = run_script("init_evals.py", str(root), "--with-trigger", "--no-trigger")
            return invalid.returncode == 2, "矛盾参数应拒绝"

    def package_rejects_incomplete_source():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-skill"
            make_contract_skill(root, 0)
            result = run_script("package_skill.py", str(root), "--output", tmp)
            return result.returncode == 1 and not (Path(tmp) / "demo-skill.skill").exists(), result.stdout

    def check_assertions_gate():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            ok_run = run_script("check_assertions.py", str(iteration_dir), "--json")
            strict_run = run_script("check_assertions.py", str(iteration_dir), "--strict")
            if ok_run.returncode != 0:
                return False, ok_run.stderr.strip()
            data = json.loads(ok_run.stdout)
            categories = {f.get("category") for f in data.get("findings", [])}
            neutral = next(
                (f for f in data.get("findings", []) if f.get("category") == "neutral_observation"),
                None,
            )
            ok = (
                "neutral_observation" in categories
                and "always_fail" in categories
                and neutral is not None
                and neutral.get("actionable") is False
                and strict_run.returncode == 1
            )
            return ok, f"categories={sorted(categories)} strict_exit={strict_run.returncode}"

    def materialize_skips_placeholder():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = Path(tmp) / "iteration-1"
            run_dir = iteration_dir / "eval-1_demo" / "with_skill"
            run_dir.mkdir(parents=True, exist_ok=True)
            stdout = (
                "### SKILL.md\n```markdown\n...\n```\n"
                "### SKILL.md\n```markdown\n"
                "---\nname: demo-skill\n"
                "description: 演示技能。当用户需要演示时使用。\n"
                "---\n\n# 演示\n```\n"
                "### agents/openai.yaml\n```yaml\n"
                "interface:\n"
                '  display_name: "Demo Skill"\n'
                '  short_description: "演示技能，用于自检"\n'
                '  default_prompt: "使用 $skill-name 完成演示任务"\n'
                "```\n"
            )
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            trace.log(
                "run_end", eval_id=1, eval_name="demo", config="with_skill",
                status="ok", stdout=stdout,
            )
            run = run_script("materialize.py", str(iteration_dir))
            if run.returncode != 0:
                return False, run.stderr.strip()
            skill_md = run_dir / "outputs" / "demo-skill" / "SKILL.md"
            ok = skill_md.is_file() and "name: demo-skill" in skill_md.read_text(encoding="utf-8")
            return ok, f"content_ok={ok}"

    def aggregate_rubric_summary():
        with tempfile.TemporaryDirectory() as tmp:
            iteration_dir = mini_iteration(tmp)
            trace = TraceLogger(iteration_dir / "trace.jsonl")
            for cfg in ("with_skill", "without_skill"):
                trace.log(
                    "grade",
                    eval_id=1,
                    config=cfg,
                    graded_by="llm",
                    summary={"passed": 1, "failed": 0, "total": 1, "pass_rate": 1.0},
                    expectations=[
                        {
                            "text": "产物存在",
                            "passed": True,
                            "evidence": "outputs/ 有文件",
                        }
                    ],
                )
                trace.log(
                    "score",
                    eval_id=1,
                    config=cfg,
                    graded_by="rubric",
                    dimensions=rubric_fixture(cfg, 4.5)["dimensions"],
                    overall={"score": 4.5, "passed": True, "verdict": "优秀", "summary": "s"},
                )
            run = run_script("aggregate.py", str(iteration_dir), "--skill-name", "demo")
            if run.returncode != 0:
                return False, run.stderr.strip()
            benchmark = json.loads((iteration_dir / "benchmark.json").read_text(encoding="utf-8"))
            score_summary = benchmark.get("score_summary") or {}
            ok = (
                benchmark.get("metadata", {}).get("scoring") == "rubric"
                and score_summary.get("with_skill", {}).get("overall", {}).get("mean") == 4.5
                and "质量分" in (iteration_dir / "benchmark.md").read_text(encoding="utf-8")
            )
            return ok, f"scoring={benchmark.get('metadata', {}).get('scoring')}"

    def rubric_fixture(config="with_skill", score=4):
        names = grade_module.RUBRIC_DIMENSIONS if config == "with_skill" else grade_module.COMMON_DIMENSIONS
        return {
            "rubric_version": grade_module.ABSOLUTE_RUBRIC_VERSION,
            "dimensions": [{"name": name, "score": score, "passed": score >= 4,
                            "evidence": f"自检产物的{name}证据", "issues": []} for name in names],
            "overall": {"score": score, "passed": score >= 3.5,
                        "verdict": "优秀" if score >= 4.5 else "合格" if score >= 3.5 else "不合格",
            "summary": "自检评分摘要"},
        }

    def v2_eval_contract():
        """覆盖 v2 字段、路径边界，以及评分提示的原始任务/材料隔离。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-skill"
            (root / "evals").mkdir(parents=True)
            (root / "references").mkdir()
            (root / "inputs").mkdir()
            (root / "outputs").mkdir()
            (root / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\n", encoding="utf-8")
            (root / "references" / "r.md").write_text("reference", encoding="utf-8")
            (root / "inputs" / "a.txt").write_text("input", encoding="utf-8")
            (root / "outputs" / "a.txt").write_text("output", encoding="utf-8")
            criteria = {
                name: [f"{name} 的真实质量条件"] for name in grade_module.COMMON_DIMENSIONS
            }
            base_item = {
                "id": 1, "prompt": "USER-TASK: 处理输入并交付结果",
                "expected_output": "结果", "files": ["inputs/a.txt", "outputs/a.txt"],
                "reference_files": ["references/r.md"],
                "preconditions": ["输入文件存在"], "requires_tools": False,
                "expectations": ["结果可复核"], "quality_criteria": criteria,
            }
            evals_path = root / "evals" / "evals.json"

            def write(item, version=2):
                evals_path.write_text(json.dumps({"skill_name": root.name,
                    "schema_version": version, "evals": [item]}, ensure_ascii=False), encoding="utf-8")
                return validate_evals_json(evals_path, root.name)

            errors, warnings = write(base_item)
            assert not errors and not warnings, (errors, warnings)
            # Same basename in different directories is valid and directories remain visible.
            assert "inputs/a.txt" in base_item["files"] and "outputs/a.txt" in base_item["files"]
            for field in ("preconditions", "requires_tools", "quality_criteria", "expectations"):
                bad = copy.deepcopy(base_item)
                bad.pop(field)
                errors, _ = write(bad)
                assert errors, f"v2 缺少 {field} 未被拒绝"
            bad = copy.deepcopy(base_item); bad["expectations"] = []
            assert write(bad)[0]
            bad = copy.deepcopy(base_item); bad["requires_tools"] = 1
            assert write(bad)[0]
            bad = copy.deepcopy(base_item); bad["id"] = True
            assert write(bad)[0]
            for bad_path in ("missing.txt", "../escape.txt", str((root / "SKILL.md").resolve())):
                bad = copy.deepcopy(base_item); bad["files"] = [bad_path]
                errors, warnings = write(bad)
                assert errors and not warnings, bad_path
            bad = copy.deepcopy(base_item); bad["reference_files"] = ["SKILL.md"]
            assert write(bad)[0]
            # Undeclared schema remains v1 compatible for fields, but a declared
            # missing file is always a hard contract error.
            legacy = copy.deepcopy(base_item); legacy["files"] = ["missing.txt"]
            errors, warnings = write(legacy, version=None)
            data = json.loads(evals_path.read_text(encoding="utf-8")); data.pop("schema_version", None)
            evals_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            errors, warnings = validate_evals_json(evals_path, root.name)
            assert errors and not warnings, (errors, warnings)

            run = root / "run"; (run / "inputs" / "nested").mkdir(parents=True)
            (run / "outputs" / "nested").mkdir(parents=True)
            (run / "inputs" / "nested" / "a.txt").write_text("ORIGINAL-INPUT", encoding="utf-8")
            (run / "outputs" / "nested" / "a.txt").write_text("x" * 50_000, encoding="utf-8")
            materials = grade_module.collect_materials(
                run, {"prompt": "TRACE-SECRET", "stdout": "stdout", "stderr": ""}
            )
            all_materials = "\n".join(materials["inputs"] + materials["outputs"])
            assert "inputs/nested/a.txt" in all_materials and "outputs/nested/a.txt" in all_materials
            assert materials["material_notes"] and any("预算" in note or "截断" in note for note in materials["material_notes"])
            prompt = grade_module.build_rubric_prompt(
                "demo-skill", base_item, "with_skill", materials, skill_path=root
            )
            baseline_prompt = grade_module.build_rubric_prompt(
                "demo-skill", base_item, "without_skill", materials
            )
            criteria_text = json.dumps(criteria, ensure_ascii=False)
            assert "USER-TASK" in prompt and "TRACE-SECRET" not in prompt
            assert criteria_text in prompt and criteria_text in baseline_prompt
            assert "技能指令（SKILL.md，仅用于判断 with_skill" not in baseline_prompt
            assert "前置条件" in prompt and "ORIGINAL-INPUT" in prompt
        return True, "v2 contract, path boundary, recursive materials, original prompt isolation"

    def scoring_input_contract():
        for config in ("with_skill", "without_skill"):
            good = rubric_fixture(config)
            assert grade_module.validate_rubric(good, config) is not None
            invalid = [None, [], {}, dict(good, overall=[])]
            for score in (None, "4", True, False, 0, 6, 999, float("nan"), float("inf")):
                for where in ("dimension", "overall"):
                    bad = copy.deepcopy(good)
                    (bad["dimensions"][0] if where == "dimension" else bad["overall"])["score"] = score
                    invalid.append(bad)
            for field, value in (("name", "未知维度"), ("name", []), ("passed", "false"),
                                 ("passed", 1), ("evidence", "  "), ("issues", [None])):
                bad = copy.deepcopy(good)
                bad["dimensions"][0][field] = value
                invalid.append(bad)
            invalid.append(dict(good, dimensions=good["dimensions"][:-1]))
            invalid.append(dict(good, dimensions=good["dimensions"] + good["dimensions"][:1]))
            for field, value in (("passed", "false"), ("summary", ""), ("verdict", "pass")):
                bad = copy.deepcopy(good)
                bad["overall"][field] = value
                invalid.append(bad)
            for i, value in enumerate(invalid):
                assert grade_module.validate_rubric(value, config) is None, f"{config} invalid case {i} accepted"
            inconsistent = rubric_fixture(config, 1)
            inconsistent["overall"].update(score=5, passed=True, verdict="优秀")
            inconsistent["dimensions"][0]["passed"] = True
            original = copy.deepcopy(inconsistent)
            dims, overall = grade_module.validate_rubric(inconsistent, config)
            assert overall["score"] == 1 and overall["passed"] is False and overall["verdict"] == "不合格"
            assert dims[0]["passed"] is False and overall["reported"]["score"] == 5
            assert original == inconsistent, "validation mutated input"

        good = {"expectations": [{"text": "断言 A", "passed": False, "evidence": "缺少产物"}]}
        graded, ok = grade_module.validate_grading(good, ["断言 A"])
        assert ok and graded[0]["passed"] is False
        for value in ("false", "true", 0, 1, None, [], {}):
            bad = copy.deepcopy(good)
            bad["expectations"][0]["passed"] = value
            assert not grade_module.validate_grading(bad)[1], repr(value)
        assert not grade_module.validate_grading(good, ["断言 B"])[1]
        assert not grade_module.validate_grading(good, ["断言 A", "断言 B"])[1]
        assert not grade_module.validate_grading(dict(expectations=good["expectations"] * 2))[1]
        assert not grade_module.validate_grading({"expectations": []})[1]
        bad = copy.deepcopy(good)
        bad["expectations"][0]["evidence"] = " "
        assert not grade_module.validate_grading(bad)[1]
        return True, ""

    def rubric_repeat_contract():
        high = grade_module.validate_rubric(rubric_fixture(score=5))
        low = grade_module.validate_rubric(rubric_fixture(score=1))
        low[0].reverse()  # 合法的不同顺序必须按名称对齐
        for results in ([high, low], [low, high]):
            dims, overall = grade_module.aggregate_rubric(results)
            assert overall["score"] == 3 and overall["passed"] is False and overall["verdict"] == "不合格"
            assert all(dim["score"] == 3 and dim["passed"] is False for dim in dims)
            assert all(len(dim["repeat_evidence"]) == 2 for dim in dims)
        for score, expected in ((3.49, "不合格"), (3.5, "合格"), (4.49, "合格"), (4.5, "优秀")):
            parsed = grade_module.validate_rubric(rubric_fixture(score=score))
            _, overall = grade_module.aggregate_rubric([parsed])
            assert overall["verdict"] == expected and overall["passed"] == (score >= 3.5)
        baseline = grade_module.validate_rubric(rubric_fixture("without_skill"))
        for results in ([], [high, baseline]):
            try:
                grade_module.aggregate_rubric(results)
            except ValueError:
                pass
            else:
                return False, "空输入或混合维度被错误聚合"
        return True, ""

    def scoring_execution_contract():
        # 调用真实 main / trace / aggregate；仅替换外部模型调用，避免网络与费用。
        rubric = rubric_fixture()
        assertion = {"expectations": [{"text": "产物可读取", "passed": False, "evidence": "产物缺失"}]}
        cases = [
            ("rubric", 1, 1, [(0, "{}"), (0, rubric)], 0, 1),
            ("rubric", 2, 0, [(0, rubric), (0, "{}")], 1, 0),
            ("rubric", 1, 0, [(7, rubric)], 1, 0),
            ("llm", 1, 1, [(0, {"expectations": [{"text": "产物可读取", "passed": "false", "evidence": "缺失"}]}),
                            (0, assertion)], 0, 1),
            ("llm", 1, 0, [(3, assertion)], 1, 0),
        ]
        for mode, repeat, retries, responses, expected_exit, success_count in cases:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "demo-skill"
                make_contract_skill(root, 5)
                evals_path = root / "evals" / "evals.json"
                data = json.loads(evals_path.read_text(encoding="utf-8"))
                data["evals"][0]["expectations"] = ["产物可读取"]
                evals_path.write_text(json.dumps(data), encoding="utf-8")
                iteration = Path(tmp) / "evaluations" / "iteration-1"
                run_dir = iteration / "eval-0_demo" / "with_skill"
                run_dir.mkdir(parents=True)
                trace = TraceLogger(iteration / "trace.jsonl")
                trace.log("run_end", eval_id=0, config="with_skill", skill_name="demo-skill", status="ok", stdout="fixture")
                if mode == "rubric":
                    trace.log("score", eval_id=0, config="with_skill", **rubric)
                else:
                    trace.log("grade", eval_id=0, config="with_skill", graded_by="llm", **assertion)
                pending = list(responses)

                def fake_run(*args, **kwargs):
                    code, payload = pending.pop(0)
                    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
                    return RunResult(text, "", code, 1, 0)

                argv = ["grade.py", str(iteration), "--mode", mode, "--repeat", str(repeat),
                        "--retries", str(retries), "--backend", "cli", "--executor", "selftest-fake", "--force"]
                with patch.object(grade_module, "resolve_backend") as resolve, patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                    resolve.return_value.run.side_effect = fake_run
                    resolve.return_value.metadata.return_value = {"kind": "selftest"}
                    try:
                        grade_module.main()
                        exit_code = 0
                    except SystemExit as exc:
                        exit_code = exc.code
                assert exit_code == expected_exit and not pending, (mode, exit_code, len(pending))
                events = load_events(iteration / "trace.jsonl")
                active = score_index(events) if mode == "rubric" else grade_index(events)
                assert len(active) == success_count, (mode, active)
                if expected_exit:
                    assert events[-1]["event"] == ("score_error" if mode == "rubric" else "grade_error")
                    if mode == "llm":
                        (run_dir / "grading.json").write_text(json.dumps(dict(assertion, summary={
                            "passed": 1, "failed": 0, "total": 1, "pass_rate": 1.0,
                        })), encoding="utf-8")
                        from review import collect_eval_cards
                        from aggregate import collect_runs
                        cards = collect_eval_cards(iteration)
                        assert not cards[0]["runs"][0]["grading"], "review reused stale grading.json"
                        current_runs, _, _, _ = collect_runs(iteration)
                        assert current_runs[0]["result"]["pass_rate"] is None, "aggregate reused stale grading.json"
                if mode == "rubric" and expected_exit:
                    report_run = run_script("aggregate.py", str(iteration), "--skill-name", "demo-skill")
                    report = json.loads((iteration / "benchmark.json").read_text(encoding="utf-8"))
                    assert report_run.returncode == 2 and report["verdict"]["status"] == "not_assessed"
        return True, ""

    def aggregate_incomplete_scores():
        for scenario in ("missing", "invalid", "unpaired"):
            with tempfile.TemporaryDirectory() as tmp:
                iteration = mini_iteration(tmp)
                trace = TraceLogger(iteration / "trace.jsonl")
                for cfg in ("with_skill", "without_skill"):
                    if scenario == "missing" and cfg == "without_skill":
                        continue
                    payload = rubric_fixture(cfg)
                    rid = 2 if scenario == "unpaired" and cfg == "without_skill" else 1
                    if scenario == "invalid" and cfg == "without_skill":
                        payload["dimensions"][0]["score"] = "bad"
                    if rid == 2:
                        trace.log("run_end", eval_id=2, config=cfg, status="ok")
                    trace.log("score", eval_id=rid, config=cfg, **payload)
                result = run_script("aggregate.py", str(iteration), "--skill-name", "demo")
                report = json.loads((iteration / "benchmark.json").read_text(encoding="utf-8"))
                assert result.returncode == 2 and report["verdict"]["status"] == "not_assessed", scenario
                assert report["quality_delta"] is None
        with tempfile.TemporaryDirectory() as tmp:
            iteration = mini_iteration(tmp)
            result = run_script("aggregate.py", str(iteration), "--skill-name", "demo")
            report = json.loads((iteration / "benchmark.json").read_text(encoding="utf-8"))
            assert result.returncode == 2 and report["verdict"]["status"] == "not_assessed"
            assert report["metadata"]["comparison_basis"]["version"] == "common_dimensions_v1"
        return True, ""

    def aggregate_common_comparison_contract():
        """共同四维负责 Δ，专属维度只负责 with_skill 门槛。"""
        def score_payload(config, common, specific=(4, 4)):
            payload = rubric_fixture(config, 4)
            wanted = dict(zip(grade_module.COMMON_DIMENSIONS, common))
            if config == "with_skill":
                wanted.update(zip(("技能规范符合度", "使命契合"), specific))
            for dimension in payload["dimensions"]:
                dimension["score"] = wanted[dimension["name"]]
                dimension["passed"] = dimension["score"] >= 4
            return payload

        def aggregate_case(with_cases, without_cases, specifics):
            with tempfile.TemporaryDirectory() as tmp:
                iteration = Path(tmp) / "iteration-1"
                iteration.mkdir()
                trace = TraceLogger(iteration / "trace.jsonl")
                for config, cases in (("with_skill", with_cases), ("without_skill", without_cases)):
                    for eval_id, common in enumerate(cases, 1):
                        trace.log(
                            "run_end", eval_id=eval_id, eval_name=f"case-{eval_id}",
                            config=config, status="ok", duration_ms=1000, tokens=10,
                        )
                        specific = specifics.get(eval_id, (4, 4)) if config == "with_skill" else (4, 4)
                        trace.log(
                            "score", eval_id=eval_id, config=config, graded_by="rubric",
                            **score_payload(config, common, specific),
                        )
                result = run_script("aggregate.py", str(iteration), "--skill-name", "demo")
                if result.returncode != 0:
                    raise AssertionError(result.stderr or result.stdout)
                benchmark = json.loads((iteration / "benchmark.json").read_text(encoding="utf-8"))
                markdown = (iteration / "benchmark.md").read_text(encoding="utf-8")
                html_path = iteration.parent / "review.html"
                review = run_script("review.py", str(iteration), "--output", str(html_path))
                html_text = html_path.read_text(encoding="utf-8") if html_path.exists() else ""
                empty = dict(benchmark)
                empty["score_summary"] = None
                empty["quality_delta"] = None
                empty["verdict"] = {
                    "status": "not_assessed",
                    "reason": "rubric 评分无效、不完整或两边用例未对齐",
                }
                (iteration / "benchmark.json").write_text(
                    json.dumps(empty, ensure_ascii=False), encoding="utf-8"
                )
                empty_html_path = iteration.parent / "empty-review.html"
                empty_review = run_script("review.py", str(iteration), "--output", str(empty_html_path))
                empty_html = (
                    empty_html_path.read_text(encoding="utf-8")
                    if empty_html_path.exists() else ""
                )
                incomplete = dict(benchmark)
                incomplete["quality_delta"] = None
                incomplete["verdict"] = {
                    "status": "not_assessed",
                    "reason": "rubric 评分无效、不完整或两边用例未对齐",
                }
                (iteration / "benchmark.json").write_text(
                    json.dumps(incomplete, ensure_ascii=False), encoding="utf-8"
                )
                incomplete_html_path = iteration.parent / "incomplete-review.html"
                incomplete_review = run_script(
                    "review.py", str(iteration), "--output", str(incomplete_html_path)
                )
                incomplete_html = (
                    incomplete_html_path.read_text(encoding="utf-8")
                    if incomplete_html_path.exists() else ""
                )
                old = dict(benchmark)
                old["metadata"] = dict(old["metadata"])
                old["metadata"].pop("comparison_basis", None)
                old["quality_delta"] = {"overall_delta": 0.67}
                (iteration / "benchmark.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
                old_html_path = iteration.parent / "old-review.html"
                old_review = run_script("review.py", str(iteration), "--output", str(old_html_path))
                old_html = old_html_path.read_text(encoding="utf-8") if old_html_path.exists() else ""
                return (
                    benchmark, markdown, html_text, empty_html, incomplete_html, old_html,
                    review.returncode, empty_review.returncode,
                    incomplete_review.returncode, old_review.returncode,
                )

        # Identical common dimensions keep Δ at zero even when the specific scores move.
        low, *_ = aggregate_case(
            [(3, 3, 3, 3)], [(3, 3, 3, 3)], {1: (1, 1)},
        )
        high, *_ = aggregate_case(
            [(3, 3, 3, 3)], [(3, 3, 3, 3)], {1: (5, 5)},
        )
        low_delta = low["quality_delta"]
        high_delta = high["quality_delta"]
        assert low_delta["overall_delta"] == 0 and high_delta["overall_delta"] == 0
        assert low["verdict"]["status"] == "needs_improvement"
        assert high["verdict"]["status"] == "needs_improvement"
        assert low_delta["with_skill_specific_mean"] == 1.0
        assert high_delta["with_skill_specific_mean"] == 5.0

        # A fixed common improvement is unchanged by specific scores, while the gate remains active.
        improved_low, *_ = aggregate_case(
            [(4, 4, 4, 4)], [(3, 3, 3, 3)], {1: (1, 1)},
        )
        improved_high, *_ = aggregate_case(
            [(4, 4, 4, 4)], [(3, 3, 3, 3)], {1: (5, 5)},
        )
        assert improved_low["quality_delta"]["overall_delta"] == 1.0
        assert improved_high["quality_delta"]["overall_delta"] == 1.0
        assert improved_low["verdict"]["status"] == "quality_met"
        assert improved_high["verdict"]["status"] == "quality_met"

        # Absolute quality is primary: good paired outputs can pass at Δ=0,
        # while a positive Δ cannot hide a core completion/correctness failure.
        good_equal, *_ = aggregate_case(
            [(4, 4, 4, 4)], [(4, 4, 4, 4)], {1: (1, 1)},
        )
        assert good_equal["quality_delta"]["overall_delta"] == 0
        assert good_equal["verdict"]["status"] == "quality_met"
        severe_positive, *_ = aggregate_case(
            [(2, 4, 4, 4)], [(1, 1, 1, 1)], {1: (4, 4)},
        )
        assert severe_positive["quality_delta"]["overall_delta"] > 0
        assert severe_positive["verdict"]["status"] == "needs_improvement"
        assert severe_positive["score_summary"]["with_skill"]["absolute_quality"]["severe_failures"]

        with tempfile.TemporaryDirectory() as tmp:
            iteration = Path(tmp) / "iteration-1"; iteration.mkdir()
            trace = TraceLogger(iteration / "trace.jsonl")
            for cfg in ("with_skill", "without_skill"):
                trace.log("run_end", eval_id=1, config=cfg, status="ok", duration_ms=1, tokens=1)
                payload = score_payload(cfg, (4, 4, 4, 4))
                if cfg == "with_skill":
                    payload.pop("rubric_version", None)
                trace.log("score", eval_id=1, config=cfg, graded_by="rubric", **payload)
            mixed_run = run_script("aggregate.py", str(iteration), "--skill-name", "demo")
            mixed = json.loads((iteration / "benchmark.json").read_text(encoding="utf-8"))
            assert mixed_run.returncode == 2 and mixed["quality_delta"] is None
            assert mixed["metadata"]["decision_basis"]["version"] == "mixed"

        # Multiple paired cases are weighted equally after each case's four-dimension mean.
        (
            paired, markdown, html_text, empty_html, incomplete_html, old_html,
            review_exit, empty_review_exit, incomplete_review_exit, old_review_exit,
        ) = aggregate_case(
            [(1, 1, 1, 2), (2, 2, 2, 2), (5, 5, 5, 5)],
            [(3, 3, 3, 3), (3, 3, 3, 3), (3, 3, 3, 3)],
            {1: (4, 4), 2: (4, 4), 3: (4, 4)},
        )
        summary = paired["score_summary"]
        assert summary["with_skill"]["common_overall"]["mean"] == 2.75
        assert summary["without_skill"]["common_overall"]["mean"] == 3.0
        assert paired["quality_delta"]["overall_delta"] == -0.25
        basis = paired["metadata"]["comparison_basis"]
        assert basis["version"] == "common_dimensions_v1"
        assert basis["dimensions"] == list(grade_module.COMMON_DIMENSIONS)
        assert basis["weights"] == {dimension: 0.25 for dimension in grade_module.COMMON_DIMENSIONS}
        assert basis["aggregation"] == {"within_case": "equal_mean", "across_cases": "equal_mean"}
        assert "共同四维均分（可比较）" in markdown
        assert "配置内总分（with=六维 / without=四维）" in markdown
        assert "增量(pass_rate, with−without)" in markdown

        assert review_exit == 0
        assert "共同四维均分（可比较）" in html_text
        assert "配置内总分（with=六维 / without=四维）" in html_text
        assert "Δ = -0.250" in html_text
        assert "with_skill 专属维度均分（门槛，不计入 Δ）= 4.000" in html_text
        assert "结论：需改进" in html_text and "依据：" in html_text
        assert empty_review_exit == 0
        assert "跨配置质量比较未评估" in empty_html
        assert incomplete_review_exit == 0
        assert "跨配置质量比较未评估" in incomplete_html

        # Preserve raw common means so a value below +0.2 cannot round up to the gate.
        boundary, *_ = aggregate_case(
            [(3.1996, 3.1996, 3.1996, 3.1996)],
            [(3.0004, 3.0004, 3.0004, 3.0004)],
            {1: (4, 4)},
        )
        assert boundary["quality_delta"]["overall_delta"] == 0.199
        assert boundary["verdict"]["status"] == "needs_improvement"
        # Historical reports without the marker must not present their old delta as current.
        assert old_review_exit == 0
        assert "旧 benchmark 未记录 comparison_basis" in old_html
        assert "质量对比（共同四维均分，可比较）" not in old_html
        assert "+0.67" not in old_html
        assert "结论：" not in old_html

        # Legacy keeps its historical threshold decision, but its quality_delta
        # must still be the common-four comparison.  A six-dimension overall
        # subtraction would incorrectly turn this equal common baseline into
        # +0.2 because with_skill's two specific dimensions are 5.
        from aggregate import (
            build_legacy_quality_delta,
            build_legacy_verdict,
            score_summary_for,
        )
        legacy_with = []
        legacy_without = []
        for eval_id in range(1, 21):
            common_score = 5 if eval_id <= 8 else 4
            for config, target in (("with_skill", legacy_with), ("without_skill", legacy_without)):
                payload = score_payload(
                    config,
                    (common_score,) * 4,
                    (5, 5),
                )
                payload.pop("rubric_version", None)
                target.append({
                    "eval_id": eval_id,
                    "eval_name": f"case-{eval_id}",
                    "configuration": config,
                    "score": payload,
                })
        legacy_summary = {
            "with_skill": score_summary_for(legacy_with),
            "without_skill": score_summary_for(legacy_without),
        }
        legacy_delta = build_legacy_quality_delta(legacy_summary)
        assert legacy_summary["with_skill"]["common_overall"]["mean"] == 4.4
        assert legacy_summary["without_skill"]["common_overall"]["mean"] == 4.4
        assert legacy_delta["overall_delta"] == 0
        assert build_legacy_verdict(legacy_summary, legacy_delta)["status"] == "needs_improvement"
        return True, "common_dimensions_v1 / equal-case comparison"

    def recovery_fixture(root):
        skill = root / "demo-skill"
        make_contract_skill(skill, 5)
        (skill / "notes.txt").write_bytes(b"unchanged\r\n")
        result = run_script("build_index.py", str(root))
        assert result.returncode == 0, result.stdout
        return skill

    def recovery_proposals():
        from improve import apply_changes
        from skill_transaction import tree_snapshot
        change = {"file": "SKILL.md", "action": "append", "after": "新增说明"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = recovery_fixture(root)
            original = tree_snapshot(root)
            invalids = [
                [change, {"file": "notes.txt", "action": "replace", "before": "absent", "after": "x"}],
                [change, {"file": "evals/evals.json", "action": "append", "after": "broken-json"}],
                [change, {"file": "../index.json", "action": "append", "after": "bad"}],
                [change, {"file": "SKILL.md", "action": "replace", "before": "demo-skill", "after": "other-name"}],
            ]
            for changes in invalids:
                try:
                    apply_changes(skill, changes)
                    raise AssertionError("invalid proposal committed")
                except ValueError:
                    pass
                assert tree_snapshot(root) == original
            applied, skipped = apply_changes(skill, [change])
            assert len(applied) == 1 and not skipped
            assert "新增说明" in (skill / "SKILL.md").read_text(encoding="utf-8")
            assert (skill / "notes.txt").read_bytes() == b"unchanged\r\n"
            assert run_script("build_index.py", str(root), "--check").returncode == 0
            iteration = root / "evaluations"
            iteration.mkdir()
            trace = TraceLogger(iteration / "trace.jsonl")
            trace.log("analysis", summary="recovery check", findings=[], recommendations=[])
            proposal = iteration / "proposal.json"
            proposal.write_text(json.dumps({"changes": invalids[0]}), encoding="utf-8")
            before_skill = tree_snapshot(skill)
            before_index = (root / "index.json").read_bytes()
            result = run_script("improve.py", str(skill), "--iteration", str(iteration),
                                "--proposal-file", str(proposal), "--apply")
            assert result.returncode != 0 and "acceptance" in (result.stdout + result.stderr)
            assert tree_snapshot(skill) == before_skill and (root / "index.json").read_bytes() == before_index
            assert not any(e["event"] == "improve" for e in load_events(iteration / "trace.jsonl"))
        return True, "whole proposal / validation / path / matching index"

    def recovery_descriptions():
        from improve_description import prepare_description_candidate
        from skill_transaction import tree_snapshot
        from trigger_eval import read_description
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "source"
            skill = recovery_fixture(root)
            original = tree_snapshot(root)
            for name, description, valid in (("invalid", "x" * 1025, False), ("valid", "新描述。用于恢复验证。", True)):
                iteration = base / name
                iteration.mkdir()
                proposal = {"rationale": "synthetic description regression", "evidence": "test fixture", "changes": [{"after": description}]}
                proposal_file = iteration / "improvement.json"
                proposal_file.write_text(json.dumps(proposal), encoding="utf-8")
                if not valid:
                    try:
                        prepare_description_candidate(skill, iteration, proposal, proposal_file)
                        raise AssertionError("invalid description candidate passed")
                    except ValueError:
                        pass
                else:
                    metadata = prepare_description_candidate(skill, iteration, proposal, proposal_file)
                    assert read_description(Path(metadata["candidate_path"]))[0] == description
                    attempted = run_script("improve_description.py", str(skill), "--iteration", str(iteration), "--apply")
                    assert attempted.returncode != 0 and "acceptance" in (attempted.stdout + attempted.stderr)
                assert tree_snapshot(root) == original
        return True, "invalid candidate retained / valid persistent description / no apply without acceptance"

    def recovery_faults():
        import skill_transaction as tx
        from improve import apply_changes
        scenarios = ("copy", "index-build", "old-move", "new-move", "index-replace",
                     "fsync", "after-old-move", "after-new-move", "after-index")
        for scenario in scenarios:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                skill = recovery_fixture(root)
                original = tx.tree_snapshot(root)
                real_replace = tx.os.replace

                def failing_replace(src, dst):
                    src, dst = Path(src), Path(dst)
                    old_move = src == skill and dst.name == ".previous"
                    new_move = src.name == skill.name and src.parent != root and dst == skill
                    index_move = dst == root / "index.json" and src.name.startswith(".index.json-")
                    if ((scenario == "old-move" and old_move) or
                        (scenario == "new-move" and new_move) or
                        (scenario == "index-replace" and index_move)):
                        raise OSError("injected replace failure")
                    result = real_replace(src, dst)
                    if ((scenario == "after-old-move" and old_move) or
                        (scenario == "after-new-move" and new_move)):
                        raise KeyboardInterrupt("injected interrupt after rename")
                    if scenario == "after-index" and index_move:
                        raise OSError("injected error after index publication")
                    return result

                def failed_copy(src, dst, *args, **kwargs):
                    Path(dst).mkdir()
                    (Path(dst) / "partial").write_text("partial", encoding="utf-8")
                    raise OSError("injected partial copy")

                if scenario == "copy":
                    fault = patch.object(tx.shutil, "copytree", side_effect=failed_copy)
                elif scenario == "index-build":
                    fault = patch.object(tx.SkillTransaction, "_index_document", side_effect=ValueError("index scan failed"))
                elif scenario == "fsync":
                    fault = patch.object(tx.os, "fsync", side_effect=OSError("disk write failed"))
                else:
                    fault = patch.object(tx.os, "replace", side_effect=failing_replace)
                with fault:
                    try:
                        apply_changes(skill, [{"file": "SKILL.md", "action": "append", "after": "candidate"}])
                        raise AssertionError(f"{scenario} did not fail")
                    except (OSError, ValueError, KeyboardInterrupt):
                        pass
                assert tx.tree_snapshot(root) == original, scenario
        return True, "copy / validation prep / swap / index / interrupt rollback"

    def recovery_install():
        import skill_transaction as tx
        from install_skill import install_skill
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_root, runtime_root = base / "source", base / "runtime"
            source_root.mkdir()
            runtime_root.mkdir()
            skill = recovery_fixture(source_root)
            archive = base / "demo.skill"
            with zipfile.ZipFile(archive, "w") as zf:
                for p in skill.rglob("*"):
                    if p.is_file():
                        zf.write(p, p.relative_to(source_root))
            # Fresh installation must leave neither a skill nor an index on failure.
            with patch.object(tx, "atomic_write", side_effect=OSError("index unavailable")):
                try:
                    install_skill(archive, runtime_root)
                    raise AssertionError("fresh install unexpectedly succeeded")
                except OSError:
                    pass
            assert list(runtime_root.iterdir()) == []
            installed = install_skill(archive, runtime_root)
            (installed / "notes.txt").write_bytes(b"user-version")
            index = runtime_root / "index.json"
            document = json.loads(index.read_text(encoding="utf-8"))
            entry = document["skills"][0]
            entry.update(enabled=False, scope=["personal"], notes="keep settings")
            index.write_text(json.dumps(document), encoding="utf-8")
            original = tx.tree_snapshot(runtime_root)
            with patch.object(tx, "atomic_write", side_effect=OSError("index unavailable")):
                try:
                    install_skill(archive, runtime_root, force=True)
                    raise AssertionError("update unexpectedly succeeded")
                except OSError:
                    pass
            assert tx.tree_snapshot(runtime_root) == original
            install_skill(archive, runtime_root, force=True)
            assert (installed / "notes.txt").read_bytes() == b"unchanged\r\n"
            entry = json.loads(index.read_text(encoding="utf-8"))["skills"][0]
            assert entry["enabled"] is False and entry["scope"] == ["personal"]
            assert entry["notes"] == "keep settings" and entry["added_at"] and entry["updated_at"]
            assert run_script("build_index.py", str(runtime_root), "--profile", "runtime", "--check").returncode == 0
            if os.name == "nt":
                # Regression from actual elevated deployment: a mkdtemp 0700
                # ACL survives rename and prevents the ordinary agent reading.
                literal = str(installed).replace("'", "''")
                acl = subprocess.run(
                    [shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     f"(Get-Acl -LiteralPath '{literal}').AreAccessRulesProtected"],
                    capture_output=True, text=True, timeout=30,
                )
                assert acl.returncode == 0 and acl.stdout.strip() == "False", acl.stdout + acl.stderr
        return True, "fresh failure / forced update rollback / registration retained"

    def recovery_index_and_backup():
        import skill_transaction as tx
        from improve import apply_changes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = recovery_fixture(root)
            index = root / "index.json"
            old_index = index.read_bytes()
            old_skill = tx.tree_snapshot(skill)
            with patch.object(tx.os, "fsync", side_effect=OSError("cannot flush")):
                try:
                    tx.atomic_write(index, b"new-index")
                    raise AssertionError("atomic write unexpectedly succeeded")
                except OSError:
                    pass
            assert index.read_bytes() == old_index
            index.write_bytes(b"{broken-index")
            original = tx.tree_snapshot(root)
            assert run_script("build_index.py", str(root)).returncode == 1
            try:
                apply_changes(skill, [{"action": "append", "after": "candidate"}])
                raise AssertionError("corrupt index was overwritten")
            except ValueError:
                pass
            assert tx.tree_snapshot(root) == original
            index.write_bytes(old_index)
            real_replace = tx.os.replace

            def deny_restore(src, dst):
                if Path(src).name == ".previous":
                    raise OSError("restore denied")
                return real_replace(src, dst)

            with patch.object(tx, "atomic_write", side_effect=OSError("commit denied")), \
                 patch.object(tx.os, "replace", side_effect=deny_restore):
                try:
                    apply_changes(skill, [{"action": "append", "after": "candidate"}])
                    raise AssertionError("rollback should require recovery")
                except RuntimeError as exc:
                    assert "回滚未完成" in str(exc)
                    retained = list(root.glob(".demo-skill-txn-*"))
                    assert len(retained) == 1 and str(retained[0]) in str(exc)
            assert tx.tree_snapshot(retained[0] / ".previous") == old_skill
            assert (retained[0] / ".index.previous").read_bytes() == old_index
            assert index.read_bytes() == old_index
        return True, "atomic index / corrupt index refused / failed rollback retains backup"

    def parse_winpath():
        parts = parse_executor(r'"C:\Program Files\X.exe" --flag "a b"')
        return parts == ["C:\\Program Files\\X.exe", "--flag", "a b"], repr(parts)

    def budget_stop():
        budget = TokenBudget(10)
        first = budget.consume(6)
        second = budget.consume(5)
        return first is True and second is False and budget.stopped and budget.used == 11, (
            f"used={budget.used}"
        )

    def trace_roundtrip():
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            trace = TraceLogger(path)
            trace.log("run_start", eval_id=1)
            trace.log("run_end", eval_id=1, status="ok")
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            ok = len(lines) == 2 and json.loads(lines[0])["event"] == "run_start"
            return ok, f"lines={len(lines)}"

    def run_script(name: str, *args: str, timeout: int = 60):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [PYTHON, str(SCRIPT_DIR / name), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )

    def build_index_check():
        result = run_script("build_index.py", str(SKILLS_ROOT), "--check")
        return result.returncode == 0, result.stdout.strip()

    def package_install_roundtrip():
        # This contract must also run from an isolated candidate or runtime,
        # without another personal skill installed next to skill-create.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source" / "roundtrip-demo"
            make_contract_skill(source, 1)
            adapter = run_script("generate_openai_yaml.py", str(source), "--force")
            if adapter.returncode != 0:
                return False, adapter.stdout + adapter.stderr
            dist = root / "dist"
            package = run_script("package_skill.py", str(source), "--output", str(dist))
            skill_file = dist / f"{source.name}.skill"
            if package.returncode != 0 or not skill_file.exists():
                return False, package.stdout + package.stderr
            runtime_root = root / "runtime"
            installed = runtime_root / source.name
            install = run_script("install_skill.py", str(skill_file), "--root", str(runtime_root))
            index_path = runtime_root / "index.json"
            installed_ok = False
            if index_path.exists():
                index = json.loads(index_path.read_text(encoding="utf-8"))
                entry = next((s for s in index.get("skills", []) if s["name"] == source.name), None)
                installed_ok = entry is not None and entry.get("enabled") is True
            ok = (
                install.returncode == 0
                and (installed / "SKILL.md").exists()
                and not (installed / "evals").exists()
                and not validate_skill(installed, profile="runtime")[0]
                and installed_ok
            )
            index_check = run_script("build_index.py", str(runtime_root), "--profile", "runtime", "--check")
            return ok and index_check.returncode == 0, install.stdout + install.stderr + index_check.stdout + index_check.stderr

    def loader_catalog():
        result = run_script("loader.py", str(SKILLS_ROOT), "--print-catalog")
        return result.returncode == 0 and "skill-create" in result.stdout, result.stdout.strip()

    def lifecycle_manifest_contract():
        from skill_manifest import content_manifest
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_root = base / "source"
            skill = source_root / "demo-skill"
            make_contract_skill(skill, 1)
            (skill / "scripts").mkdir()
            (skill / "references").mkdir()
            (skill / "scripts" / "tool.py").write_bytes(b"print(1)\n")
            (skill / "references" / "guide.md").write_bytes(b"reference\n")
            original = content_manifest(skill)
            for relative in ("scripts/tool.py", "references/guide.md", "agents/openai.yaml"):
                path = skill / relative
                before = path.read_bytes()
                path.write_bytes(before + b"\n")
                assert content_manifest(skill)["digest"] != original["digest"], relative
                path.write_bytes(before)
            assert content_manifest(skill)["digest"] == original["digest"]
            # Sibling index and excluded caches must not contaminate content identity.
            (source_root / "index.json").write_text('{}', encoding="utf-8")
            (skill / "__pycache__").mkdir()
            (skill / "__pycache__" / "tool.pyc").write_bytes(b"cache")
            assert content_manifest(skill)["digest"] == original["digest"]
            assert run_script("build_index.py", str(source_root)).returncode == 0
            reference = skill / "references" / "guide.md"
            reference.write_bytes(b"changed reference\n")
            assert run_script("build_index.py", str(source_root), "--check").returncode == 1
            assert run_script("build_index.py", str(source_root)).returncode == 0
            package = run_script("package_skill.py", str(skill), "--output", str(base / "dist"))
            assert package.returncode == 0, package.stdout + package.stderr
            runtime_root = base / "runtime"
            install = run_script("install_skill.py", str(base / "dist" / "demo-skill.skill"), "--root", str(runtime_root))
            assert install.returncode == 0, install.stdout + install.stderr
            runtime = runtime_root / skill.name
            assert content_manifest(skill, "runtime")["files"] == content_manifest(runtime, "runtime")["files"]
            assert content_manifest(skill)["digest"] != content_manifest(runtime, "runtime")["digest"]
            status = run_script("skill_manifest.py", str(skill), "--runtime", str(runtime), "--json")
            assert status.returncode == 0, status.stderr
            parsed = json.loads(status.stdout)
            assert parsed["comparison"]["correspondence"] == "match", parsed
            assert parsed["comparison"]["status"] == "unknown", parsed
            with patch.object(Path, "is_symlink", return_value=True):
                try:
                    content_manifest(skill)
                    raise AssertionError("linked root accepted")
                except ValueError:
                    pass
        return True, "resource drift / cache exclusion / index drift / package-runtime correspondence / unknown evidence"

    def description_report_contract():
        from improve_description import build_prompt
        meta = {"skill_name": "demo-skill", "description": "current"}
        hit = {"query": "q1", "should_trigger": True, "triggered_count": 1,
               "valid_runs": 1, "runs": 3, "trigger_rate": 1.0}
        missing = {**hit, "query": "no-signal", "triggered_count": 0, "valid_runs": 0, "trigger_rate": None}
        report = {"metadata": meta, "results": [hit, missing]}
        text = build_prompt("demo-skill", "current", report)
        assert "1/1" in text and "尝试 3" in text and "1/3" not in text
        assert "no-signal" not in text and "自报" in text
        for bad in ({"metadata": {**meta, "skill_name": "other"}},
                    {"metadata": {**meta, "description": "old"}},
                    {"results": [missing]}, {"results": [{**hit, "valid_runs": 4}]}):
            try:
                build_prompt("demo-skill", "current", {**report, **bad})
            except ValueError:
                continue
            raise AssertionError(f"unusable report passed: {bad}")
        return True, "matching description / valid reports only"

    def lifecycle_candidate_contract(*, description=False):
        import hashlib
        from skill_manifest import content_manifest

        def digest(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        def write(path, value):
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source" / "demo-skill"
            make_contract_skill(source, 1)
            adapter = source / "agents" / "openai.yaml"
            adapter.write_text(adapter.read_text(encoding="utf-8").replace("$skill-name", "$demo-skill"), encoding="utf-8")
            feedback = base / "feedback.txt"
            feedback.write_text("Test fixture: add the agreed lifecycle marker.", encoding="utf-8")
            proposal = base / "proposal.json"
            script = "improve_description.py" if description else "improve.py"
            change = ({"description": "added by lifecycle test"} if description else
                      {"changes": [{"file": "SKILL.md", "action": "append", "after": "added by lifecycle test", "rationale": "fixture request"}]})
            write(proposal, {"skill_name": source.name, "rationale": "Test fixture maintenance request", "evidence": [str(feedback)], **change})
            iteration = base / "iteration-1"
            if description:
                draft = run_script(script, str(source), "--iteration", str(iteration), "--proposal-file", str(proposal))
                assert draft.returncode == 0, draft.stdout + draft.stderr
                proposal = iteration / "improvement.json"
                original = proposal.read_bytes()
                stale = json.loads(original)
                stale["changes"][0]["before"] = "different version"
                write(base / "stale.json", stale)
                rejected = run_script(script, str(source), "--iteration", str(base / "stale"),
                                      "--proposal-file", str(base / "stale.json"), "--prepare-candidate")
                assert rejected.returncode == 2 and not (base / "stale" / "candidate").exists()
            prepared = run_script(script, str(source), "--iteration", str(iteration), "--proposal-file", str(proposal), "--prepare-candidate")
            assert prepared.returncode == 0, prepared.stdout + prepared.stderr
            if description:
                assert proposal.read_bytes() == original
            metadata = json.loads((iteration / "candidate.json").read_text(encoding="utf-8"))
            candidate = Path(metadata["candidate_path"])
            original_source = content_manifest(source)["digest"]
            assert "added by lifecycle test" not in (source / "SKILL.md").read_text(encoding="utf-8")
            assert "added by lifecycle test" in (candidate / "SKILL.md").read_text(encoding="utf-8")
            manifest = iteration / "checks.json"
            write(manifest, {"runs": [{"id": "validate", "argv": [PYTHON, "-B", str(SCRIPT_DIR / "validate_skill.py"), str(candidate)], "cwd": str(candidate), "expected_exit_code": 0},
                                     {"id": "marker", "argv": [PYTHON, "-c", "from pathlib import Path; assert 'added by lifecycle test' in Path('SKILL.md').read_text(encoding='utf-8'); print('ok')"], "cwd": str(candidate), "expect_stdout": "ok\n"}]})
            checks = iteration / "checks-result.json"
            verified = run_script("verify_run.py", "--manifest", str(manifest), "--output", str(checks), "--skill-path", str(candidate))
            assert verified.returncode == 0, verified.stdout + verified.stderr
            review = iteration / "review.json"
            review_value = {"schema_version": 1, "skill_name": source.name, "candidate_path": str(candidate), "candidate_digest": metadata["candidate_digest"],
                            "reviewer_id": "synthetic-test-reviewer", "implementer_id": "synthetic-test-author", "status": "passed", "findings": [],
                            "evidence": ["Synthetic engineering fixture; not an actual native review."], "reviewed_at": "2026-09-08T00:00:00Z"}
            write(review, review_value)
            acceptance = iteration / "acceptance.json"
            receipt = {"schema_version": 1, "skill_name": source.name, "source_digest": metadata["source_digest"], "candidate_path": str(candidate),
                       "candidate_digest": metadata["candidate_digest"], "proposal_sha256": metadata["proposal"]["sha256"],
                       "checks": [{"path": str(checks), "sha256": digest(checks)}], "review": {"path": str(review), "sha256": digest(review)}}
            write(acceptance, receipt)

            def apply():
                return run_script(script, str(source), "--iteration", str(iteration), "--apply", "--acceptance-file", str(acceptance))

            if description:
                from trigger_eval import read_description
                applied = apply()
                assert applied.returncode == 0, applied.stdout + applied.stderr
                assert read_description(source)[0] == change["description"]
                release = json.loads((iteration / "release.json").read_text(encoding="utf-8"))
                assert release["source_digest"] == content_manifest(source)["digest"] == metadata["candidate_digest"]
                return True, "description committed via accepted candidate"

            def rejected():
                result = apply()
                assert result.returncode != 0, "invalid receipt applied: " + result.stdout
                assert content_manifest(source)["digest"] == original_source
                assert not (iteration / "release.json").exists()

            no_acceptance = run_script("improve.py", str(source), "--iteration", str(iteration), "--apply")
            assert no_acceptance.returncode != 0
            for field, value in (("candidate_path", str(source)), ("source_digest", "0" * 64), ("candidate_digest", "0" * 64)):
                write(acceptance, {**receipt, field: value})
                rejected()
            write(acceptance, receipt)
            before = checks.read_bytes()
            checks.write_bytes(before + b" ")
            rejected()
            checks.write_bytes(before)
            bad_review = {**review_value, "reviewer_id": review_value["implementer_id"]}
            write(review, bad_review)
            write(acceptance, {**receipt, "review": {"path": str(review), "sha256": digest(review)}})
            rejected()
            write(review, review_value)
            write(acceptance, receipt)
            candidate_md = candidate / "SKILL.md"
            candidate_before = candidate_md.read_bytes()
            candidate_md.write_bytes(candidate_before + b"\nchanged\n")
            rejected()
            candidate_md.write_bytes(candidate_before)
            dry = iteration / "dry-result.json"
            assert run_script("verify_run.py", "--manifest", str(manifest), "--output", str(dry), "--skill-path", str(candidate), "--dry-run").returncode == 0
            write(acceptance, {**receipt, "checks": [{"path": str(dry), "sha256": digest(dry)}]})
            rejected()
            write(acceptance, receipt)
            # A real run tied to a different directory must not validate this candidate.
            wrong = iteration / "wrong-result.json"
            assert run_script("verify_run.py", "--manifest", str(manifest), "--output", str(wrong), "--skill-path", str(source)).returncode == 0
            write(acceptance, {**receipt, "checks": [{"path": str(wrong), "sha256": digest(wrong)}]})
            rejected()
            write(acceptance, receipt)
            saved_proposal = Path(metadata["proposal"]["path"])
            original_proposal = saved_proposal.read_bytes()
            saved_proposal.write_bytes(original_proposal + b" ")
            rejected()
            saved_proposal.write_bytes(original_proposal)
            source_md = source / "SKILL.md"
            source_before = source_md.read_bytes()
            source_md.write_bytes(source_before + b"\nconcurrent change\n")
            stale = apply()
            assert stale.returncode != 0 and source_md.read_bytes() == source_before + b"\nconcurrent change\n"
            source_md.write_bytes(source_before)
            applied = apply()
            assert applied.returncode == 0, applied.stdout + applied.stderr
            release = json.loads((iteration / "release.json").read_text(encoding="utf-8"))
            assert release["status"] == "unsynced"
            assert content_manifest(source)["digest"] == metadata["candidate_digest"]
            assert release["source_digest"] == metadata["candidate_digest"]
            assert run_script("build_index.py", str(source.parent), "--check").returncode == 0
            package = run_script("package_skill.py", str(source), "--output", str(base / "dist"))
            assert package.returncode == 0, package.stdout + package.stderr
            from install_skill import install_skill
            import skill_transaction as tx
            runtime_root = base / "runtime"
            release_file = iteration / "release.json"
            archive = base / "dist" / "demo-skill.skill"
            original_atomic = tx.atomic_write

            def fail_runtime_index(path, data):
                if path == runtime_root / "index.json":
                    raise OSError("synthetic runtime index failure")
                return original_atomic(path, data)

            with patch.object(tx, "atomic_write", side_effect=fail_runtime_index):
                try:
                    install_skill(archive, runtime_root, release_file=release_file)
                    raise AssertionError("faulted installation passed")
                except OSError:
                    pass
            assert content_manifest(source)["digest"] == metadata["candidate_digest"]
            assert not (runtime_root / source.name).exists()
            assert json.loads(release_file.read_text(encoding="utf-8"))["status"] == "unsynced"
            runtime = install_skill(archive, runtime_root, release_file=release_file)
            assert content_manifest(runtime, "runtime")["digest"] == release["runtime_digest"]
            status = run_script("skill_manifest.py", str(source), "--runtime", str(runtime), "--release-file", str(release_file), "--json")
            assert status.returncode == 0 and json.loads(status.stdout)["comparison"]["status"] == "published", status.stdout + status.stderr
            from skill_manifest import release_summary
            from build_index import build_document
            broken_release = json.loads(release_file.read_text(encoding="utf-8"))
            broken_release["package"] = None
            assert release_summary(broken_release) is None
            index_before = (runtime_root / "index.json").read_bytes()
            broken_index = json.loads(index_before)
            broken_index["skills"][0]["release"] = broken_release
            try:
                build_document([{"name": source.name, "metadata": {}}], broken_index)
                raise AssertionError("malformed old release silently discarded")
            except ValueError:
                pass
            assert (runtime_root / "index.json").read_bytes() == index_before
            runtime_before = content_manifest(runtime)["digest"]
            metadata_file = iteration / "candidate.json"
            metadata_bytes = metadata_file.read_bytes()
            metadata_file.unlink()
            try:
                missing_status = run_script("skill_manifest.py", str(source), "--runtime", str(runtime), "--release-file", str(release_file), "--json")
                assert missing_status.returncode == 0 and json.loads(missing_status.stdout)["comparison"]["status"] == "unsynced", missing_status.stdout + missing_status.stderr
                install_skill(archive, runtime_root, force=True, release_file=release_file)
                raise AssertionError("missing frozen candidate metadata accepted")
            except ValueError:
                pass
            finally:
                metadata_file.write_bytes(metadata_bytes)
            assert content_manifest(runtime)["digest"] == runtime_before
            review_before = review.read_bytes()
            review.write_bytes(review_before + b" ")
            try:
                install_skill(archive, runtime_root, force=True, release_file=release_file)
                raise AssertionError("post-commit altered review accepted")
            except ValueError:
                pass
            assert content_manifest(runtime)["digest"] == runtime_before
            review.write_bytes(review_before)
            install_skill(archive, runtime_root, force=True, release_file=release_file)
            assert json.loads(release_file.read_text(encoding="utf-8"))["status"] == "published"
            assert run_script("build_index.py", str(runtime_root), "--profile", "runtime", "--check").returncode == 0
        return True, "candidate/receipt guards / accepted commit / runtime rollback and retry / nested evidence tamper / publication"

    def candidate_preflight_contract():
        """Invalid/reused iterations fail before proposal files can be written."""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "demo-skill"
            make_contract_skill(source, 1)
            invalid_iteration = source / "iteration-inside-source"
            invalid = run_script("improve.py", str(source), "--iteration", str(invalid_iteration), "--mode", "offline")
            if invalid.returncode != 2 or invalid_iteration.exists() or "source 技能目录内" not in (invalid.stdout + invalid.stderr):
                return False, "非法 iteration 未在副作用前拒绝"

            iteration = Path(tmp) / "iteration-existing-candidate"
            candidate = iteration / "candidate" / source.name
            candidate.mkdir(parents=True)
            reused = run_script("improve.py", str(source), "--iteration", str(iteration), "--mode", "offline")
            ok = reused.returncode == 2 and not (iteration / "improvement.json").exists() and "已有 candidate" in (reused.stdout + reused.stderr)
            return ok, "非法路径和已有 candidate 均在 proposal 写入前拒绝"

    def delivery_output_contract():
        """Delivery evidence defaults to stdout and never overwrites a receipt."""
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "verify-delivery.json"
            delivery_script = str(SKILLS_ROOT / "skill-create" / "evals" / "verify_delivery.py")
            default = run_script(delivery_script, timeout=60)
            if default.returncode != 0:
                return False, f"default stdout report failed: {default.stderr.strip()}"
            try:
                default_report = json.loads(default.stdout)
            except json.JSONDecodeError as exc:
                return False, f"default stdout 非 JSON: {exc}"
            if default_report.get("passed") is not True:
                return False, "default stdout report 未通过"
            first = run_script(delivery_script, "--output", str(output), timeout=60)
            if first.returncode != 0 or not output.is_file():
                return False, f"returncode={first.returncode} output_exists={output.is_file()} stdout={first.stdout.strip()} stderr={first.stderr.strip()}"
            original = output.read_bytes()
            second = run_script(delivery_script, "--output", str(output), timeout=60)
            ok = second.returncode == 2 and output.read_bytes() == original and "拒绝覆盖" in second.stderr
            return ok, "显式 output exclusive create / collision guard"

    lifecycle_tests = [
        ("content identity and runtime correspondence", lifecycle_manifest_contract),
        ("description report attribution", description_report_contract),
        ("description acceptance and source commit", lambda: lifecycle_candidate_contract(description=True)),
        ("candidate acceptance and source commit", lifecycle_candidate_contract),
        ("candidate preflight guards", candidate_preflight_contract),
    ]
    if args.lifecycle_only:
        results.extend(check(name, fn) for name, fn in lifecycle_tests)
        print(f"结果: {results.count(True)}/{len(results)} 通过")
        return 0 if all(results) else 1

    contract_tests = [
        ("openai.yaml adapter contract", adapter_contract),
        ("source/runtime validation contract", validation_contract),
        ("init evals opt-in trigger", init_evals_contract),
        ("package rejects incomplete source", package_rejects_incomplete_source),
        ("verify deliverable gate", verify_deliverable_check),
        ("package + install roundtrip", package_install_roundtrip),
        ("delivery evidence output guard", delivery_output_contract),
    ]
    scoring_tests = [
        ("v2 eval contract and recursive grading materials", v2_eval_contract),
        ("scoring input contract", scoring_input_contract),
        ("rubric repeat verdict and evidence", rubric_repeat_contract),
        ("scoring execution retries and failure invalidation", scoring_execution_contract),
        ("aggregate incomplete and invalid scores", aggregate_incomplete_scores),
        ("aggregate rubric summary", aggregate_rubric_summary),
        ("aggregate common comparison basis", aggregate_common_comparison_contract),
    ]
    recovery_tests = [
        ("proposal candidate and validation", recovery_proposals),
        ("description candidate and validation", recovery_descriptions),
        ("transaction fault rollback", recovery_faults),
        ("install recovery and registration", recovery_install),
        ("atomic index and retained recovery", recovery_index_and_backup),
    ]
    if args.recovery_only:
        results.extend(check(name, fn) for name, fn in recovery_tests)
        print(f"结果: {results.count(True)}/{len(results)} 通过")
        return 0 if all(results) else 1
    if args.adapter_only:
        results.append(check("openai.yaml adapter contract", adapter_contract))
        print(f"结果: {results.count(True)}/{len(results)} 通过")
        return 0 if all(results) else 1
    if args.scoring_only:
        results.extend(check(name, fn) for name, fn in scoring_tests)
        print(f"结果: {results.count(True)}/{len(results)} 通过")
        return 0 if all(results) else 1
    results.extend(check(name, fn) for name, fn in contract_tests)
    if args.contract_only:
        print(f"结果: {results.count(True)}/{len(results)} 通过")
        return 0 if all(results) else 1
    results.extend(check(name, fn) for name, fn in scoring_tests)
    results.extend(check(name, fn) for name, fn in recovery_tests)
    results.extend(check(name, fn) for name, fn in lifecycle_tests)

    results.append(check("validate skill-create", validate_skill_creator))
    results.append(check("cli echo smoke", cli_echo))
    results.append(check("cli timeout kills tree", cli_timeout_kill))
    results.append(check("api key resolution + max_tokens", api_key_resolution))
    results.append(check("api backend metadata", backend_metadata_api))
    results.append(check("cli backend metadata", backend_metadata_cli))
    results.append(check("eval_runner records backend metadata", eval_runner_records_backend))
    results.append(check("eval_runner prepare/dry-run contract", eval_runner_prepare_contract))
    results.append(check("grading material completeness gate", grading_material_gate_contract))
    results.append(check("analyze offline writes analysis event", analyze_offline_writes_trace))
    results.append(check("improve offline reports proposal", improve_offline_reports_proposal))
    results.append(check("review syncs feedback to trace", review_syncs_feedback_to_trace))
    results.append(check("materialize extracts files", materialize_extracts_files))
    results.append(check("aggregate staged preliminary+final", aggregate_staged_summary))
    results.append(check("skill review offline", skill_review_offline))
    results.append(check("check assertions gate", check_assertions_gate))
    results.append(check("materialize skips placeholder", materialize_skips_placeholder))
    results.append(check("parse_executor windows path", parse_winpath))
    results.append(check("token budget stop", budget_stop))
    results.append(check("trace logger roundtrip", trace_roundtrip))
    results.append(check("build_index check", build_index_check))
    results.append(check("loader catalog", loader_catalog))

    print()
    failed = results.count(False)
    print(f"结果: {len(results) - failed}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
