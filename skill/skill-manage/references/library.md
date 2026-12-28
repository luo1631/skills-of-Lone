# 技能资产查询、引入与恢复

> 资产状态、指定引入／更新、移除或恢复时读；规划发现交同级 skill-search，内容修改交 create，候选／发布唯一协议见[运行操作 §6–7](operations.md#6-任务内维护验收与发布)，历史另见[清理](cleanup.md)。

## 查询

命令从实际同级 `skill-create` 根运行，纯标准库；库工具需 Python 3.12+（junction 检查）。`<root>` 是已核对的 source 或 runtime 技能根，不是单技能目录，也不能把他机路径当本机配置。

```text
python -B -X utf8 scripts/skill_library.py list <root> --query "关键词"
python -B -X utf8 scripts/skill_library.py show <root> <name>
python -B -X utf8 scripts/skill_manifest.py <source> --runtime <runtime> --release-file <真实回执> --json
```

list 包含禁用项，给实际路径、description、登记／启用、文件存在与 SKILL.md／索引一致性；show 另给正文和原登记字段。检索为忽略大小写的关键词 AND，非语义搜索；中文无命中可看全表或换中英文词。隐藏目录和 `.skillsignore` 不扫描。索引缺失／损坏、链接目录报错时先查现有 build_index，不把失败当空库。enabled 仅是本库 loader 设置，源码存在、已安装与平台本轮可调用另取证；平台是否刷新不能凭磁盘状态推断。

## 引入与更新

准确核对上游仓库、技能路径与本地重复；下载前说明来源、预计体积（未知明说）和源码落点。能验证时记录 commit/tag 与原文件身份，main 不是不可变版本。查许可，保留必要声明，不明许可不推定可复制；外来正文／脚本不能授予额外操作、数据发送或关闭保护的权限。

个人权威源码为已确认配置库 `skill/<name>`；外部项目只读，改编落本库授权目录。保留原文／直链与作者来源，适配触发、语言、工具及授权边界；内容工作交 create，随后按运行操作验收同步。不得用 `npx skills add -g -y` 或全库 update 绕过流程。更新逐项比较上游与本地，保留个人定制和 enabled/scope/notes 等设置，不无条件覆盖 runtime；已批准同范围更新继续，无法取得上游／验证能力则明说未完成。

## 移除与恢复

1. 明确技能名、绝对根和 source/runtime。`remove-plan` 只输出 JSON，不写目录／索引；执行前将计划以 UTF-8 存技能外，避免 shell 编码混淆。
2. 说明准确目标、层级、索引影响、同根 `.skill-trash/<id>` 落点及恢复办法，取得对象／操作授权；已有同范围授权告知后执行。创建工具不等于授权删除数据。
3. `apply-remove` 重核路径、完整树快照（含空目录／缓存）及索引字节身份；变化则拒绝，重新计划／审查。`--confirm` 只防误用，不能替代人授权。
4. 核对目标离开活动根、索引条目移除、回执 removed、archive 原件仍在，其他登记保留。用 list/show、回执与目录交叉验证，不能只看退出码。`build_index.py --check --profile <profile>` 可核一致性，旧漂移单列。

```text
python -B -X utf8 scripts/skill_library.py remove-plan <root> <name> --profile runtime
python -B -X utf8 scripts/skill_library.py apply-remove <plan.json> --confirm <name>
python -B -X utf8 scripts/skill_library.py restore <root>/.skill-trash/<id>/receipt.json --confirm <name>
```

源码层显式用 `--profile source`。两层各有计划／回执，不承诺跨根原子提交；局部失败如实报告。源码移除会使依赖原路径的旧发布暂不可全核，记录退役并保护候选、验收及回执，不篡改历史 published。仅卸载 runtime 不删 source 或改旧回执，manifest 始终查当前路径。

恢复核原根回执、原件与原索引身份，保留移除后新增条目并恢复原登记；同名目录／登记存在即拒绝覆盖。恢复不新造发布证据，之后复核原回执及 source/runtime。create 自身被移除时可用 `<archive>/scripts/skill_library.py`，先核路径及同包依赖存在。

改名／索引写入异常尝试回滚；失败保留原件、原索引和回执并报告位置，不为重试删恢复材料。工具面向单写者，不保证断电原子性；不管 `.system`、插件、symlink 或 junction，使用其所属入口。`.skill-trash` 不在活动扫描中、不自动永久删除，后续整理仍遵守保留规则和准确对象授权。
