# Skill 成对评测

本仓库提供目录对照所需的脚本，以及 [skill-test 的五道样题](../../skill-test/evals/evals.json)。历史题库、专用回放和个人评测记录未收录。

## 目录对照

提交 `SKILL.md` 和 `evals/evals.json`，未注册目录可直接使用。`init_evals.py` 默认生成 A–E 五题骨架。每题填写实际请求 `prompt` 和完成条件 `expected_output`，按需加 `files`、分项核心要求 `expectations` 及独立质量要求 `quality_criteria`。完成条件与判据只给裁判。

```powershell
$entry = 'skill/evaluations/harness/bank_run.py'
$source = 'skill/skill-test'
$run = 'skill/evaluations/my-skill-first'
python -B -X utf8 $entry check --skill-dir $source

# 以下操作会向外部 API 发送材料并产生费用，需先配置密钥、核对费率并设置预算。
python -B -X utf8 $entry test --skill-dir $source --run $run --max-usd $approvedUsd
```

`check` 离线核材料。`test` 冻结两侧条件，默认 Luna `high` 作答、Sol `xhigh` Standard 盲评。双模型用 `--model luna --model sol`，Sol 作答同样用 `high`。每份作答默认可用 12,000 累计输出 token，包含推理和工具调用的输出。初始正文与 `read_material` 默认每文件每页 16,000 字符，长文件可按字符偏移继续读取。有 Skill 侧可按需读取冻结的指导资源。`prepare` 或 `test` 可传 `--output-limit <tokens>` 和 `--input-page-chars <字符数>` 调整两项额度。裁判默认逐档采用 6,000、10,000、20,000 token，上一档有截断回执才启动下一档。各项额度随运行计划冻结。

查看 `results.md` 的逐项证据、交付完整数和截断数，以及 `report.json` 的产物、Skill 摘要和账本。待复核配对单列，增益只用可判定对数。有截断的配对先复测交付。改 Skill 后用新 `--run` 加 `--case <题号> --baseline <上轮目录>`，沿用原模型、裁判和显式额度。调整额度的前后比较各自冻结在独立目录。离线冻结用 `prepare`、`calibrate`，历史账本用 `report --audit-only` 按原协议核验。

目录入口支持 UTF-8、PNG/JPEG 输入及文本交付。实际命令、工作区编辑和二进制产物走相应 CLI 或专用回放。[执行器操作](../../skill-manage/references/operations.md#2-执行准备与材料分配需要运行评估时)
