"""Compare the change from adding a skill under two execution configurations."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import random
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

from api_budget import CAP, LUNA, SOL, Meter, digest, load, save
from batch_meter import BatchMeter
from paired import (HERE, JUDGE_VERSION as PAIR_VERSION, NAMES, OUTPUT, PILOT, SEED, content_manifest, ensure_same,
                    execution, file_hash, file_map, module_for, prepare as freeze_cases, tier)

ARMS = ("with","without","sol_with","sol_without")
LUNA_ARMS = ARMS[:2]
VERSION = "four-blind-v1"
EXECUTION = {"with":[LUNA,"high","standard"],"without":[LUNA,"high","standard"],
             "sol_with":[SOL,"medium","batch"],"sol_without":[SOL,"medium","batch"]}


def verify_case(run,name):
    frozen=run/"frozen"/name
    identity=load(frozen/"identity.json")
    recorded=load(frozen/"manifest.json")
    observed=content_manifest(frozen/"skill","runtime")
    module=module_for(name)
    asset_dir=HERE/module.__name__.replace("_cases","_assets")
    if (digest(load(frozen/"case.json"))!=identity["case"] or
        file_hash(Path(module.__file__))!=identity["grader"] or file_map(asset_dir)!=identity["assets"] or
        observed["digest"]!=load(run/"plan.json")["skill_digests"][name] or
        observed["digest"]!=identity["skill"] or observed["digest"]!=recorded["digest"] or
        observed["files"]!=recorded["files"]):
        raise ValueError("Frozen case changed: "+name)


def verify_arm(folder):
    actual=file_map(folder)
    actual.pop("arm-manifest.json",None)
    if actual!=load(folder/"arm-manifest.json"):
        raise ValueError(f"Arm evidence changed: {folder}")


def _front_protocol(run,expected):
    path=run/"protocol"/"front_replay.py"
    if not path.is_file() or file_hash(path)!=expected:
        raise ValueError("Frozen front-style replay protocol changed")
    return path


def _freeze_front_protocol(run):
    source=HERE/"front_replay.py"
    expected=file_hash(source)
    path=run/"protocol"/source.name
    if not path.is_file():
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,path)
    _front_protocol(run,expected)
    return expected


def _legacy_review_available(run):
    path=run/"pilot-review.json"
    if not path.is_file():
        return False
    gate=load(path)
    if gate.get("approved_to_continue") is not True or gate.get("judge_version")!=PAIR_VERSION:
        return False
    for name in PILOT:
        result=run/"cases"/name/"result.json"
        if not result.is_file() or gate.get("pilot_hashes",{}).get(name)!=file_hash(result):
            return False
    return True


def prepare(run,runtime=None):
    path=run/"matrix-plan.json"
    if path.is_file():
        plan=load(path)
        if plan.get("origin")=="fresh":
            _front_protocol(run,plan["front_replay_sha256"])
        return plan
    unfrozen=[name for name in NAMES if not (run/"frozen"/name/"identity.json").is_file()]
    if unfrozen or not (run/"plan.json").is_file():
        freeze_cases(run,unfrozen or NAMES,runtime if runtime is not None else Path.home()/".codex"/"skills")
    existing=set()
    for name in NAMES:
        verify_case(run,name)
        for arm in LUNA_ARMS:
            directory=run/"cases"/name/arm
            if (directory/"arm-manifest.json").is_file():
                verify_arm(directory)
                existing.add((name,arm))
    fresh=len(existing)!=len(NAMES)*len(LUNA_ARMS) or not _legacy_review_available(run)
    if fresh and any(name=="front-style" for name,_ in existing):
        raise ValueError("A fresh matrix requires the corrected front-style replay for all arms. Use a new run directory.")
    rng=random.Random(SEED+1)
    # Each four-case block uses all four label positions once per arm.
    roster=NAMES.copy()
    rng.shuffle(roster)
    labels={}
    for start in range(0,len(roster),4):
        arms=list(ARMS)
        rng.shuffle(arms)
        offsets=list(range(4))
        rng.shuffle(offsets)
        for name,offset in zip(roster[start:start+4],offsets):
            labels[name]=arms[offset:]+arms[:offset]
    meter=Meter(run)
    try:
        with meter.db:
            meter.db.execute("BEGIN IMMEDIATE")
            calls=meter.db.execute("SELECT * FROM calls ORDER BY id").fetchall()
            if any(row["state"]=="pending" for row in calls):
                raise RuntimeError("Unresolved charge before matrix preparation")
            if fresh and any(
                row["model"]!=LUNA or row["skill"] not in NAMES
                or ("billing_route" in row.keys() and row["billing_route"]!="standard")
                or not any((row["slot"] or "").startswith(f"{row['skill']}/{arm}/turn-") for arm in LUNA_ARMS)
                for row in calls
            ):
                raise ValueError("A fresh matrix can only start with Luna execution receipts. Use a new run directory.")
            paid=meter.totals()["paid"]
    finally:
        meter.db.close()
    plan={"version":VERSION,"parent_plan_sha256":file_hash(run/"plan.json"),
          "names":NAMES,"labels":labels,"seed":SEED+1,"cap_nusd":CAP,"paid_before_matrix_nusd":paid,
          "execution":EXECUTION,
          "judge":[SOL,"high","batch"],"batch_rates_nusd":{"input":1000,"cached":50,"write30m":1250,"output":5000},
          "judge_reserve_nusd":{n:{"light":9500000,"medium":12500000,"heavy":17000000}[tier(n)] for n in NAMES},
          "per_arm_output_limits":{n:OUTPUT[tier(n)][0] for n in NAMES},
          "score_weights":{"program":0.3,"ai":0.7},"interaction":"delta_sol - delta_luna"}
    if fresh:
        plan.update(origin="fresh",calls_before_matrix_max_id=calls[-1]["id"] if calls else 0,
                    front_replay_sha256=_freeze_front_protocol(run))
    ensure_same(path,plan)
    return plan


class MatrixLunaMeter(Meter):
    def other_work(self,skill,slot):
        # Check the same unified judge reserve under the Standard meter's SQL lock.
        return BatchMeter._judge_reserve(self,skill,slot)


def _front_grade(run,plan):
    path=_front_protocol(run,plan["front_replay_sha256"])
    module=ModuleType("matrix_frozen_front_replay")
    module.__file__=str(path)
    exec(compile(path.read_bytes(),str(path),"exec"),module.__dict__)
    return module.grade


def new_arm(run,name,arm):
    dest=run/"cases"/name/arm
    if (dest/"arm-manifest.json").exists():
        verify_arm(dest)
        return
    plan=load(run/"matrix-plan.json")
    model,effort,route=plan["execution"][arm]
    options={}
    if name=="front-style" and plan.get("origin")=="fresh":
        options["grade_override"]=_front_grade(run,plan)
    meter=MatrixLunaMeter(run) if route=="standard" else BatchMeter(run)
    try:
        execution(run,name,arm,meter,model=model,effort=effort,**options)
        print(f"VERIFIED {name} {arm}",flush=True)
    finally:
        meter.db.close()


def new_judge(run,name):
    import matrix_grade
    out=run/"cases"/name
    for arm in ARMS:
        verify_arm(out/arm)
    chosen,version=matrix_grade.case_version(run,name)
    if (chosen/"matrix-result.json").is_file():
        result=load(chosen/"matrix-result.json")
        if result.get("judge_version")!=version:
            raise ValueError("Superseded matrix judge")
        return
    m=BatchMeter(run)
    try:
        row=matrix_grade.judge(run,name,m)
        print("SCORED",name,row["delta_luna"],row["delta_sol"],flush=True)
    finally:
        m.db.close()


def revise_front_motion(run):
    """Replay the same four submissions; preserve the original grader, evidence and judgment."""
    import front_replay
    import matrix_grade
    name="front-style"
    verify_case(run,name)
    original=run/"cases"/name
    if not (original/"matrix-result.json").is_file():
        raise ValueError("Original matrix result required")
    directory=run/"corrections"/name
    directory.mkdir(parents=True,exist_ok=True)
    grader=Path(front_replay.__file__)
    frozen=directory/"front_replay.py"
    if not frozen.is_file():
        shutil.copyfile(grader,frozen)
    if file_hash(frozen)!=file_hash(grader):
        raise ValueError("Revised grader changed after freeze")
    for arm in ARMS:
        source=original/arm
        verify_arm(source)
        dest=directory/arm
        if (directory/f"{arm}-ready.json").exists():
            verify_arm(dest)
            continue
        shutil.copytree(source,dest,dirs_exist_ok=True)
        if load(dest/"execution.json")["status"]=="ok":
            observations=front_replay.grade(load(dest/"answer.json"),dest)
            save(dest/"verification.json",observations)
        for f in ("answer.json","execution.json"):
            if file_hash(dest/f)!=file_hash(source/f):
                raise ValueError("Replay changed an original answer or execution")
        hashes=file_map(dest)
        hashes.pop("arm-manifest.json",None)
        save(dest/"arm-manifest.json",hashes)
        save(directory/f"{arm}-ready.json",{"original_manifest":file_hash(source/"arm-manifest.json"),
                                           "revised_manifest":file_hash(dest/"arm-manifest.json")})
    ensure_same(run/"matrix-revisions.json",{name:{"previous":VERSION,"judge_version":"four-blind-v2-motion",
                "case_dir":"corrections/front-style","grader_sha256":file_hash(frozen),
                "reason":"Initial exit-motion observation could sample a transition reversing before entry had completed. Check ordinary exit after stable entry; replay rapid reopen separately."}})
    new_judge(run,name)
    matrix_grade.report(run)


def run_cases(run,names,workers):
    # Score each case as soon as all four independent submissions are sealed.
    pending={}
    seen={}
    errors=[]
    for name in names:
        verify_case(run,name)
        seen[name]=set()
        for arm in ARMS:
            directory=run/"cases"/name/arm
            if (directory/"arm-manifest.json").is_file():
                verify_arm(directory)
                seen[name].add(arm)
    with ThreadPoolExecutor(workers) as arm_pool, ThreadPoolExecutor(3) as judges:
        judge_futures={}
        for name in names:
            if len(seen[name])==len(ARMS):
                judge_futures[judges.submit(new_judge,run,name)]=name
            else:
                for arm in reversed(ARMS):
                    if arm not in seen[name]:
                        pending[arm_pool.submit(new_arm,run,name,arm)]=(name,arm)
        for future in as_completed(pending):
            name,arm=pending[future]
            try:
                future.result()
                seen[name].add(arm)
                if len(seen[name])==len(ARMS):
                    judge_futures[judges.submit(new_judge,run,name)]=name
            except Exception as exc:
                errors.append([name,arm,str(exc)])
                print("BLOCKED",name,arm,str(exc),flush=True)
        for future in as_completed(judge_futures):
            try:
                future.result()
            except Exception as exc:
                name=judge_futures[future]
                errors.append([name,"judge",str(exc)])
                print("BLOCKED",name,"judge",str(exc),flush=True)
    import matrix_grade
    matrix_grade.report(run)
    record_attempt(run,names,errors)
    if errors:
        raise SystemExit(1)


def record_attempt(run,names,errors):
    """Retain prior failures while keeping the list of current blockers accurate."""
    unresolved=run/"matrix-incomplete.json"
    journal=run/"matrix-attempts.jsonl"
    previous=load(unresolved) if unresolved.is_file() else []
    entries=[]
    if previous and not journal.exists():
        entries.append({"event":"earlier_attempt","issues":previous})
    entries.append({"event":"attempt_complete","time":datetime.now(timezone.utc).isoformat(),
                    "skills":names,"issues":errors})
    with journal.open("a",encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry,ensure_ascii=False)+"\n")
    current=[issue for issue in previous if issue[0] not in names and
             not (run/"cases"/issue[0]/"matrix-result.json").exists()]
    save(unresolved,current+errors)


def _pilot_results(run,plan):
    import matrix_grade
    results={}
    for name in PILOT:
        verify_case(run,name)
        directory=run/"cases"/name
        for arm in ARMS:
            verify_arm(directory/arm)
        path=directory/"matrix-result.json"
        result=load(path)
        matrix_grade._validate_binding(name,directory,result,plan["labels"][name],VERSION)
        if not matrix_grade._complete_grades(load(directory/"matrix-blind-grades.json")):
            raise ValueError(f"Matrix pilot grading is incomplete: {name}")
        results[name]=(file_hash(path),result)
    return results


def verify_pilot_review(run,plan):
    path=run/"matrix-pilot-review.json"
    if not path.is_file():
        raise ValueError("Review the two pilot results, then run approve-pilot before remaining")
    gate=load(path)
    expected={name:digest for name,(digest,_) in _pilot_results(run,plan).items()}
    if (gate.get("approved_to_continue") is not True or gate.get("judge_version")!=VERSION
            or gate.get("pilot_hashes")!=expected):
        raise ValueError("Matrix pilot review is stale or unapproved")
    return gate


def approve_pilot(run,plan):
    """Record the operator's explicit review of both complete pilot results."""
    import matrix_grade
    path=run/"matrix-pilot-review.json"
    if path.is_file():
        return verify_pilot_review(run,plan)
    results=_pilot_results(run,plan)
    meter=Meter(run)
    costs={}
    try:
        with meter.db:
            meter.db.execute("BEGIN IMMEDIATE")
            total=meter.totals()
            if meter.db.execute("SELECT 1 FROM calls WHERE state='pending' LIMIT 1").fetchone():
                raise ValueError("Matrix pilot approval requires settled billing")
            if total["paid"]>plan["cap_nusd"]:
                raise ValueError("Matrix pilot charges exceeded the round cap")
            for name in PILOT:
                rows=meter.db.execute("SELECT slot,spent FROM calls WHERE skill=? AND state='settled'",(name,)).fetchall()
                roles={matrix_grade._cost_role(row["slot"],name) for row in rows}
                if not {*ARMS,"judge_four"}<=roles:
                    raise ValueError(f"Matrix pilot is missing settled execution or judge usage: {name}")
                costs[name]=sum(row["spent"] for row in rows)
            gate={"approved_to_continue":True,"judge_version":VERSION,
                  "pilot_hashes":{name:sha for name,(sha,_) in results.items()},
                  "scores":{name:{arm:result["sides"][arm]["auto"] for arm in ARMS}
                            for name,(_,result) in results.items()},
                  "cost_by_skill_nusd":costs,"total_nusd":total["paid"],"unsettled_reserve_nusd":total["held"],
                  "approved_at":datetime.now(timezone.utc).isoformat(),
                  "review":"Operator attested to review of the two four-arm pilot results by running approve-pilot."}
            ensure_same(path,gate)
    finally:
        meter.db.close()
    return gate


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","pilot","approve-pilot","remaining","report","revise-front-motion"))
    parser.add_argument("--run",type=Path,required=True)
    parser.add_argument("--runtime",type=Path,default=Path.home()/".codex"/"skills")
    parser.add_argument("--workers",type=int,default=6,choices=range(1,17))
    args=parser.parse_args()
    run=args.run.resolve()
    plan=prepare(run,args.runtime)
    if plan["parent_plan_sha256"]!=file_hash(run/"plan.json"):
        raise ValueError("Base plan changed")
    if (plan["version"]!=VERSION or plan["names"]!=NAMES or plan["cap_nusd"]!=CAP
            or plan["execution"]!=EXECUTION or plan["judge"]!=[SOL,"high","batch"]):
        raise ValueError("Frozen matrix execution configuration changed")
    if args.action=="prepare":
        print("Prepared",len(plan["names"]),"matrix cases",flush=True)
    elif args.action=="pilot":
        run_cases(run,PILOT,args.workers)
    elif args.action=="approve-pilot":
        approve_pilot(run,plan)
        print("Pilot review recorded for",", ".join(PILOT),flush=True)
    elif args.action=="revise-front-motion":
        if plan.get("origin")=="fresh":
            raise ValueError("The fresh matrix already freezes the corrected front-style replay")
        revise_front_motion(run)
    elif args.action=="remaining":
        verify_pilot_review(run,plan)
        run_cases(run,[n for n in NAMES if n not in PILOT],args.workers)
    else:
        import matrix_grade
        matrix_grade.report(run)


if __name__=="__main__":
    main()
