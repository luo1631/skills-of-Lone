# 规划探索中的参考与能力发现

## 去哪里找，取决于要作什么决定

指定核实项目身份时，从用户给的来源查维护者及原文。同名仓库可能属于不同项目，查不到时说明缺口。要判断本机能否完成工作，可查本地工具或技能的实际入口。管理工具可列 source/runtime 的名称与 description（含禁用项）；零命中时换同义词或看全表，再读相关正文。源码、安装、索引启用、平台本轮可调用分别核实。

为新能力选型时，GitHub、包仓库、作者文档、专业社区或其他当时更合适的来源都可用。查某个特性时看当前版本的说明、实现或样例；查质量时优先与当前输入相关的结果。名气和热度帮助发现候选，无法回答某个版本是否满足具体要求。对方提供了足够可靠的资料时直接利用。公开查询只发必要的通用词，专有名称、正文和秘密留在本地。

例如，提取 PDF 表格时，文本页与扫描页需要的能力不同。如果用户给出了扫描页和两个候选的当前文档，先看谁支持图像输入、谁能保留单元格关系。已获试用授权时可拿同一页比对输出；只获查证授权则说明依据与待验证项。下一次换成文本页或另一种版式，选择也可能随之改变。

## 从证据到采用

为 `skill-create` 或业务技能找参考时，保留能解决当前问题的做法、原文出处及迁移条件。有复制或分发需求再核对许可，有接入需求再核对依赖、权限、数据边界和成本；指定平台或版本按用户要求。只有身份问题便直接回答；有采用决定，再把依据与接入条件交给所属入口，见 [SKILL](../SKILL.md)。主 Agent 可用同一代表输入核验实际结果。

## skills.sh 目录查询

需要在这个目录发现 Agent Skills 时可用以下只读脚本。其他资源可走各自合适的入口。

```text
python -B -X utf8 scripts/search_skills.py "skill creator" "skill evaluation" --limit 5
python -B -X utf8 scripts/search_skills.py "testing" --owner anthropics --limit 5
```

脚本路径相对本技能根目录；Python 3.10+，纯标准库，至多三条查询并发，每条默认 10 秒、最多 20 个结果、响应上限 1 MiB。输出时间、请求来源、名称/仓库/目录链接和热度，保留服务相关性顺序；不自动下载或安装。接口来自上游 [find.ts](https://github.com/vercel-labs/skills/blob/main/src/find.ts) 使用的 `https://skills.sh/api/search`，属于外部接口而非稳定性承诺。

逐查询解释状态：`ok` 且 `received_count=0` 才是真正空数组；合法与异常条目混合为 `partial`，保留合法项及 `rejected` 中从 0 起的原条目 `index`、`reason`；非空输入全拒绝为 `failed`，即使 `count=0` 也不能当零命中。HTTP、超时、响应读取中断、顶层格式或响应大小错误为单条查询的 `error`，不提供命中数。批次全 `ok` 才为 `ok`；含可用查询（包括成功空数组）且有异常为 `partial`，全部失败为 `failed`。后两者退出码为 1，stdout 仍是可解析 JSON，应先读取再报告范围，不能因非零码丢弃合法候选。

接口失败可用已可用的 Web/连接器直接查原仓库，并说明实际补查范围，不伪造结果。若已验证本机存在 Skills CLI，也可用 `npx skills find <query>`；先核对是否联网下载，按个人约定说明来源、大小（未知则明说）和缓存落点，不为查资料默认安装 Node 包。

## 本技能来源

本技能根据 [Vercel Labs / find-skills](https://github.com/vercel-labs/skills/blob/main/skills/find-skills/SKILL.md) 的发现、检索、核实与推荐思路本地化，2026-10-16 读取上游 `main` 正文和 [MIT LICENSE](https://github.com/vercel-labs/skills/blob/main/LICENSE)，2026-11-05重读正文核对发现与采用出口；未固定 commit，链接不承诺未来内容相同。

保留需求驱动检索与推荐方法；本地保留来源核实与适配，规划发现服务业务及技能创建；资产查询、引入、移除恢复交 `skill-manage`，内容修改交 `skill-create`。排行榜优先、固定热度门槛及直接全局安装/更新未沿用，因为它们不能替代本地适配判断与已建立的验收流程。许可正文见随包 [LICENSE](../LICENSE)。这是本地化版本，不由 Vercel 或 GitHub 为本地工具背书。
