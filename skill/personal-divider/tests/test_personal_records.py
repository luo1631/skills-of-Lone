"""Deterministic checks use only constructed records in temporary directories."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = Path(os.environ.get("PERSONAL_DIVIDER_TEST_SCRIPT", str(SKILL / "scripts/personal_records.py")))
spec = importlib.util.spec_from_file_location("records_under_test", SCRIPT)
records = importlib.util.module_from_spec(spec)
spec.loader.exec_module(records)
records.SKILL_ROOT = SKILL
SET = "00000000-0000-4000-8000-000000000001"


def entry(entry_id, *, revision=1, uses="none", history="none", scope="shared", state=None, body="构造材料",
          source="user-report:2026-10-26/测试材料，非真实用户信息"):
    state = state or ("current" if entry_id.startswith("BG") else "proposed")
    return (f"\n## {entry_id} — 构造条目\n- revision: {revision}\n- kind: self_report\n"
            f"- checked: 2026-10-26\n- scope: {scope}\n"
            f"- source: {source}\n"
            f"- state: {state}\n- uses: {uses}\n- history: {history}\n\n{body}\n")


def write_records(root, current="", decisions=""):
    for role, content in (("current", current), ("decisions", decisions)):
        (root / records.FILES[role]).write_text(f"# 构造记录\n\nrecord-set: {SET}\nfile-role: {role}\n" + content, encoding="utf-8")


class RecordsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="personal-divider-test-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_priority_and_read_only_location(self):
        explicit, env, config = (self.root / name for name in ("explicit", "env", "config"))
        for path in (explicit, env, config):
            path.mkdir()
        with patch.dict(os.environ, {"PERSONAL_DIVIDER_HOME": str(env), "CODEX_HOME": str(config)}, clear=False):
            self.assertEqual(records.resolve_root(str(explicit)), (explicit, "explicit"))
            self.assertEqual(records.resolve_root(), (env, "PERSONAL_DIVIDER_HOME"))
            with patch.dict(os.environ, {"PERSONAL_DIVIDER_HOME": ""}, clear=False):
                self.assertEqual(records.resolve_root(), (config, "CODEX_HOME/default"))
        self.assertEqual(list(explicit.iterdir()), [])
        self.assertEqual(list(env.iterdir()), [])
        self.assertEqual(list(config.iterdir()), [])

    def test_default_home_fallback(self):
        codex = self.root / ".codex"
        codex.mkdir()
        with patch.dict(os.environ, {"PERSONAL_DIVIDER_HOME": "", "CODEX_HOME": ""}, clear=False), patch.object(Path, "home", return_value=self.root):
            self.assertEqual(records.resolve_root()[0], codex)

    def test_init_only_missing_preserves_original_bytes(self):
        write_records(self.root, entry("BG-0001", body="保留\r\n人工补充"))
        current = self.root / records.FILES["current"]
        original = current.read_bytes()
        (self.root / records.FILES["decisions"]).unlink()
        created = records.initialize(self.root)
        self.assertEqual(created, [str(self.root / records.FILES["decisions"])])
        self.assertEqual(current.read_bytes(), original)
        self.assertEqual(records.initialize(self.root), [])
        self.assertEqual(records.check_records(self.root)["status"], "valid")

    def test_mixed_record_sets_stop_without_rewrite(self):
        write_records(self.root)
        decisions = self.root / records.FILES["decisions"]
        decisions.write_text(decisions.read_text(encoding="utf-8").replace(SET, "00000000-0000-4000-8000-000000000002"), encoding="utf-8")
        original = decisions.read_bytes()
        with self.assertRaisesRegex(ValueError, "record-set 冲突"):
            records.initialize(self.root)
        self.assertEqual(decisions.read_bytes(), original)
        self.assertEqual(records.check_records(self.root)["status"], "invalid")

    def test_partial_init_retains_truthful_created_receipt_and_can_resume(self):
        original_open = Path.open
        created = []

        def failing_open(path, *args, **kwargs):
            if path.name == records.FILES["decisions"] and args and args[0] == "x":
                raise PermissionError("构造第二文件写入失败")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", failing_open):
            with self.assertRaises(PermissionError):
                records.initialize(self.root, created)
        self.assertEqual(created, [str(self.root / records.FILES["current"])])
        original = (self.root / records.FILES["current"]).read_bytes()
        records.initialize(self.root)
        self.assertEqual((self.root / records.FILES["current"]).read_bytes(), original)
        self.assertEqual(records.check_records(self.root)["status"], "valid")

    def test_missing_parent_and_relative_path_rejected(self):
        missing = self.root / "missing" / "nested"
        with self.assertRaisesRegex(ValueError, "不存在或不可达"):
            records.resolve_root(str(missing))
        self.assertFalse(missing.exists())
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            records.resolve_root("relative")

    def test_file_parent_and_package_location_rejected(self):
        occupied = self.root / "occupied"
        occupied.write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            records.resolve_root(str(occupied))
        package = self.root / "some-skill"
        package.mkdir()
        (package / "SKILL.md").write_text("# package", encoding="utf-8")
        nested = package / "private"
        nested.mkdir()
        with self.assertRaisesRegex(ValueError, "技能包外"):
            records.resolve_root(str(nested))
        with self.assertRaisesRegex(ValueError, "技能包外"):
            records.resolve_root(str(SKILL))

    def test_symlink_root_or_record_rejected(self):
        actual = self.root / "actual"
        actual.mkdir()
        linked = self.root / "linked"
        try:
            linked.symlink_to(actual, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"系统不允许构造 symlink: {exc}")
        with self.assertRaisesRegex(ValueError, "链接或 junction"):
            records.resolve_root(str(linked))
        (actual / records.FILES["current"]).symlink_to(self.root / "elsewhere.md")
        with self.assertRaisesRegex(ValueError, "链接或 junction"):
            records.resolve_root(str(actual))

    def test_cli_init_json_and_no_private_stdout(self):
        command = [sys.executable, "-B", str(SCRIPT), "--root", str(self.root), "--init", "--check"]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["check"], {"status": "valid", "entry_count": 0, "errors": []})
        write_records(self.root, entry("BG-0001", body="NEVER_PRINT_PRIVATE_BODY"))
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.root)], capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("NEVER_PRINT_PRIVATE_BODY", result.stdout)

    def test_current_correction_invalidates_live_summary(self):
        # Independent contract: current correction wins; old live dependency must fail.
        write_records(self.root, entry("BG-0001", revision=2, body="当前每周四小时"), entry("DEC-0001", uses="BG-0001@1", body="旧摘要仍按每周十小时推荐双线并行"))
        result = records.check_records(self.root)
        self.assertEqual(result["status"], "invalid")
        self.assertTrue(any("uses 版本不匹配" in error for error in result["errors"]))

    def test_correction_preserves_legal_history_and_unaccepted_proposal(self):
        write_records(self.root, entry("BG-0001", revision=2, body="当前每周四小时"),
                      entry("DEC-0001", history="BG-0001@1", state="archived", body="当时决定双线尝试，历史决定不改写") +
                      entry("DEC-0002", uses="BG-0001@2", state="proposed", body="现在建议先做一条线；尚未被用户接受"))
        self.assertEqual(records.check_records(self.root)["status"], "valid")

    def test_remove_cleans_derived_record_without_resurrection(self):
        write_records(self.root, "", entry("DEC-0001", uses="BG-0001@1", body="被移除的旧约束仍在摘要 SECRET_SENTINEL"))
        self.assertEqual(records.check_records(self.root)["status"], "invalid")
        # Apply the explicitly requested removal to BOTH managed records, not a tombstone.
        write_records(self.root, "", entry("DEC-0001", body="该建议未接受；当前方案待用户提供新约束"))
        self.assertEqual(records.check_records(self.root)["status"], "valid")
        for name in records.FILES.values():
            text = (self.root / name).read_text(encoding="utf-8")
            self.assertNotIn("SECRET_SENTINEL", text)
            self.assertNotIn("BG-0001", text)

    def test_cross_project_dependency_rejected(self):
        write_records(self.root, entry("BG-0001", scope="project:B"), entry("DEC-0001", scope="project:A", uses="BG-0001@1"))
        result = records.check_records(self.root)
        self.assertEqual(result["status"], "invalid")
        self.assertTrue(any("范围不兼容" in error for error in result["errors"]))

    def test_source_id_revision_and_cycle_errors(self):
        bad_source = entry("BG-0001", uses="DEC-0001@1").replace("user-report:2026-10-26/测试材料，非真实用户信息", "[陷阱](javascript:alert(1))")
        write_records(self.root, bad_source, entry("DEC-0001", uses="BG-0001@1"))
        result = records.check_records(self.root)
        self.assertTrue(any("source" in error for error in result["errors"]))
        self.assertTrue(any("循环依赖" in error for error in result["errors"]))
        write_records(self.root, entry("BG-0001") + entry("BG-0001"), entry("DEC-0001", uses="BG-9999@1"))
        result = records.check_records(self.root)
        self.assertTrue(any("重复 ID" in error for error in result["errors"]))
        self.assertTrue(any("未知引用" in error for error in result["errors"]))

    def test_supported_sources_and_claim_type_limit(self):
        self.assertTrue(records.valid_source("[来源](https://example.com/source#part)", "source_fact"))
        self.assertTrue(records.valid_source("[证据](<" + str(self.root / "evidence notes.md") + ">)", "observation"))
        self.assertFalse(records.valid_source("user-report:2026-10-26/当前消息", "observation"))
        self.assertFalse(records.valid_source("[来源](../other-project/secret.md)", "source_fact"))

    def test_self_report_source_date_is_valid_and_can_predate_review(self):
        write_records(self.root, entry("BG-0001", source="user-report:2024-02-29/构造来源"))
        self.assertEqual(records.check_records(self.root)["status"], "valid")
        write_records(self.root, entry("BG-0001", source="user-report:2025-02-29/构造来源"))
        self.assertEqual(records.check_records(self.root),
                         {"status": "invalid", "entry_count": 1,
                          "errors": ["BG-0001: source 缺失或不安全/不支持"]})

    def test_check_accepts_current_and_legacy_chat_links_without_rewriting_sources(self):
        current_source = f"[当前聊天](codex://threads/{SET}#message-3)"
        legacy_source = f"[旧聊天](thread://{SET}?hostId=local)"
        write_records(self.root, entry("BG-0001", source=current_source), entry("DEC-0001", source=legacy_source))
        paths = [self.root / name for name in records.FILES.values()]
        original = [path.read_bytes() for path in paths]

        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--root", str(self.root), "--check"],
                                capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["check"], {"status": "valid", "entry_count": 2, "errors": []})
        self.assertEqual([path.read_bytes() for path in paths], original)
        self.assertTrue(records.valid_source(f"[旧聊天](<thread://{SET}>)", "source_fact"))

    def test_unsupported_chat_sources_are_refused(self):
        for target in ("thread://", "thread://not-a-chat?hostId=local", f"thread://{SET}/message",
                       f"thread://{SET}?hostId=", "codex://threads/", "codex://threads/..", "codex://thread/identifier",
                       "codex://threads/has space", "javascript:alert(1)"):
            with self.subTest(target=target):
                self.assertFalse(records.valid_source(f"[聊天]({target})", "source_fact"))

    def test_markdown_fences_do_not_create_entries_or_fields(self):
        code = ("\n````markdown\n## BG-9999 — 只是示例\n- revision: 999\n"
                "```\nfile-role: wrong\n````\n"
                "~~~markdown\n## DEC-9999 — 另一个例子\n- state: chosen\n~~~\n")
        write_records(self.root, entry("BG-0001", body="正文中可附示例" + code), entry("DEC-0001", uses="BG-0001@1"))
        current = self.root / records.FILES["current"]
        text = current.read_text(encoding="utf-8")
        # A heading inside a fence before the header must not truncate header discovery.
        current.write_text(text.replace("record-set:", "```markdown\n## BG-8888 — 示例\n```\nrecord-set:", 1), encoding="utf-8")
        result = records.check_records(self.root)
        self.assertEqual(result, {"status": "valid", "entry_count": 2, "errors": []})

    def test_unclosed_fence_is_reported(self):
        write_records(self.root, entry("BG-0001", body="```markdown\n未闭合"))
        result = records.check_records(self.root)
        self.assertEqual(result["status"], "invalid")
        self.assertTrue(any("未闭合代码块" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
