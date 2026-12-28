"""Reconcile bank requests, deliveries and evidence before calculating paired outcomes."""
from __future__ import annotations

import csv
import sqlite3
import statistics as st
from collections import Counter, defaultdict
from contextlib import closing
from urllib.parse import quote

from api_budget import CAP, charge, digest, load, save
from bank_assessment import JUDGE_VERSION, blend, quality_score, score_submission, validate_grade
from bank_registry import MODEL_ARMS, arms
import directory_bank
from matrix_grade import LABELS, _materials
from response_protocol import answer_from


GROUPS = MODEL_ARMS
TRUNCATION_STATES = {"provider_output_truncated", "cumulative_output_allowance_exhausted"}


def groups(plan):
    return {model: pair for model, pair in GROUPS.items() if all(arm in plan["execution"] for arm in pair)}


def delta(before, after):
    return after - before if before is not None and after is not None else None


def mean(values):
    available = [value for value in values if value is not None]
    return st.mean(available) if available else None


def ledger(run, plan):
    from bank_run import audit_arm, judge_payload

    amounts, receipts = defaultdict(Counter), {}
    tokens = defaultdict(lambda: defaultdict(Counter))
    qualified = load(run / "qualified.json")["cases"]
    judge_inputs = {}
    judge_limits = plan["judge_output_limits"]
    paid = held = 0
    db_path = run / "costs.sqlite"
    calls = []
    if db_path.is_file():
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            columns = {entry["name"] for entry in db.execute("PRAGMA table_info(calls)")}
            # Early Standard-only ledgers predate the optional Batch columns.
            fields = "*"
            if "billing_route" not in columns:
                fields += ", 'standard' AS billing_route"
            if "batch_id" not in columns:
                fields += ", NULL AS batch_id"
            calls = db.execute(f"SELECT {fields} FROM calls ORDER BY id").fetchall()
    active = set()
    for row in calls:
        slot = row["slot"]
        key, role, *tail = slot.split("/")
        if key != row["skill"] or key not in plan["selected"] or role not in (*arms(plan), "judge"):
            raise ValueError("Billed slot outside the frozen bank: " + slot)
        if row["state"] not in {"pending", "settled", "rejected"}:
            raise ValueError("Unknown ledger state: " + slot)
        if row["state"] != "rejected":
            if slot in active:
                raise ValueError("Duplicate active paid slot: " + slot)
            active.add(slot)
        expected_route = plan["judge"] if role == "judge" else plan["execution"][role]
        model, effort, route = expected_route
        payload = load(run / "requests" / (row["identity"] + ".json"))
        if (digest(payload) != row["identity"] or payload["model"] != model or payload["reasoning"]["effort"] != effort
                or row["billing_route"] != route or row["model"] != model
                or row["max_output"] != payload["max_output_tokens"]):
            raise ValueError("Request identity or configuration differs: " + slot)
        if role == "judge":
            if len(tail) != 2 or tail[0] != JUDGE_VERSION or tail[1] not in {str(i) for i in range(len(judge_limits))}:
                raise ValueError("Unexpected judge slot: " + slot)
            attempt = int(tail[1])
            if key not in judge_inputs:
                judge_inputs[key] = judge_payload(run, plan, key)[0]
            if payload != {**judge_inputs[key], "max_output_tokens": judge_limits[attempt]}:
                raise ValueError("Judge request differs from frozen inputs: " + slot)
            if attempt:
                prior = receipts.get(f"{key}/judge/{JUDGE_VERSION}/{attempt - 1}")
                if (prior is None or prior[1]["status"] != "incomplete"
                        or (prior[1].get("incomplete_details") or {}).get("reason") != "max_output_tokens"):
                    raise ValueError("Judge retry without a truncated previous receipt: " + slot)
        elif len(tail) != 1 or tail[0] not in {f"turn-{n}" for n in range(8)}:
            raise ValueError("Unexpected actor slot: " + slot)
        elif tail[0] == "turn-0":
            initial = [model, effort, payload["tools"], payload["input"]]
            if digest(initial) != qualified[key]["arm_inputs"][role] or payload["max_output_tokens"] != plan["output_limits"][key]:
                raise ValueError("Initial paid actor differs from qualification: " + slot)
        if row["state"] == "pending":
            held += row["reserve"]
            continue
        if row["state"] == "rejected":
            if row["spent"] != 0:
                raise ValueError("Rejected request has a nonzero charge: " + slot)
            continue
        if row["receipt"] != f"receipts/{row['id']:04d}.json":
            raise ValueError("Receipt path differs from its ledger entry: " + slot)
        envelope = load(run / row["receipt"])
        response = envelope["response"]
        if (not response.get("model", "").startswith(model)
                or response.get("service_tier") not in (None, "default", "standard")):
            raise ValueError("Unexpected model or service tier on receipt: " + slot)
        usage = response["usage"]
        spent = charge(model, usage)
        if route == "batch":
            spent = (spent + 1) // 2
            if not row["batch_id"] or row["batch_id"] != envelope.get("batch_id"):
                raise ValueError("Batch identity mismatch: " + slot)
        if (envelope["payload_sha256"] != row["identity"] or spent != row["spent"] or spent > row["reserve"]
                or response["id"] != row["response_id"] or usage["output_tokens"] > payload["max_output_tokens"]):
            raise ValueError("Receipt failed reconciliation: " + slot)
        paid += spent
        amounts[key][role] += spent
        receipts[slot] = (payload, response)
        tokens[key][role].update(input=usage["input_tokens"], output=usage["output_tokens"], calls=1,
                                 cached=(usage.get("input_tokens_details") or {}).get("cached_tokens", 0))
    if paid + held > plan["cap_nusd"] or (plan["portfolio"] == "pilot" and paid + held > CAP):
        raise ValueError("Round exceeded its hard cap")
    for key in plan["selected"]:
        for arm in arms(plan):
            if (run / "cases" / key / arm / "arm-manifest.json").is_file():
                prefix = f"{key}/{arm}/"
                audit_arm(run, plan, key, arm, {slot: value for slot, value in receipts.items() if slot.startswith(prefix)})
                if any(slot.startswith(prefix) and slot not in receipts for slot in active):
                    raise ValueError(f"Completed actor still has an unresolved receipt: {key}/{arm}")
    return amounts, receipts, tokens, {
        "paid_nusd": paid, "held_nusd": held, "states": dict(Counter(row["state"] for row in calls)),
        "pending_slots": [row["slot"] for row in calls if row["state"] == "pending"],
    }


