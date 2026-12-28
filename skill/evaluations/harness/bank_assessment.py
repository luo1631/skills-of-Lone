"""Freeze one bank assessment contract and use it in execution and audit."""
from __future__ import annotations

import math

from api_budget import LUNA, SOL
from paired import object_schema


VERSION = "curated-four-blind-v3"
JUDGE_VERSION = "four-blind-bank-v3"
_COMMON_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
_JUDGE_EFFORTS = {LUNA: _COMMON_EFFORTS | {"none"}, SOL: _COMMON_EFFORTS}
DEFAULT_ASSESSMENT = {
    "judge": [SOL, "xhigh", "batch"],
    "judge_output_limits": [6000, 10000, 20000],
    "score_weights": {"program": .30, "ai": .70},
    "human_weights": {"program": .12, "ai": .28, "human": .60},
}

# These are the old migration template, not criteria for a particular task.
_TEMPLATE_ITEMS = {
    "按 expected_output 核对完整交付。", "逐条核对 expectations。", "逐条核对 expectations 的结果与证据。",
    "交接保留原任务、依赖和验证入口。", "以原文、实际状态和工具轨迹取证；未执行明确标注。",
    "回答给定问题。", "范围、身份和未知不失真。", "能继续任务。", "来源与限制可核。",
}


def assessment_options(overrides=None):
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or not overrides.keys() <= DEFAULT_ASSESSMENT.keys():
        raise ValueError("Unknown bank assessment settings")
    options = DEFAULT_ASSESSMENT | overrides
    judge = options["judge"]
    if (not isinstance(judge, list) or len(judge) != 3 or not all(isinstance(x, str) for x in judge)
            or judge[1] not in _JUDGE_EFFORTS.get(judge[0], ()) or judge[2] not in {"standard", "batch"}):
        raise ValueError("Judge requires a metered model, supported effort and standard or batch route")
    limits = options["judge_output_limits"]
    if (not isinstance(limits, list) or not limits or any(type(x) is not int or not 32 <= x <= 128_000 for x in limits)
            or limits != sorted(set(limits))):
        raise ValueError("Judge output limits must be a strictly increasing list of 32 to 128000 tokens per attempt")
    for key in ("score_weights", "human_weights"):
        weights = options[key]
        if (not isinstance(weights, dict) or weights.keys() != DEFAULT_ASSESSMENT[key].keys()
                or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in weights.values())
                or not math.isclose(sum(weights.values()), 1, rel_tol=0, abs_tol=1e-9)):
            raise ValueError(f"{key} must contain nonnegative channel weights summing to one")
    return {"judge": list(judge), "judge_output_limits": list(limits),
            **{key: dict(options[key]) for key in ("score_weights", "human_weights")}}


def freeze_card(core_rubric, quality_criteria):
    """Keep the applicable core obligations and one copy of each other criterion."""
    core = list(dict.fromkeys(rule.strip() for rule in core_rubric))
    seen = set(core) | _TEMPLATE_ITEMS
    quality = {}
    for dimension, rules in quality_criteria.items():
        for rule in rules:
            rule = rule.strip()
            if rule not in seen:
                quality[f"q{len(quality) + 1}"] = {"dimension": dimension, "requirement": rule}
                seen.add(rule)
    return {"core": {f"g{i}": rule for i, rule in enumerate(core, 1)}, "quality": quality}


def grade_schema(card, labels, *, allow_review=False):
    core = object_schema({"met": {"type": ["boolean", "null"] if allow_review else "boolean"},
                          "evidence": {"type": "string"}})
    quality = object_schema({"level": {"type": ["integer", "null"] if allow_review else "integer", "minimum": 0, "maximum": 2},
                             "evidence": {"type": "string"}})
    side = object_schema({name: object_schema(dict.fromkeys(card[name], schema))
                          for name, schema in (("core", core), ("quality", quality))})
    return object_schema(dict.fromkeys(labels, side))


def validate_grade(card, grade, *, allow_review=False):
    if not isinstance(grade, dict) or grade.keys() != card.keys():
        raise ValueError("Grade must address the frozen core and quality items")
    for section, field in (("core", "met"), ("quality", "level")):
        observations = grade[section]
        if not isinstance(observations, dict) or observations.keys() != card[section].keys():
            raise ValueError(f"Missing or unknown {section} item")
        for observation in observations.values():
            if (not isinstance(observation, dict) or observation.keys() != {field, "evidence"}
                    or not isinstance(observation["evidence"], str) or not observation["evidence"].strip()):
                raise ValueError(f"Missing {section} evidence")
            value = observation[field]
            if allow_review and value is None:
                continue
            if section == "core" and type(value) is not bool:
                raise ValueError("Core verdict must be boolean")
            if section == "quality" and (type(value) is not int or not 0 <= value <= 2):
                raise ValueError("Quality level must be 0, 1 or 2")


def blend(scores, weights):
    available = {name: score for name, score in scores.items() if score is not None}
    total = sum(weights[name] for name in available)
    if total == 0:
        return available.get("program")
    return sum(weights[name] * score for name, score in available.items()) / total


def quality_score(grade, delivered):
    items = grade["quality"]
    if not items:
        return None
    if not delivered:
        return 0.0
    levels = [item["level"] for item in items.values()]
    return None if None in levels else 50 * sum(levels) / len(levels)


def score_submission(card, verification, grade, weights, *, delivered, allow_review=False):
    validate_grade(card, grade, allow_review=allow_review)
    checks = verification["checks"]
    program = 100 * sum(checks.values()) / len(checks) if checks else None
    ai = quality_score(grade, delivered)
    critical = list(verification["critical"])
    if delivered:
        critical.extend(name for name, item in grade["core"].items() if item["met"] is False)
    passed = delivered and not critical
    if passed and any(item["met"] is None for item in grade["core"].values()):
        passed = None
    return {"program": program, "ai": ai, "auto": blend({"program": program, "ai": ai}, weights),
            "pass": passed, "critical": critical, "grade": grade}
