"""Freeze the curated ID bank and qualify each task through its real adapter."""
from __future__ import annotations

import importlib
import json
import os
import random
import shutil
from pathlib import Path
from uuid import uuid4

from api_budget import CAP, LUNA, SOL, digest, load, save
from bank_assessment import DEFAULT_ASSESSMENT, VERSION, assessment_options, freeze_card
import directory_bank
from eval_material import copy_frozen
from matrix import ARMS
from paired import HERE, SKILLS, content_manifest, ensure_same, file_hash, file_map

GROUPS = {"bank_visual": ("art-direction", "dataviz", "desktop-builder", "front-style"),
          "bank_technical": ("agent-built", "3d-builder", "project-investigator", "skill-create"),
          "bank_decisions": ("personal-divider", "project-memory", "skill-manage", "skill-search", "study-helper", "workspace-maintainer")}
MODEL_ARMS = {"luna": ("without", "with"), "sol": ("sol_without", "sol_with")}
EXECUTION = {"with": [LUNA, "high", "standard"], "without": [LUNA, "high", "standard"],
             "sol_with": [SOL, "high", "batch"], "sol_without": [SOL, "high", "batch"]}
ACTOR_OUTPUT_LIMIT = 12_000
INPUT_PAGE_CHARS = 16_000


def actor_budget(cases, output_limit, input_page_chars):
    if type(output_limit) is not int or not 32 <= output_limit <= 128_000:
        raise ValueError("Actor output limit must be between 32 and 128000 tokens")
    if type(input_page_chars) is not int or input_page_chars < 1:
        raise ValueError("Input page size must be a positive number of characters")
    return {"input_page_chars": input_page_chars, "output_limits": dict.fromkeys(cases, output_limit)}


def arms(plan):
    return tuple(arm for arm in ARMS if arm in plan["execution"])


def execution_for(models):
    return {arm: EXECUTION[arm] for arm in ARMS if any(arm in MODEL_ARMS[model] for model in models)}


def module(skill, identifier=None):
    from bank_ladder import CASES

    if (skill, identifier) in CASES:
        return importlib.import_module("bank_ladder")
    return importlib.import_module(next(mod for mod, skills in GROUPS.items() if skill in skills))


def case_key(skill, identifier):
    return f"{skill}-{identifier:02}"


def relative(name):
    path = Path(name)
    if not name or path.is_absolute() or path.anchor or ".." in path.parts or ":" in name:
        raise ValueError(f"Unsafe task path: {name}")
    return path.as_posix()


