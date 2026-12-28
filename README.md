# Lone's skill

个人使用的 17 个 Agent Skills 和一份 [AI 协作手册](AGENT.md)。从[技能目录](skill/README.md)按任务选择，也可以直接看下面几个入口。

| 想做的事 | 从这里开始 |
| --- | --- |
| 接手旧项目，核实上次的决定 | [project-memory](skill/project-memory/SKILL.md) |
| 追踪一段代码的调用关系，评估改动影响 | [project-investigator](skill/project-investigator/SKILL.md) |
| 设计页面交互或挑选图表 | [front-style](skill/front-style/SKILL.md) · [dataviz](skill/dataviz/SKILL.md) |
| 编写技能并比较启用前后的结果 | [skill-create](skill/skill-create/SKILL.md) · [skill-test](skill/skill-test/SKILL.md) |

## 使用

每个技能以目录里的 `SKILL.md` 为入口。安装到 Codex 时，按需将整个技能目录复制到 `~/.codex/skills/`，保留随附的脚本、参考资料、资源和许可。部分技能会引用同级技能。使用 `skill-test` 的目录对照时，请从本仓库根目录运行[评测入口](skill/evaluations/harness/README.md)。

`AGENT.md` 保留了个人协作偏好。需要在 Codex 中自动加载时，挑选适用的条目合并到项目的 `AGENTS.md`，并按存放位置调整技能目录链接。

## 离线检查

在仓库根目录用 Python 3.12 运行以下命令，分别校验运行版索引和五道示例题的输入。两条命令都不会调用模型。

```powershell
python -B -X utf8 skill/skill-create/scripts/build_index.py skill --profile runtime --check
python -B -X utf8 skill/evaluations/harness/bank_run.py check --skill-dir skill/skill-test
```

本仓库收录技能运行文件、创建模板和目录对照示例。私人工作记录、完整开发测试集、历史回执与本机配置留在原工作区。第三方改编部分保留原有声明，见 [3d-builder](skill/3d-builder/LICENSE) 和 [skill-search](skill/skill-search/LICENSE)。