def bind(run, plan, key, receipts):
    folder = run / "cases" / key
    case = load(run / "bank" / key / "case.json")
    result = load(folder / "result.json")
    card = case["assessment"]
    judge_slots = [f"{key}/judge/{JUDGE_VERSION}/{i}" for i in range(len(plan["judge_output_limits"]))]
    attempts = [receipts[slot][1] for slot in judge_slots if slot in receipts]
    if not attempts:
        raise ValueError("Score has no settled judge receipt: " + key)
    judge = attempts[-1]
    grades, status = answer_from(judge)
    labels = LABELS[:len(plan["execution"])]
    directory = case.get("origin") == "directory"
    if (status != "ok" or judge["status"] != "completed" or result["judge_response"] != judge["id"]
            or result["assessment"] != card or result["judge_version"] != JUDGE_VERSION or set(grades) != set(labels)):
        raise ValueError("Final score lacks its matching judge receipt: " + key)
    for label, arm in zip(labels, plan["labels"][key], strict=True):
        path = folder / arm
        _, _, verification, hashes = _materials(path, allow_no_checks=directory)
        trace = load(path / "execution.json")
        expected = {"label": label, **score_submission(card, verification, grades[label], plan["score_weights"],
                                                       delivered=trace["status"] == "ok", allow_review=directory)}
        if hashes != result["evidence_sha256"][arm] or expected != result["sides"][arm]:
            raise ValueError("Score or evidence differs from the recorded judgement: " + key)
        result["sides"][arm].update(execution_status=trace["status"], tool_calls=len(trace["events"]),
                                    program_checks=verification["checks"])
        if directory:
            result["sides"][arm].update(
                submission=(path / "answer.json").relative_to(run).as_posix(),
                artifacts={name: (path / "artifacts" / name).relative_to(run).as_posix()
                           for name in verification["evidence"]["artifacts"]},
                skill_digest=plan["skill_digests"][case["skill"]] if arm in {"with", "sol_with"} else None,
            )
    result.update(name=case["skill"], id=case["id"], topic=case["topic"], difficulty=case["difficulty"])
    return result


