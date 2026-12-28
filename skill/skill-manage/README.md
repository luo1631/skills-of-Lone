# skill-manage

入口见 [SKILL](SKILL.md)。唯一协议为[运行操作](references/operations.md)、[库操作](references/library.md)、[清理](references/cleanup.md)；作者格式与质量方法仍归同级 create。首次拆分保留旧工具路径，显式依赖同级 `skill-create`，不保证单包完整运行。

兼容工具职责（以下均在 `../skill-create/scripts/`）：

- `skillmd`、`openai_yaml`：共享解析／adapter 校验；`validate_skill`、`validate_evals`、`verify_deliverable`：源码、用例与交付检查。
- `generate_openai_yaml`、`init_evals`：作者辅助。
- `eval_runner`、`executor`、`trace`、`materialize`：材料、后端、追踪与落盘；`view_trace`：轨迹查看。
- `grade`、`aggregate`、`check_assertions`：评分、绝对质量／Δ 聚合与断言诊断。
- `skill_review`、`analyze`、`review`、`improve`、`improve_description`、`trigger_eval`：评审、归因、人工反馈、候选与触发设施；方法判断归 create。
- `package_skill`、`install_skill`、`build_index`、`loader`、`skill_transaction`、`skill_manifest`：分发、登记、内容身份及恢复。
- `skill_library`：本地查询、冻结移除计划、同根可恢复移除／恢复；不永久删除。
- `verify_run`、`selftest` 及 create 的 `evals/verify_delivery.py`：运行核验与工程回归。

按当前风险选择检查，不依次运行清单。模型、网络与费用遵守授权；工程检查不证明模型业务收益。源码 `evals/migration.json` 保存新旧用例身份映射（不随运行包分发），旧成绩不转为拆分后的通过。
