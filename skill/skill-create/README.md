# skill-create

负责方法、内容和行为评估；资产生命周期归同级 [skill-manage](../skill-manage/SKILL.md)。先按 [SKILL](SKILL.md) 识别终点，普通局部优化不启动完整设计、模型跑分或管理清单。

| 需要 | 唯一正文 |
| --- | --- |
| 从任务提炼关键决策、选择资源、设计测试与归因 | [创建方法](references/creation_guide.md) |
| 完整源码、frontmatter、adapter、evals 与校验 | [作者契约](references/creation_contract.md) |
| 业务质量、独立期望、对照与收益解释 | [评估方法](references/eval_loop.md) |
| 描述边界、near-miss 与触发评估 | [description](references/description.md) |
| 最小骨架 | [模板](assets/template/SKILL.md.example)，其他示例按需选用 |
| 评分／断言／归因／技能评审的输出协议 | [rubric](agents/rubric.md)、[grader](agents/grader.md)、[analyzer](agents/analyzer.md)、[reviewer](agents/skill_reviewer.md) |
| 运行、候选、发布与恢复 | [管理操作](../skill-manage/references/operations.md)、[库操作](../skill-manage/references/library.md)、[清理](../skill-manage/references/cleanup.md) |

兼容工具包仍在本目录 `scripts/`，不随职责拆分搬移或复制。方法设计由本技能解释，运行／发布规则由管理技能解释；脚本完整职责表见[管理 README](../skill-manage/README.md)。主要作者入口：

```text
python scripts/validate_skill.py <skill-path> --profile source
python scripts/generate_openai_yaml.py <skill-path> --check
python scripts/verify_deliverable.py <skill-path>
```

先核对根目录和解释器；不凭命令名宣称已运行。工程结构、业务产物、相对收益各自取证；比较前冻结两侧能力、处理变量及范围，健康基线可通过。历史报告保留原口径，不重新解释为当前收益。管理规则不妨碍只交建议、草案或源码；实际提交与发布才读取对应操作章节。