def add_human_reviews(run, plan, rows):
    path = run / "bank-human-reviews.json"
    if not path.is_file():
        return 0, {}
    reviews = load(path)
    if not isinstance(reviews, dict):
        raise ValueError("Bank human reviews must be keyed by case")
    rows_by_case = {row["skill"]: row for row in rows}
    reviewed, issues = 0, {}
    for name, review in reviews.items():
        row = rows_by_case.get(name)
        if row is None:
            issues[name] = "no_scored_case"
            continue
        if (not isinstance(review, dict) or review.get("source") != "human"
                or not isinstance(review.get("reviewer"), str) or not review["reviewer"].strip()
                or review.get("blind_before_ai") is not True):
            issues[name] = "missing_human_blind_attestation"
            continue
        try:
            scores = review.get("scores")
            if not isinstance(scores, dict) or set(scores) != set(LABELS[:len(plan["execution"])]):
                raise ValueError("Missing anonymous human grades")
            for grade in scores.values():
                validate_grade(row["assessment"], grade, allow_review=plan["version"] == directory_bank.VERSION)
        except ValueError as exc:
            issues[name] = str(exc)
            continue
        for side in row["sides"].values():
            grade = scores[side["label"]]
            human = quality_score(grade, side["execution_status"] == "ok")
            side["human"] = human
            side["reviewed"] = blend({"program": side["program"], "ai": side["ai"], "human": human}, plan["human_weights"])
        for model, (absent, present) in groups(plan).items():
            row[f"reviewed_delta_{model}"] = (None if row[f"outcome_{model}"] == "review" else
                                               delta(row["sides"][absent]["reviewed"], row["sides"][present]["reviewed"]))
        row["human_review"] = review
        reviewed += 1
    return reviewed, issues



def classify(no, yes):
    if no is None or yes is None:
        return "review"
    return {(False,True): "rescued", (True,False): "regressed", (True,True): "both_pass", (False,False): "both_fail"}[no,yes]


def summarize(rows, model):
    no, yes = GROUPS[model]
    sets = {k: [] for k in ("rescued", "regressed", "both_pass", "both_fail")}
    pending = [r["skill"] for r in rows if any(r["sides"][s]["pass"] is None for s in (no, yes))]
    n = len(rows)
    rows = [r for r in rows if all(r["sides"][s]["pass"] is not None for s in (no, yes))]
    saturation = {}
    paired_pass_deltas, all_deltas, comparable, ai_deltas = [], [], [], []
    skills = defaultdict(list)
    for r in rows:
        a, b = (r["sides"][s] for s in (no,yes))
        key = r["skill"]
        status = classify(a["pass"], b["pass"])
        difference = delta(a["auto"], b["auto"])
        sets[status].append(key)
        if difference is not None:
            all_deltas.append(difference)
            if status == "both_pass":
                paired_pass_deltas.append(difference)
        if a["ai"] is not None and b["ai"] is not None:
            ai_deltas.append(b["ai"] - a["ai"])
        if all(v["execution_status"] not in TRUNCATION_STATES for v in (a,b)):
            comparable.append((a["pass"], b["pass"]))
        skills[r["name"]].append((int(b["pass"]) - int(a["pass"]), difference))
    for score in ("program", "ai", "auto"):
        saturation[score] = {"rated_pairs": sum(all(r["sides"][s][score] is not None for s in (no,yes)) for r in rows),
                             "without_100": sum(r["sides"][no][score] == 100 for r in rows),
                             "with_100": sum(r["sides"][yes][score] == 100 for r in rows),
                             "both_100": sum(all(r["sides"][s][score] == 100 for s in (no,yes)) for r in rows),
                             "without_ge90": sum((r["sides"][no][score] or 0) >= 90 for r in rows),
                             "with_ge90": sum((r["sides"][yes][score] or 0) >= 90 for r in rows)}
    return {**sets, "n": n, "review": pending, "decided_pairs": len(rows),
            "gain_pp": 100*(len(sets["rescued"])-len(sets["regressed"]))/len(rows) if rows else None,
            "without_pass": len(sets["both_pass"])+len(sets["regressed"]),
            "with_pass": len(sets["both_pass"])+len(sets["rescued"]), "saturation": saturation,
            "mean_delta": mean(all_deltas), "median_delta": st.median(all_deltas) if all_deltas else None,
            "composite_win_tie_loss": [sum(x > 0 for x in all_deltas), sum(x == 0 for x in all_deltas), sum(x < 0 for x in all_deltas)],
            "ai_mean_delta": st.mean(ai_deltas) if ai_deltas else None,
            "both_pass_mean_delta": st.mean(paired_pass_deltas) if paired_pass_deltas else None,
            "without_truncation_n": len(comparable), "without_truncation_gain_pp":
                100*st.mean(int(b)-int(a) for a,b in comparable) if comparable else None,
            "skill_equal_gain_pp": 100*st.mean(st.mean(x for x,_ in vals) for vals in skills.values()) if skills else None,
            "skill_equal_mean_delta": mean(mean(x for _,x in vals) for vals in skills.values())}


