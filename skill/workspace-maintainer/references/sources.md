# 方法来源与适配

来源原文由本轮主代理读取并在 `skill/REVIEW.md#workspace-maintainer-20261026-advice` 记录；没有安装或执行其外部代码。仓库规模是当时发现门槛，不代表单项方法有效性。

| 来源 | 采纳 | 本技能适配与限制 |
| --- | --- | --- |
| [Composio file-organizer](https://github.com/ComposioHQ/awesome-claude-skills/blob/master/file-organizer/SKILL.md) | 盘点、分组、具体计划与移动记录 | 先算证据保留集，不按月份、名字、mtime 或 hash 推定可删；沿用项目目录，以可恢复隔离代替直接清除 |
| [GitHub docs-sync-audit](https://github.com/github/awesome-copilot/blob/main/skills/docs-sync-audit/SKILL.md) | 文档与代码/配置双向核对、生成源、链接与命令检查 | 按请求缩小范围，补语义保留映射、条件/例外与历史时态、同口径字符统计；不执行未知文档代码 |
| [GitHub git-commit](https://github.com/github/awesome-copilot/blob/main/skills/git-commit/SKILL.md) | diff 驱动、项目约定与提交后核对 | 保护无关暂存与混合改动，不照搬 unstage；本地提交与 push/PR/历史改写分开授权 |
| [Git ignore](https://git-scm.com/docs/gitignore)、[Git ls-files](https://git-scm.com/docs/git-ls-files)、[Gitleaks](https://github.com/gitleaks/gitleaks) | tracked与ignore区别、Git路径状态和现成secret-scanner能力边界 | 增加只读隐私追踪审查，仅输出路径/状态/脱敏依据；内容扫描、远端状态和历史改写分别说明，未安装/执行Gitleaks |

外部方法只作为设计依据。文件脚本检查、构造压缩示例和模型业务评估分别报告，不以来源或自动检查声称真实清理收益。
