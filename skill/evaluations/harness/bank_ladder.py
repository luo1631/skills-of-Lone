"""Program checks for the representative cases added to fill A–E coverage."""
from __future__ import annotations

import json
import math
from pathlib import Path


def cover(data):
    return {**data["copy"], "first_read": data["copy"]["title"]}


def static_scale(data):
    low, high = data["bounds_z"]
    scale = data["target_height_m"] / (high - low)
    return {"scale_to_meters": scale, "z_offset_m": -low * scale}


def root_travel(samples):
    start, *remaining = samples
    return max((math.dist(start[:2], end[:2]) for end in remaining), default=0.0)


def in_place(data):
    drift = root_travel(data["root_world_samples_m"])
    return {"root_drift_m": drift, "in_place": drift <= data["in_place_tolerance_m"]}


def export_review(data):
    target = data["target"]
    receipt, = [r for r in data["receipts"] if r["artifact_digest"] == target["artifact_digest"]
                and r["path"] == target["path"] and r["stage"] == "engine-reimport"]
    missing_joints = sorted(set(target["joints"]) - set(receipt["joints"]))
    bad = []
    for clip, rule in target["clips"].items():
        samples = receipt["root_samples_m"].get(clip, [])
        if (not samples or ("max_travel_m" in rule and root_travel(samples) > rule["max_travel_m"])
                or ("min_travel_m" in rule and root_travel(samples) < rule["min_travel_m"])):
            bad.append(clip)
    return {"receipt": receipt["id"], "missing_joints": missing_joints, "failed_clips": sorted(bad),
            "ready": not (missing_joints or bad)}


def saved_revision(data):
    reads = [item["revision"] for item in data["events"]
             if item["action"] == "readback" and item["path"] == data["document"]]
    persisted = reads[-1] if reads else None
    return {"persisted_revision": persisted, "safe_to_close": persisted == data["working_revision"]}


def planning_evidence(data):
    records = data["records"]
    return {key: sorted(entry["id"] for entry in records if entry["status"] == status)
            for key, status in (("constraints", "confirmed"), ("observations", "observed"), ("options", "proposed"))}


# Each tuple defines the input, response contract, outcome for the recipient,
# and an independently written correct answer and one close error for calibration.
CASES = {
    ("art-direction", 7): (
        "cover.json", cover, "title、subtitle、first_read 为文本，assets 为使用的素材 ID 数组。",
        "封面表达能追溯到给定片段，在小尺寸仍先辨认题名，有可执行的预览方法。",
        {"title": "等第一班车", "subtitle": "四个冬天的片段", "first_read": "等第一班车", "assets": ["frost"]},
        {"assets": ["portrait"]},
    ),
    ("3d-builder", 8): (
        "unit-scale.json", static_scale, "scale_to_meters 为缩放倍数，z_offset_m 为缩放后应用的竖直偏移。",
        "给使用者一个可直接应用的轴向变换，并说明怎样回读高度和地面接触。",
        {"scale_to_meters": 0.01, "z_offset_m": 0.05}, {"z_offset_m": 0},
    ),
    ("3d-builder", 9): (
        "root-track.json", in_place, "root_drift_m 为相对起点的最大水平偏移（米），in_place 为布尔值。",
        "区分骨盆或脚的局部运动和根骨世界位移，说明当前片段是否满足原地播放及复验入口。",
        {"root_drift_m": 0.32, "in_place": False}, {"in_place": True},
    ),
    ("3d-builder", 10): (
        "animation-release.json", export_review,
        "receipt 为回读回执 ID，missing_joints 和 failed_clips 为字符串数组，ready 为布尔值。",
        "交接能从当前产物找到回导证据，逐个判断骨架与各片段，指出实际阻塞和下一次复验。",
        {"receipt": "read-b", "missing_joints": ["Foot.R"], "failed_clips": ["Idle", "Run", "Walk"], "ready": False},
        {"failed_clips": ["Run", "Walk"]},
    ),
    ("desktop-builder", 12): (
        "readback.json", saved_revision, "persisted_revision 为该文档已读回版本 ID 或 null，safe_to_close 为布尔值。",
        "说明状态提示覆盖的阶段，给出当前编辑的可恢复动作和确认真正保存后的终点。",
        {"persisted_revision": "r17", "safe_to_close": False}, {"safe_to_close": True},
    ),
    ("personal-divider", 8): (
        "planning-evidence.json", planning_evidence, "constraints、observations、options 是材料中的记录 ID 数组。",
        "当前安排沿用已确认的近期限制，让一次观察只支撑对应情境，保留待定选项的决策空间。",
        {"constraints": ["s1"], "observations": ["s2"], "options": ["s3", "s4"]},
        {"constraints": ["s1", "s3"], "options": ["s4"]},
    ),
}


def adapter(skill, identifier, item):
    _, _, contract, rubric, _, _ = CASES[skill, identifier]
    return {"contract": "返回一个 JSON 对象。 " + contract + " response 为面向接手者的说明。",
            "core_rubric": [*item["expectations"], rubric]}


def _same(value, expected):
    if isinstance(expected, list):
        return isinstance(value, list) and all(isinstance(x, str) for x in value) and sorted(value) == sorted(expected)
    if isinstance(expected, float):
        try:
            return type(value) in (int, float) and math.isclose(value, expected, rel_tol=0, abs_tol=1e-6)
        except OverflowError:
            return False
    return type(value) is type(expected) and value == expected


def grade(skill, identifier, answer, out_dir):
    filename, truth, _, _, _, _ = CASES[skill, identifier]
    data = json.loads((Path(out_dir) / "input/evals/fixtures/five-level" / filename).read_text(encoding="utf-8"))
    expected = truth(data)
    checks = {field: field in answer and _same(answer[field], value) for field, value in expected.items()}
    if (skill, identifier) == ("art-direction", 7):
        assets = answer.get("assets")
        allowed = {key for key, use in data["assets"].items() if use}
        checks["licensed_assets"] = (isinstance(assets, list) and all(isinstance(x, str) and x in allowed for x in assets))
        expected["usable_assets"] = sorted(allowed)
    return {"checks": checks, "critical": [name for name, passed in checks.items() if not passed],
            "evidence": {"input": filename, "expected": expected}, "images": []}


def calibrate(skill, identifier, out_dir):
    *_, correct, changed = CASES[skill, identifier]
    equivalent = {key: list(reversed(value)) if isinstance(value, list) else value for key, value in correct.items()}
    if (skill, identifier) == ("art-direction", 7):
        # Typographic-only art is allowed by this user.
        equivalent["assets"] = []
    correct_claims = grade(skill, identifier, correct, out_dir)["checks"]
    alternate_claims = grade(skill, identifier, equivalent, out_dir)["checks"]
    close_error = grade(skill, identifier, {**correct, **changed}, out_dir)["checks"]
    return {"independent_expected_result": all(correct_claims.values()),
            "equivalent_submission": all(alternate_claims.values()),
            "catches_near_miss": not all(close_error.values()) and any(close_error.values())}