def delivery_note(result):
    counts = result["delivery_statuses"]
    complete = counts.get("ok", 0)
    truncated = sum(counts.get(state, 0) for state in TRUNCATION_STATES)
    other = sum(counts.values()) - complete - truncated
    return f"作答完整交付 {complete} 份，输出截断 {truncated} 份，其他交付失败 {other} 份。"


def directory_readable(run, result):
    def cell(value):
        return " ".join(value.split()).replace("|", r"\|")

    cost = result["cost"]
    status = {"rescued": "救回", "regressed": "退化", "both_pass": "双过", "both_fail": "双败", "review": "待复核"}
    follow_up = {"rescued": "核对有 Skill 侧补足的要求，可保留为回归用例。",
                 "regressed": "对照退化项和冻结的 Skill 原文，定位可修改的指导，再复测本题。",
                 "both_pass": "两侧均完成核心要求，可按已有质量项比较交付。",
                 "both_fail": "核对两侧的失败证据、共同材料及执行状态，再决定修改位置。",
                 "review": "先确认待复核项指出的业务约定或缺失证据，再决定是否修改 Skill。"}
    lines = ["# Skill 有无对照", "",
             f"已评 {len(result['rows'])} 题。实付 ${cost['paid_nusd']/1e9:.9f}，待结 ${cost['held_nusd']/1e9:.9f}。", "",
             delivery_note(result), "",
             "按题目自己的完成条件盲评。下方先列产物和逐项证据，独立质量分按题目提供的判据计。", ""]
    for skill, sha in result["skill_digests"].items():
        lines.extend([f"Skill 版本 `{sha}` · [{skill} 的冻结正文](skills/{skill}/SKILL.md)", ""])
    if result.get("baseline"):
        baseline = result["baseline"]
        lines.extend([f"复测沿用[上轮冻结计划]({quote(baseline['relative_plan'])})中的同题条件。上轮 Skill 版本 `{baseline['skill_digest']}`。", ""])
    for model, summary in result["models"].items():
        lines.extend([f"{model} 可判定 {summary['decided_pairs']}/{summary['n']} 对，"
                      + "，".join(f"{status[key]} {len(summary[key])}" for key in status) + "。", ""])
    for row in result["rows"]:
        lines.extend([f"## {row['difficulty'] or '—'} · #{row['id']} · {cell(row['topic'])}", ""])
        for model, (no, yes) in GROUPS.items():
            if model not in result["models"]:
                continue
            before, after = (row["sides"][arm] for arm in (no, yes))
            outcome = row["outcome_" + model]
            truncated = any(item["execution_status"] in TRUNCATION_STATES for item in (before, after))
            next_check = "先用一致的较高作答额度重新冻结对照，核实截断对交付的影响。" if truncated else follow_up[outcome]
            lines.extend([f"### {model} · {status[outcome]}", "", next_check,
                          f"[冻结题面与验收卡](bank/{quote(row['skill'])}/case.json)", ""])
            for heading, item in (("无 Skill", before), ("有 Skill", after)):
                links = [f"[作答]({quote(item['submission'])})"]
                links.extend(f"[{cell(name)}]({quote(path)})" for name, path in item["artifacts"].items())
                lines.append(f"- {heading} · " + " · ".join(links))
                if item["execution_status"] != "ok":
                    lines.append(f"  交付状态 `{item['execution_status']}`")
            lines.extend(["", "| 核心要求 | 无 Skill | 有 Skill |", "|---|---|---|"])
            for key, rule in row["assessment"]["core"].items():
                verdicts = [item["grade"]["core"][key] for item in (before, after)]
                columns = [cell(rule)] + [{True: "通过 · ", False: "未通过 · ", None: "待复核 · "}[v["met"]]
                                          + cell(v["evidence"]) for v in verdicts]
                lines.append("| " + " | ".join(columns) + " |")
            quality = row["assessment"]["quality"]
            if quality:
                lines.extend(["", "| 独立质量要求 | 无 Skill | 有 Skill |", "|---|---|---|"])
                for key, requirement in quality.items():
                    verdicts = [item["grade"]["quality"][key] for item in (before, after)]
                    columns = [cell(requirement["requirement"])] + [
                        ("待复核" if v["level"] is None else f"{v['level']}/2") + " · " + cell(v["evidence"]) for v in verdicts]
                    lines.append("| " + " | ".join(columns) + " |")
            lines.append("")
    (run / "results.md").write_text("\n".join(lines), encoding="utf-8")


