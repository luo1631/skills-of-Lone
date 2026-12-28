"""Audit historical banks with their own frozen protocol without editing receipts."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from api_budget import load
from bank_registry import relative
from paired import HERE, file_hash


# v1/v2 did not freeze their reporter. Pin the compatibility auditor saved
# before the v3 migration. New plans include their reporter in protocol.json.
_LEGACY_REPORTER = (HERE.parent / "system-repair-20261120/before/skill/evaluations/harness/bank_report.py",
                    "e4b648932c25625fb5f7d88160703e812881d29bd7717a5b3fc9331e027f29d6")
_LEGACY_VERSIONS = {"curated-four-blind-v1", "curated-four-blind-v2"}
_REPORTER = "evaluations/harness/bank_report.py"

_LAUNCH = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from bank_registry import qualified_plan
import bank_report

run = Path(sys.argv[2])
plan = qualified_plan(run)
if hasattr(bank_report, 'add_human_reviews'):
    print(json.dumps(bank_report.report(run, plan, write=False), ensure_ascii=False))
else:
    amounts, latest, _, costs = bank_report.ledger(run, plan)
    pending = {slot.split('/')[0] for slot in costs['pending_slots']}
    revisions = bank_report.revisions(run)
    rows = []
    for key in plan['selected']:
        path = run / 'cases' / key / 'result.json'
        if key in pending or not path.exists():
            continue
        if json.loads(path.read_text(encoding='utf-8')).get('superseded_before_judging') and key not in revisions:
            continue
        row = bank_report.bind(run, plan, key, latest, revisions.get(key))
        row['total_nusd'] = sum(amounts[key].values())
        rows.append(row)
    print(json.dumps({'cost': costs, 'rows': rows}, ensure_ascii=False))
"""


def audit_archive(run):
    plan = load(run / "matrix-plan.json")
    protocol = run / "protocol.json"
    if file_hash(protocol) != plan["protocol"] or not (run / "costs.sqlite").is_file():
        raise ValueError("Archived bank must have its original protocol and receipt ledger")
    files = load(protocol)
    frozen = (run / "protocol-source").resolve()
    with TemporaryDirectory(prefix="bank-audit-", dir=run.parent) as temporary:
        scratch = Path(temporary)
        for path, expected in files.items():
            name = relative(path)
            source = frozen / name
            if not source.resolve().is_relative_to(frozen) or file_hash(source) != expected:
                raise ValueError("Changed archived protocol: " + name)
            target = scratch / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        if _REPORTER not in files:
            source, expected = _LEGACY_REPORTER
            if plan["version"] not in _LEGACY_VERSIONS or not source.is_file() or file_hash(source) != expected:
                raise ValueError("Missing or changed archived report interpreter")
            shutil.copyfile(source, scratch / _REPORTER)
        command = [sys.executable, "-I", "-B", "-X", "utf8", "-c", _LAUNCH, str(scratch / "evaluations/harness"), str(run)]
        completed = subprocess.run(command, cwd=scratch, capture_output=True, encoding="utf-8", timeout=60)
        if completed.returncode:
            raise ValueError("Archived bank could not reconcile its original evidence:\n" + completed.stderr.strip())
        return json.loads(completed.stdout)
