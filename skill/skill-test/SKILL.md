---
name: skill-test
description: 比较有无 Skill 的交付差异，查盲评证据、收益与退化，按原条件复测。支持从技能目录接入单题或 A–E 题组，区分技能改动与输入、裁判变化的影响。
---

# Skill 对照测试

先定比较对象。无技能与有技能回答“这份指导有帮助吗”，旧版与新版回答“改写有帮助吗”。同题回归能检出已知问题，迁移要用未参与改写的新任务。想查是否会主动选用，另看[触发评估](../skill-create/references/description.md)。

## 从目录运行

用源码的 `SKILL.md` 和 `evals/evals.json`。单题可从这个完整示例起步，`skill_name` 换成真实目录名。

```json
{"schema_version":3,"skill_name":"unit-converter","evals":[
  {"id":1,"prompt":"把 0.8 千克换算成克。","expected_output":"给出 800 克，保留单位。"}
]}
```

题号用唯一正整数，材料放在相对技能根的 `files`。五档齐全再标 `suite: "a-e"`。在仓库根目录执行以下命令。检查与运行示例见[仓库入口](../evaluations/harness/README.md#目录对照)。

```powershell
$entry = './skill/evaluations/harness/bank_run.py'
python -B -X utf8 $entry list --skill-dir $source
python -B -X utf8 $entry check --skill-dir $source
```

`$source` 是源码绝对路径。以上命令仅检查、列题。用 list 找原题 ID。目录执行器支持 UTF-8 和 PNG/JPEG 输入、答复及文本文件交付。混合题组可给 check 和 test 传 `--case $id` 选择适用题。需要真实命令、编辑或二进制实物时选[能完成该动作的执行器](../skill-manage/references/operations.md#2-执行准备与材料分配需要运行评估时)。

实跑沿用已授权的模型、用途与费用上限。两侧共享输入、工具和模型条件，判据只给匿名裁判。每轮在仓库 `skill/evaluations/` 下用独立目录。复测沿用原题 ID 和上轮显式参数（`--model`、`--assessment-config`、`--input-page-chars`、`--output-limit`），`--baseline` 核对可比性。续跑用原目录和原参数。

```powershell
python -B -X utf8 $entry test --skill-dir $source --run $run --max-usd $approvedUsd
python -B -X utf8 $entry test --skill-dir $source --case $id --baseline $run --run $nextRun --max-usd $approvedRetestUsd
```

## 解释差异

对照 `results.md`、原始产物和争议原句。先查退化造成的实际后果，再看救回了哪些错误。双过可保留，双败先看共同条件。证据缺失或判据有歧义时列为待复核，保留报告的分数、分母、阈值和费用。用对照或轨迹定位技能影响的决定，再[提炼改进](../skill-create/SKILL.md#创作与回收)。检查指导缺失、资源不可达和截断。证据不足时保留为假设。少量配对只能说明这些任务与模型下的表现。