def readable(run, result):
    labels = {"rescued": "救回", "regressed": "退化", "both_pass": "双过", "both_fail": "双败"}
    rows, cost = result["rows"], result["cost"]
    luna = " ".join(result["execution"]["without"][:2])
    sol = " ".join(result["execution"]["sol_without"][:2])
    judge = " ".join(result["judge"])
    lines = ["# 正式题库试跑结果", "",
             f"共 {len(rows)} 题、{4*len(rows)} 份交付。API 用量核算 ${cost['paid_nusd']/1e9:.9f}，待结预留 ${cost['held_nusd']/1e9:.9f}。",
             "", delivery_note(result), "",
             f"盲评 {judge}。同一题内无 Skill → 有 Skill。核心救回与退化由冻结验收判定。下表是描述性综合分，程序与有具体锚点的盲评分详见 CSV。", "",
             f"| 难度 | Skill 与题号 | {luna} 综合分 | Δ | 核心 | {sol} 综合分 | Δ | 核心 | 费用 USD |",
             "|---|---|---:|---:|---|---:|---:|---|---:|"]
    for r in rows:
        s = r["sides"]
        lines.append(f"| {r.get('difficulty', '—')} | {r['name']} #{r['id']} | {s['without']['auto']:.2f} → {s['with']['auto']:.2f} | {r['delta_luna']:+.2f} | "
                     f"{labels[r['outcome_luna']]} | {s['sol_without']['auto']:.2f} → {s['sol_with']['auto']:.2f} | "
                     f"{r['delta_sol']:+.2f} | {labels[r['outcome_sol']]} | {r['total_nusd']/1e9:.9f} |")
    lines += ["", "## 满分与核心门槛", "", "| 模型 | 无 Skill 核心通过 | 有 Skill 核心通过 | 无 Skill 程序 / AI / 综合满分 | 两侧综合同满 | 双败 |",
              "|---|---:|---:|---|---:|---:|"]
    for model, info in result["models"].items():
        sat = info["saturation"]
        full = " / ".join(str(sat[field]["without_100"]) for field in ("program","ai","auto"))
        lines.append(f"| {model} | {info['without_pass']}/{info['n']} | {info['with_pass']}/{info['n']} | {full} | "
                     f"{sat['auto']['both_100']}/{info['n']} | {len(info['both_fail'])}/{info['n']} |")
    lines += ["", "## 配对变化的证据", ""]
    for r in rows:
        for m, (a,b) in GROUPS.items():
            change = r["outcome_" + m]
            if change in ("rescued", "regressed"):
                side = r["sides"][a if change == "rescued" else b]
                found = side["grade"]["core"]
                details = [found[v]["evidence"] if v in found else v for v in side["critical"]]
                lines += [f"- **{m} · {r['name']} #{r['id']} · {labels[change]}**。失败侧证据为 " + "、".join(details) + "。"]
    lines += ["", "每个执行配置每题只采样一次。逐项程序断言、盲评依据、分项分差和用量见同目录 report.json。", ""]
    (run / "results.md").write_text("\n".join(lines), encoding="utf-8")


