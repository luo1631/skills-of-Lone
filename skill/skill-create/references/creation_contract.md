# 作者契约：完整源码与内容校验

> 创建完整技能、审查源码或修改 adapter／evals 时读取；方法见[创建指南](creation_guide.md)，实际提交／分发见同级管理技能[运行操作 §6–7](../../skill-manage/references/operations.md#6-任务内维护验收与发布)。

开放 Agent Skills 格式要求 `SKILL.md` 的 name/description；`agents/openai.yaml` 与 source 用例是本库约定，不升级为普通业务答案要求。source 是可修改权威源码；runtime 是分发副本，差异只在管理操作定义。

| 完整 source 文件 | 要求 |
| --- | --- |
| `SKILL.md` | 必需；frontmatter 的 name 与目录名一致 |
| `agents/openai.yaml` | 必需；配置合法且匹配技能名 |
| `evals/evals.json` | 至少一道有效用例。声明 `"suite": "a-e"` 时，`difficulty` 为 A 至 E，各档一道 |
| `evals/trigger.json` | 可选；存在即校验 |
| `scripts/`、`references/`、`assets/` | 按需；存在不可为空 |

按 [A–E 的验收职责](creation_guide.md#5-设计能区分错误的测试)组织真实任务。默认 v3 骨架五题，也可从单题开始，暂不声明套件，每题填 `prompt`、`expected_output`，材料与分项判据按需添加。旧 v1/v2 继续可读。

- 本库 name 用 1–64 个小写英文字母、数字和连字符，连字符不连续、不放首尾，与目录名一致。description 写明能力和场景，最多 1024 字符。
- adapter 的 `default_prompt` 含精确 `$<name>` token；旧 `$skill-name` 仅兼容模式告警接受，严格检查拒绝。
- `generate_openai_yaml.py` 局部更新保留未改字段，生成后以 `--check` 检查过期／非法内容。
- 模板只选实际所需资源，教学示例不自动成为技能能力。

以下 `scripts/` 相对实际 skill-create 根，先核对解释器，不按业务 cwd 猜路径：

```text
python scripts/validate_skill.py <skill-path> --profile source
python scripts/generate_openai_yaml.py <skill-path> --check
```

生成 adapter 时去掉 `--check`。用 `init_evals.py <target>` 准备骨架。需要对照且已有执行授权时，使用[个人库目录对照](../../evaluations/harness/README.md#目录对照)直接试跑候选。需真实命令或专用环境的题，用 `eval_runner.py <target> --list` 查题，再按执行契约运行。

普通编辑按影响验证源码。正式写回本库并生成发布回执时，按管理操作核对候选和验收依据。`evals/` 是源码回归资产；`evaluations/` 的 trace、benchmark、review 留在技能外，不属于运行包。旧报告保留原貌，重新聚合须标原口径，不能回写为新验证。只有授权包含分发／注册才继续打包安装；已含完整维护则连续完成，不逐命令重问。
