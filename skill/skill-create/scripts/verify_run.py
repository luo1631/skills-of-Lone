#!/usr/bin/env python3
"""Run a trusted local JSON manifest and verify its declared results.

The manifest is an explicit list of argv arrays.  It is intentionally small:
it is a delivery check, not a general test DSL.  Commands are passed to the
existing executor, never through a shell.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from numbers import Real
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from executor import run_task  # noqa: E402


def _content_digest(root: Path) -> str:
    from skill_manifest import content_manifest  # type: ignore
    return str(content_manifest(root, profile="source")["digest"])


_RUN_KEYS = {
    "id", "argv", "cwd", "stdin", "timeout_s", "expected_exit_code",
    "expect_stdout", "expect_stdout_json",
}


def _strict_constant(value: str):
    raise ValueError(f"JSON 不允许 NaN/Infinity: {value}")


def _strict_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"JSON 不允许非有限数字: {value}")
    return number


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=_strict_constant, parse_float=_strict_float)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"无法读取合法 JSON manifest: {path}: {exc}") from exc


def _finite_number(value, label: str) -> None:
    if (isinstance(value, bool) or not isinstance(value, Real) or
            (isinstance(value, float) and not math.isfinite(value))):
        raise ValueError(f"{label} 必须是有限数字且不能是 bool")


def _json_equal(actual, expected) -> bool:
    """JSON equality with bool/number separation and exact object keys."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if actual is None or expected is None:
        return actual is None and expected is None
    if isinstance(actual, Real) and isinstance(expected, Real):
        finite = all(not isinstance(value, float) or math.isfinite(value) for value in (actual, expected))
        return finite and actual == expected
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, dict):
        return set(actual) == set(expected) and all(
            _json_equal(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(
            _json_equal(a, e) for a, e in zip(actual, expected)
        )
    return actual == expected


def _validate_manifest(data, manifest_path: Path, output_path: Path) -> list[dict]:
    if not isinstance(data, dict) or set(data) - {"runs"}:
        raise ValueError("manifest 必须是只含 runs 的 JSON 对象")
    runs = data.get("runs")
    if not isinstance(runs, list) or not runs:
        raise ValueError("manifest.runs 必须是非空数组")
    if output_path == manifest_path:
        raise ValueError("--output 不能覆盖 manifest")

    checked: list[dict] = []
    seen: set[str] = set()
    base = manifest_path.parent
    for index, item in enumerate(runs):
        label = f"runs[{index}]"
        if not isinstance(item, dict) or set(item) - _RUN_KEYS:
            raise ValueError(f"{label} 必须是含已知字段的对象")
        run_id = item.get("id")
        if not isinstance(run_id, str) or not run_id.strip() or run_id in seen:
            raise ValueError(f"{label}.id 必须非空且唯一")
        seen.add(run_id)
        argv = item.get("argv")
        if (not isinstance(argv, list) or not argv or
                any(not isinstance(part, str) or not part for part in argv)):
            raise ValueError(f"{label}.argv 必须是非空字符串数组")
        cwd_value = item.get("cwd", ".")
        if not isinstance(cwd_value, str) or not cwd_value.strip():
            raise ValueError(f"{label}.cwd 必须是非空字符串")
        cwd = (base / cwd_value).resolve() if not os.path.isabs(cwd_value) else Path(cwd_value).resolve()
        if not cwd.is_dir():
            raise ValueError(f"{label}.cwd 不是目录: {cwd}")
        if "stdin" in item and not isinstance(item["stdin"], str):
            raise ValueError(f"{label}.stdin 必须是字符串")
        if "timeout_s" in item:
            _finite_number(item["timeout_s"], f"{label}.timeout_s")
            if item["timeout_s"] <= 0:
                raise ValueError(f"{label}.timeout_s 必须大于 0")
        if "expected_exit_code" in item:
            code = item["expected_exit_code"]
            if type(code) is not int:
                raise ValueError(f"{label}.expected_exit_code 必须是整数，不能是 bool")
        has_text = "expect_stdout" in item
        has_json = "expect_stdout_json" in item
        if has_text and has_json:
            raise ValueError(f"{label} 不能同时指定 expect_stdout 与 expect_stdout_json")
        if has_text and not isinstance(item["expect_stdout"], str):
            raise ValueError(f"{label}.expect_stdout 必须是字符串")
        if not ("expected_exit_code" in item or has_text or has_json):
            raise ValueError(f"{label} 至少需要一个期望检查")
        # A stdout assertion without an explicit exit expectation still requires
        # the normal successful process exit; non-zero output must not pass.
        if "expected_exit_code" not in item:
            item = {**item, "expected_exit_code": 0}
        checked.append({**item, "id": run_id, "argv": argv, "cwd": str(cwd)})
    return checked


def _check_stdout(result: str, item: dict) -> tuple[bool, str]:
    if "expect_stdout" in item:
        ok = result == item["expect_stdout"]
        return ok, "stdout exact match" if ok else "stdout 与 expect_stdout 不一致"
    if "expect_stdout_json" not in item:
        return True, "未声明 stdout 检查"
    try:
        actual = json.loads(result, parse_constant=_strict_constant, parse_float=_strict_float)
    except (json.JSONDecodeError, ValueError) as exc:
        return False, f"stdout 不是合法 JSON: {exc}"
    expected = item["expect_stdout_json"]
    ok = _json_equal(actual, expected)
    return ok, "stdout JSON match" if ok else "stdout JSON 值/类型/键不匹配"


def _execute(items: list[dict], dry_run: bool, skill_path: Path | None = None) -> dict:
    records = []
    digest_before = _content_digest(skill_path) if skill_path is not None else None
    mutation_detected = False
    for item in items:
        base = {
            "id": item["id"], "argv": list(item["argv"]), "cwd": item["cwd"],
            "stdin": item.get("stdin", ""),
            "expected": {key: item[key] for key in ("expected_exit_code", "expect_stdout", "expect_stdout_json") if key in item},
        }
        if dry_run:
            records.append({**base, "stdout": None, "stderr": None, "exit_code": None, "status": "not_run"})
            continue
        result = run_task(
            item["argv"], item.get("stdin", ""), cwd=Path(item["cwd"]),
            timeout_s=item.get("timeout_s", 600), task_via="stdin",
        )
        checks = []
        if "expected_exit_code" in item:
            ok = result.exit_code == item["expected_exit_code"]
            checks.append({"name": "exit_code", "passed": ok})
        stdout_ok, stdout_detail = _check_stdout(result.stdout, item)
        if "expect_stdout" in item or "expect_stdout_json" in item:
            checks.append({"name": "stdout", "passed": stdout_ok, "detail": stdout_detail})
        if result.execution_error:
            checks.append({"name": "execution", "passed": False, "detail": result.execution_error})
        passed = bool(checks) and all(check["passed"] for check in checks)
        if skill_path is not None and _content_digest(skill_path) != digest_before:
            mutation_detected = True
        records.append({
            **base,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "exit_code": result.exit_code,
            "duration_ms": result.duration_ms,
            "status": "passed" if passed else "failed",
            "checks": checks,
        })
    digest_after = _content_digest(skill_path) if skill_path is not None else None
    if skill_path is not None and digest_after != digest_before:
        mutation_detected = True
    status = "not_run" if dry_run else ("passed" if all(r["status"] == "passed" for r in records) else "failed")
    if mutation_detected:
        status = "failed"
    return {"status": status, "runs": records, "mutation_detected": mutation_detected,
            **({"candidate_path": str(skill_path.resolve()), "candidate_digest_before": digest_before,
                "candidate_digest_after": digest_after} if skill_path is not None else {})}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="验证可信本地 JSON manifest 中的显式 argv 命令")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true", help="只写计划，所有 run 标为 not_run")
    parser.add_argument("--skill-path", type=Path, help="候选技能目录；检查期间内容变化会使结果失败")
    args = parser.parse_args(argv)
    manifest = args.manifest.resolve()
    output = args.output.resolve()
    try:
        items = _validate_manifest(_read_json(manifest), manifest, output)
        if args.skill_path and (args.skill_path.is_symlink() or (getattr(args.skill_path, "is_junction", lambda: False)())):
            raise ValueError("--skill-path 不能是符号链接或联接点")
        skill_path = args.skill_path.resolve() if args.skill_path else None
        if skill_path is not None and not (skill_path / "SKILL.md").is_file():
            raise ValueError(f"--skill-path 不是技能目录: {skill_path}")
        result = _execute(items, args.dry_run, skill_path)
        result = {"manifest": str(manifest), "dry_run": args.dry_run, **result}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0 if result["status"] in ("passed", "not_run") else 1
    except (OSError, ValueError) as exc:
        print(f"verify_run failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