def report(run, plan, *, write=True):
    amounts, receipts, tokens, costs = ledger(run, plan)
    directory = plan["version"] == directory_bank.VERSION
    roster, active = arms(plan), groups(plan)
    rows = []
    incomplete = {}
    for key in plan["selected"]:
        level = load(run / "bank" / key / "case.json").get("difficulty")
        pending = [s for s in costs["pending_slots"] if s.startswith(key + "/")]
        source_result = run / "cases" / key / "result.json"
        if source_result.is_file() and pending:
            raise ValueError("Scored case still has an unresolved request: " + key)
        if not source_result.is_file():
            incomplete[key] = {"difficulty": level, "pending": pending, "received_arms": [s for s in roster if (run / "cases" / key / s / "arm-manifest.json").exists()],
                               "settled_nusd": sum(amounts[key].values())}
            continue
        r = bind(run, plan, key, receipts)
        r["usd_nanos_by_role"] = dict(amounts[key])
        r["total_nusd"] = sum(amounts[key].values())
        r["usage"] = tokens[key]
        for m, (n, y) in active.items():
            before, after = r["sides"][n], r["sides"][y]
            outcome = classify(before["pass"], after["pass"])
            r["outcome_" + m] = outcome
            for prefix, channel in (("delta_", "auto"), ("program_delta_", "program"), ("ai_delta_", "ai")):
                r[prefix + m] = None if outcome == "review" else delta(before[channel], after[channel])
        r["interaction"] = delta(r.get("delta_luna"), r.get("delta_sol"))
        rows.append(r)
    human_count, human_issues = add_human_reviews(run, plan, rows)
    summary = {m: summarize(rows, m) for m in active} if rows else {}
    roles = {role: sum(t.get(role, 0) for t in amounts.values()) for role in (*roster, "judge")}
    skills = {}
    for skill in dict.fromkeys(r["name"] for r in rows):
        group = [r for r in rows if r["name"] == skill]
        skills[skill] = {"n": len(group), "total_nusd": sum(r["total_nusd"] for r in group),
                         "mean_score": {arm: mean(r["sides"][arm]["auto"] for r in group) for arm in roster},
                         "models": {m: summarize(group, m) for m in active}}
    difficulties = {}
    for level in dict.fromkeys(r["difficulty"] for r in rows):
        group = [r for r in rows if r["difficulty"] == level]
        difficulties[level or "—"] = {model: summarize(group, model) for model in active}
    result = {"version": plan["version"], "execution": plan["execution"], "judge": plan["judge"], "weights": plan["score_weights"],
              "input_page_chars": plan["input_page_chars"], "output_limits": plan["output_limits"],
              "judge_output_limits": plan["judge_output_limits"],
              "delivery_statuses": dict(Counter(side["execution_status"] for row in rows for side in row["sides"].values())),
              "complete": not incomplete, "incomplete": incomplete, "models": summary, "cost": {**costs, "by_role_nusd": roles}, "human_reviewed": human_count,
              "human_review_issues": human_issues, "skills": skills, "difficulties": difficulties, "rows": rows}
    if directory:
        result["skill_digests"] = plan["skill_digests"]
        if "baseline" in plan:
            result["baseline"] = plan["baseline"]
    if not write:
        return result
    if incomplete:
        save(run / "partial-report.json", result)
        print(f"Partial audit: {len(rows)}/{len(plan['selected'])} complete, paid ${costs['paid_nusd']/1e9:.9f}, held ${costs['held_nusd']/1e9:.9f}")
        return result
    save(run / "report.json", result)
    (directory_readable if directory else readable)(run, result)
    records = []
    for r in rows:
        record = {"skill": r["name"], "id": r["id"], "difficulty": r["difficulty"], "topic": r["topic"]}
        for arm in roster:
            record.update({arm + "_" + k: r["sides"][arm][k] for k in ("pass", "program", "ai", "auto", "execution_status")})
            record[arm + "_usd"] = f"{r['usd_nanos_by_role'][arm]/1e9:.9f}"
        for model in active:
            for metric in ("outcome", "delta", "program_delta", "ai_delta"):
                key = f"{metric}_{model}"
                record[key] = r[key]
        record["interaction"] = r["interaction"]
        record.update(judge_usd=f"{r['usd_nanos_by_role']['judge']/1e9:.9f}", total_usd=f"{r['total_nusd']/1e9:.9f}")
        records.append(record)
    with (run / "results.csv").open("w", encoding="utf-8-sig", newline="") as h:
        writer = csv.DictWriter(h, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print(f"Audited {len(rows)} cases, paid ${costs['paid_nusd']/1e9:.9f}, held ${costs['held_nusd']/1e9:.9f}")
    return result