def write_frozen(raw, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        dest.write_bytes(raw)
    if dest.read_bytes() != raw:
        raise ValueError(f"Frozen input differs: {dest}")


def protocol(version=VERSION):
    if version == directory_bank.VERSION:
        common = ("api_budget", "bank_assessment", "bank_registry", "bank_report", "bank_run", "batch_meter",
                  "directory_bank", "eval_material", "matrix", "matrix_grade", "paired", "response_protocol")
        files = [HERE / (module + ".py") for module in common]
        files += [SKILLS / "skill-create/scripts" / (module + ".py")
                  for module in ("skill_manifest", "skillmd", "validate_evals")]
        return {p.relative_to(SKILLS).as_posix(): file_hash(p) for p in sorted(files)}
    # The adapters may replay an existing verifier or fixture directly from source.
    roots = [HERE, *(SKILLS / skill / directory for skills in GROUPS.values()
                     for skill in skills for directory in ("evals", "scripts"))]
    paths = (p for root in roots for p in root.rglob("*") if p.is_file()
             and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")
             and not (p.parent == HERE and (p.suffix == ".md" or p.name.startswith("test_")
                                            or p.name == "audit_round.py")))
    return {p.relative_to(SKILLS).as_posix(): file_hash(p) for p in sorted(paths)}


def catalog():
    from validate_evals import FIVE_LEVEL_SUITE, validate_evals_json

    selection = load(HERE / "bank-selection.json")
    registry = {entry["name"]: entry for entry in load(SKILLS / "index.json")["skills"]}
    groups = selection["skills"]
    missing = groups.keys() - registry.keys()
    if missing:
        raise ValueError(f"Curated bank contains unregistered skills: {sorted(missing)}")
    tasks = {}
    for skill, group in groups.items():
        source = Path(relative(group["source"]))
        if source.parent != Path("skill", skill, "evals") or source.suffix != ".json":
            raise ValueError(f"Selected bank must belong to {skill}/evals: {source}")
        bank = SKILLS / skill / "evals" / source.name
        if file_hash(bank) != group["curated_sha256"]:
            raise ValueError(f"Selection and source differ: {skill}")
        document = load(bank)
        errors, _ = validate_evals_json(bank, skill_name=skill)
        if document.get("suite") != FIVE_LEVEL_SUITE or errors:
            raise ValueError(f"Invalid A–E bank for {skill}: {errors}")
        items = sorted(document["evals"], key=lambda item: item["difficulty"])
        if [item["id"] for item in items] != group["keep_ids"]:
            raise ValueError(f"IDs differ from selected bank: {skill}")
        decisions = {decision["id"]: decision for decision in group["decisions"]}
        if len(decisions) != len(group["decisions"]) or set(decisions) != set(group["keep_ids"]):
            raise ValueError(f"Selection decisions differ from active cases: {skill}")
        for item in items:
            decision = decisions[item["id"]]
            if decision.get("difficulty") != item["difficulty"]:
                raise ValueError(f"Difficulty differs from selected bank: {skill}/{item['id']}")
            tasks[case_key(skill, item["id"])] = (skill, item, decision)
    if len(tasks) != selection["selected_count"]:
        raise ValueError("Selected count differs from the active bank")
    return tasks, {skill: registry[skill] for skill in groups}


def select_cases(tasks, *, portfolio="pilot", skills=(), levels=(), case_keys=()):
    if case_keys:
        if skills or levels:
            raise ValueError("Select exact case keys or use the skill and difficulty filters")
        unknown = set(case_keys) - tasks.keys()
        if unknown:
            raise ValueError(f"Unknown case keys: {sorted(unknown)}")
        return {key: tasks[key] for key in dict.fromkeys(case_keys)}
    unknown = set(skills) - {skill for skill, _, _ in tasks.values()}
    if unknown:
        raise ValueError(f"Unknown skills: {sorted(unknown)}")
    if portfolio == "pilot" and not skills and not levels:
        levels = ("A",)
    chosen = {key: task for key, task in tasks.items()
              if (not skills or task[0] in skills) and (not levels or task[1]["difficulty"] in levels)}
    if not chosen:
        raise ValueError("No active cases match the requested skill and difficulty")
    return chosen


def freeze_case(run, skill, item, decision):
    ident = item["id"]
    key = case_key(skill, ident)
    dest = run / "bank" / key
    raw_dir = dest / "input"
    raw_dir.mkdir(parents=True, exist_ok=True)
    spec = module(skill, ident).adapter(skill, ident, item)
    if not spec.get("contract") or not spec.get("core_rubric") or not all(isinstance(v, str) and v.strip() for v in spec["core_rubric"]):
        raise ValueError(f"Incomplete execution contract: {key}")
    if set(spec) - {"contract", "core_rubric", "extra_files", "images", "actions"}:
        raise ValueError(f"Unknown adapter fields: {key} {set(spec)}")
    inputs = {}
    for name in item.get("files", []):
        src = SKILLS / skill / relative(name)
        copy_frozen(src, raw_dir / name)
        inputs[src.resolve()] = name
    for name, value in spec.get("extra_files", {}).items():
        write_frozen(value.encode("utf-8"), raw_dir / relative(name))
    images = []
    for entry in spec.get("images", ()):
        path = Path(entry).resolve()
        name = inputs.get(path, f"attachments/{path.name}")
        copy_frozen(path, raw_dir / relative(name))
        images.append(name)
    images += [n for n in item.get("files", []) if n.lower().endswith((".png", ".jpg", ".jpeg")) and n not in images]
    files = file_map(raw_dir)
    declared = {relative(n) for n in [*item.get("files", []), *spec.get("extra_files", {}), *images]}
    if set(files) != declared:
        raise ValueError(f"Unlisted material in frozen input: {key}")
    discovery = item.get("input_discovery")
    material_order = list(dict.fromkeys([*item.get("files", []), *spec.get("extra_files", {}), *images]))
    entry = ([relative(discovery["root"] + "/" + p) for p in discovery["entrypoints"]] if discovery else material_order)
    if not set(entry) <= set(files):
        raise ValueError(f"Discovery entrypoints are unavailable: {key}")
    frozen = {"skill": skill, "id": ident, "difficulty": item.get("difficulty"),
              "topic": decision["topic"], "previous_readiness": decision["readiness"],
              "prompt": item["prompt"], "preconditions": item.get("preconditions", []), "contract": spec["contract"],
              "assessment": freeze_card(spec["core_rubric"], item.get("quality_criteria", {})),
              "images": images, "files": files, "material_order": material_order, "discovery": discovery,
              "initial_paths": entry, "actions": spec.get("actions", {}), "references": item.get("reference_files", [])}
    ensure_same(dest / "case.json", frozen)
    return digest(frozen)


def select_directory(items, *, ids=(), levels=()):
    if set(ids) - {item["id"] for item in items}:
        raise ValueError("Unknown --case ID in the Skill directory")
    chosen = [item for item in items if (not ids or item["id"] in ids)
              and (not levels or item.get("difficulty") in levels)]
    if not chosen:
        raise ValueError("No cases match the directory selection")
    return chosen


def directory_cases(skill_root, *, ids=(), levels=()):
    items, manifest, bank_hash = directory_bank.catalog(skill_root)
    cases = {}
    for item in select_directory(items, ids=ids, levels=levels):
        key = case_key(skill_root.name, item["id"])
        preconditions = item.get("preconditions", [])
        if not isinstance(preconditions, list) or not all(isinstance(rule, str) and rule.strip() for rule in preconditions):
            raise ValueError(f"preconditions must be a list of nonempty strings: {key}")
        if "requires_tools" in item and type(item["requires_tools"]) is not bool:
            raise ValueError(f"requires_tools must be boolean: {key}")
        paths, images, refs, discovery = directory_bank.input_paths(skill_root, item, manifest)
        private = {"skill.md", "evals/evals.json", "evals/trigger.json", *(name.casefold() for name in refs)}
        exposed = [name for name in paths if name.casefold() in private]
        if exposed:
            raise ValueError(f"Shared inputs expose Skill or grading material in {key}: {exposed}")
        raw_quality = item.get("quality_criteria", {})
        if not isinstance(raw_quality, dict) or any(not isinstance(rules, list) or any(
            not isinstance(rule, str) or not rule.strip() for rule in rules
        ) for rules in raw_quality.values()):
            raise ValueError(f"Invalid optional quality criteria: {key}")
        cases[key] = {"origin": "directory", "skill": skill_root.name, "id": item["id"], "difficulty": item.get("difficulty"),
                      "topic": item.get("name") or item["prompt"].splitlines()[0], "previous_readiness": "directory",
                      "prompt": item["prompt"], "preconditions": preconditions, "contract": directory_bank.CONTRACT,
                      "expected_output": item["expected_output"],
                      "assessment": freeze_card(item.get("expectations") or [item["expected_output"]], raw_quality),
                      "images": images, "files": paths, "material_order": list(paths), "discovery": discovery,
                      "initial_paths": [discovery["root"] + "/" + p for p in discovery["entrypoints"]] if discovery else list(paths),
                      "actions": {}, "references": refs}
    return cases, manifest, bank_hash, len(items)


def retest_baseline(previous, run, identity, cases):
    from bank_run import actor_setup

    previous = previous.resolve()
    if (previous == run or previous.is_relative_to(run) or run.is_relative_to(previous)
            or not previous.is_relative_to(HERE.parent.resolve())):
        raise ValueError("Choose separate baseline and retest runs under skill/evaluations")
    plan = qualified_plan(previous, for_retest=True)
    qualified = load(previous / "qualified.json")["cases"]
    for field in ("version", "execution", "input_page_chars", *DEFAULT_ASSESSMENT):
        if plan[field] != identity[field]:
            raise ValueError(f"Retest settings differ from the baseline: {field}")
    for key, case in cases.items():
        if digest(case) != plan["registered"].get(key):
            raise ValueError(f"Retest case, materials or assessment differ from the baseline: {key}")
        if identity["output_limits"][key] != plan["output_limits"][key]:
            raise ValueError(f"Retest output allowance differs from the baseline: {key}")
        for arm in arms(plan):
            _, tools, messages = actor_setup(previous, case, arm, previous / "bank" / key / "input",
                                             input_page_chars=plan["input_page_chars"])
            model, effort, _ = plan["execution"][arm]
            if digest([model, effort, tools, messages]) != qualified[key]["arm_inputs"][arm]:
                raise ValueError(f"Cannot reproduce the original actor inputs: {key}/{arm}")
    skill, = identity["skill_digests"]
    evidence = {"relative_plan": Path(os.path.relpath(previous / "matrix-plan.json", run)).as_posix(),
                "plan_sha256": file_hash(previous / "matrix-plan.json"), "skill_digest": plan["skill_digests"][skill]}
    return evidence, {key: plan["labels"][key] for key in cases}


def prepare_directory(run, skill_root, cap, *, ids=(), levels=(), models=("luna",), assessment=None, baseline=None,
                      output_limit=ACTOR_OUTPUT_LIMIT, input_page_chars=INPUT_PAGE_CHARS):
    if not run.is_relative_to(HERE.parent.resolve()) or run == HERE.parent.resolve():
        raise ValueError("Directory evaluations must be stored under this repository's skill/evaluations")
    resolved_skill = skill_root.resolve()
    if resolved_skill.is_relative_to(run) or run.is_relative_to(resolved_skill):
        raise ValueError("Skill source and evaluation directory must be separate")
    cases, manifest, bank_hash, catalog_count = directory_cases(skill_root, ids=ids, levels=levels)
    skill = skill_root.name
    options = assessment_options({"judge": [*DEFAULT_ASSESSMENT["judge"][:2], "standard"], **(assessment or {})})
    identity = {"version": directory_bank.VERSION, "portfolio": "directory", "catalog_count": catalog_count,
                "selected": list(cases), "skill_digests": {skill: manifest["digest"]}, "cap_nusd": cap,
                "execution": execution_for(models), "directory_source": {"path": str(resolved_skill),
                    "bank_sha256": bank_hash, "inputs": {key: case["files"] for key, case in cases.items()}}, **options}
    identity.update(actor_budget(cases, output_limit, input_page_chars))
    labels = None
    if baseline is not None:
        identity["baseline"], labels = retest_baseline(baseline, run, identity, cases)
    plan_path = run / "matrix-plan.json"
    if plan_path.is_file():
        plan = load(plan_path)
        if plan.get("baseline") != identity.get("baseline") or any(plan.get(key) != value for key, value in identity.items()):
            raise ValueError("Skill, cases or configuration differ from the frozen run. Choose a new --run directory to retest.")
        verify(run, plan)
        return plan

    for name in manifest["files"]:
        copy_frozen(directory_bank.local_path(skill_root, name), directory_bank.local_path(run / "skills" / skill, name))
    if content_manifest(run / "skills" / skill, "runtime")["files"] != manifest["files"]:
        raise ValueError("Skill source changed during freeze")
    ensure_same(run / "manifests" / (skill + ".json"), manifest)
    fixed_cases = {}
    for key, case in cases.items():
        paths = case["files"]
        base = run / "bank" / key
        for name in paths:
            copy_frozen(directory_bank.local_path(skill_root, name), directory_bank.local_path(base / "input", name))
        (base / "input").mkdir(parents=True, exist_ok=True)
        if file_map(base / "input") != paths:
            raise ValueError(f"Inputs changed during freeze: {key}")
        ensure_same(base / "case.json", case)
        fixed_cases[key] = digest(case)

    fixed_code = protocol(directory_bank.VERSION)
    for name in fixed_code:
        copy_frozen(SKILLS / name, run / "protocol-source" / name)
    ensure_same(run / "protocol.json", fixed_code)
    if labels is None:
        rng = random.SystemRandom()
        labels = {key: rng.sample(arms(identity), len(arms(identity))) for key in cases}
    plan = {**identity, "registered": fixed_cases, "labels": labels,
            "protocol": file_hash(run / "protocol.json"),
            "judge_reserve_nusd": dict.fromkeys(cases, 21_000_000),
            "judge_reserve_basis": "planning floor; actual tokens and maximum output are reserved again before each API call",
            "unit": "nano-USD"}
    ensure_same(plan_path, plan)
    verify(run, plan)
    return plan


def prepare(run, runtime, portfolio="pilot", cap=CAP, *, skills=(), levels=(), case_keys=(), assessment=None,
            output_limit=ACTOR_OUTPUT_LIMIT, input_page_chars=INPUT_PAGE_CHARS):
    if cap <= 0 or (portfolio == "pilot" and cap > CAP):
        raise ValueError("A pilot must have a positive cap at or below $0.70")
    assessment = assessment_options(assessment)
    tasks, registry = catalog()
    chosen = select_cases(tasks, portfolio=portfolio, skills=skills, levels=levels, case_keys=case_keys)
    selected = list(chosen)
    budget = actor_budget(selected, output_limit, input_page_chars)
    if (run / "matrix-plan.json").is_file():
        plan = load(run / "matrix-plan.json")
        if (plan["version"] != VERSION or plan["portfolio"] != portfolio or plan["selected"] != selected
                or plan["cap_nusd"] != cap or any(plan.get(k) != v for k, v in (assessment | budget).items())):
            raise ValueError("Requested selection or budget differs from the frozen run")
        verify(run, plan)
        return plan
    digests = {}
    for skill in dict.fromkeys(task[0] for task in chosen.values()):
        manifest = content_manifest(runtime / skill, "runtime")
        if manifest["digest"] != registry[skill]["runtime_digest"]:
            raise ValueError(f"Installed skill differs from registered release: {skill}")
        digests[skill] = manifest["digest"]
        for name in manifest["files"]:
            copy_frozen(runtime / skill / name, run / "skills" / skill / name)
        ensure_same(run / "manifests" / (skill + ".json"), manifest)
    case_hashes = {key: freeze_case(run, skill, item, decision) for key, (skill, item, decision) in chosen.items()}
    rng = random.Random(20261118)
    roster = selected.copy()
    rng.shuffle(roster)
    labels = {}
    for offset in range(0, len(roster), 4):
        order, shifts = list(ARMS), list(range(4))
        rng.shuffle(order)
        rng.shuffle(shifts)
        for key, shift in zip(roster[offset:offset+4], shifts):
            labels[key] = order[shift:] + order[:shift]
    fixed = protocol()
    for name in fixed:
        copy_frozen(SKILLS / name, run / "protocol-source" / name)
    ensure_same(run / "protocol.json", fixed)
    plan = {"version": VERSION, "portfolio": portfolio, "catalog_count": len(tasks),
            "registered": case_hashes, "selected": selected,
            "labels": labels, "skill_digests": digests, "protocol": file_hash(run / "protocol.json"),
            "cap_nusd": cap, "execution": EXECUTION, **assessment, **budget,
            "judge_reserve_nusd": {key: (28_000_000 if key.startswith("blender-image") else 21_000_000) for key in selected},
            "judge_reserve_basis": "planning floor; actual tokens and maximum output are reserved again before each API call",
            "unit": "nano-USD"}
    ensure_same(run / "matrix-plan.json", plan)
    return plan


def verify(run, plan, *, for_retest=False):
    version = plan["version"]
    if version not in (VERSION, directory_bank.VERSION):
        raise ValueError("Use report --audit-only for an archived bank; prepare a new run to execute")
    directory = version == directory_bank.VERSION
    valid_execution = (execution_for(("luna",)), execution_for(("sol",)), EXECUTION) if directory else (EXECUTION,)
    valid_portfolios = {"directory"} if directory else {"pilot", "full"}
    assessment_options({key: plan[key] for key in DEFAULT_ASSESSMENT})
    keys = set(plan["selected"])
    if (not keys or len(keys) != len(plan["selected"]) or plan["execution"] not in valid_execution
            or plan["portfolio"] not in valid_portfolios or type(plan["cap_nusd"]) is not int or plan["cap_nusd"] <= 0
            or type(plan.get("input_page_chars")) is not int or plan["input_page_chars"] < 1
            or (plan["portfolio"] == "pilot" and plan["cap_nusd"] > CAP)
            or any(keys != set(plan[name]) for name in ("registered", "labels", "output_limits", "judge_reserve_nusd"))
            or any(len(labels) != len(arms(plan)) or set(labels) != set(arms(plan)) for labels in plan["labels"].values())
            or any(type(limit) is not int or not 32 <= limit <= 128_000 for limit in plan["output_limits"].values())
            or any(type(reserve) is not int or reserve < 0 for reserve in plan["judge_reserve_nusd"].values())):
        raise ValueError("Invalid bank roster, labels or execution limits")
    fixed = load(run / "protocol.json")
    expected_code = protocol(version)
    changed = {name for name in fixed.keys() | expected_code.keys() if fixed.get(name) != expected_code.get(name)}
    # A retest reads frozen cases and limits. A change to intake alone can
    # preserve those values; the actor and grader code must still match.
    if for_retest and directory and fixed.keys() == expected_code.keys():
        changed.discard("evaluations/harness/bank_registry.py")
    if file_hash(run / "protocol.json") != plan["protocol"] or changed:
        raise ValueError("Grader, fixture or execution protocol changed since freeze")
    if any(file_hash(run / "protocol-source" / name) != expected for name, expected in fixed.items()):
        raise ValueError("Frozen copy of the execution protocol changed")
    for skill, expected in plan["skill_digests"].items():
        actual = content_manifest(run / "skills" / skill, "runtime")
        recorded = load(run / "manifests" / (skill + ".json"))
        if actual["digest"] != expected or recorded["digest"] != expected or actual["files"] != recorded["files"]:
            raise ValueError(f"Frozen skill changed: {skill}")
    skills = set()
    for key, expected in plan["registered"].items():
        base = run / "bank" / key
        case = load(base / "case.json")
        if (digest(case) != expected or file_map(base / "input") != case["files"]
                or directory != (case.get("origin") == "directory")):
            raise ValueError(f"Frozen inputs changed: {key}")
        skills.add(case["skill"])
    if skills != set(plan["skill_digests"]):
        raise ValueError("Frozen skill roster does not cover the selected cases")


def qualify_case(run, plan, key, case):
    from bank_run import actor_setup
    base = run / "qualification" / key
    budget = {"input_page_chars": plan["input_page_chars"], "output_limit": plan["output_limits"][key]}
    marker = base / "passed.json"
    if marker.is_file():
        prior = load(marker)
        if (prior["case"] != plan["registered"][key] or prior["protocol"] != plan["protocol"]
                or prior.get("actor_budget") != budget):
            raise ValueError(f"Prior calibration differs: {key}")
        return prior
    out = base if not base.exists() else base / ("retry-" + uuid4().hex[:8])
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(run / "bank" / key / "input", out / "input")
    if case.get("origin") == "directory":
        evidence = {"declared_inputs_match_snapshot": file_map(out / "input") == case["files"],
                    "private_completion_conditions_exist": bool(case["assessment"]["core"])}
    else:
        evidence = module(case["skill"], case["id"]).calibrate(case["skill"], case["id"], out)
    if not evidence or not all(type(v) is bool and v for v in evidence.values()):
        raise ValueError(f"Calibration failed: {key} {evidence}")
    arm_inputs, common = {}, set()
    for arm in arms(plan):
        _, tools, messages = actor_setup(run, case, arm, out / "input", input_page_chars=plan["input_page_chars"])
        model, effort, _ = plan["execution"][arm]
        common.add(digest([tools, messages[1]]))
        arm_inputs[arm] = digest([model, effort, tools, messages])
    if len(common) != 1 or len(set(arm_inputs.values())) != len(plan["execution"]):
        raise ValueError(f"Actor delivery differs beyond treatment: {key}")
    result = {"passed": evidence, "previous": case["previous_readiness"], "case": plan["registered"][key],
              "common_task_and_tools": common.pop(), "arm_inputs": arm_inputs, "protocol": plan["protocol"], "actor_budget": budget,
              "evidence_dir": out.relative_to(run).as_posix()}
    save(marker, result)
    return result


def calibrate(run, plan):
    verify(run, plan)
    results = {}
    note = ("目录对照的离线检查确认材料与共同执行条件。交付是否满足业务要求由盲评判断。"
            if plan["version"] == directory_bank.VERSION else
            "本轮冻结的原题 ID、共同执行条件、核心语义判据和本地校准。每题的机器检查及证据位于对应 qualification 目录。")
    lines = ["# 评测执行与离线验收", "", note, ""]
    for key in plan["registered"]:
        case = load(run / "bank" / key / "case.json")
        results[key] = qualify_case(run, plan, key, case)
        evidence = results[key]["passed"]
        lines += [f"## {case['difficulty'] or '—'} · {case['skill']} #{case['id']} · {case['topic']}", "",
                  "原状态 " + case["previous_readiness"] + "。 " + case["contract"],
                  "", *("- " + rule for rule in case["assessment"]["core"].values()), "",
                  "本地校准 " + "，".join(evidence) + "。", ""]
        print(f"QUALIFIED {key} {len(evidence)}", flush=True)
    save(run / "qualified.json", {"plan": file_hash(run / "matrix-plan.json"), "cases": results})
    (run / "qualification.md").write_text("\n".join(lines), encoding="utf-8")


def qualified_plan(run, *, for_retest=False):
    plan = load(run / "matrix-plan.json")
    verify(run, plan, for_retest=for_retest)
    qualified = load(run / "qualified.json")
    if (qualified["plan"] != file_hash(run / "matrix-plan.json") or qualified["cases"].keys() != plan["registered"].keys()
            or any(r["case"] != plan["registered"][k] or not r["passed"] or not all(r["passed"].values())
                   for k, r in qualified["cases"].items())):
        raise ValueError("Missing or stale bank-wide qualification")
    return plan
