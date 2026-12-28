# 运行、材料、安全与生命周期

> 何时读：运行评估、准备 CLI/API/native 材料、排查超时/预算/追踪、写回候选、打包或安装时阅读。
> 本文件是运行与发布的唯一协议；文件要求见 [作者契约](../../skill-create/references/creation_contract.md)，质量判定见 [评估方法](../../skill-create/references/eval_loop.md)。

## 1. 解释器、根路径与常规排错

所有 `scripts/` 均指同级 `skill-create/scripts/` 兼容工具包，不是本技能或业务 cwd。先核对目录与当前 Python（可用 python、py 或已确认 .venv），缺依赖按 [SKILL](../SKILL.md) 核授权与可用性，不自行扩装；不以历史环境代替核对。

常规路径直接调用；失败、输出异常、帮助／文档不一致或需核对确定性边界时，保存命令、退出码、stdout/stderr、输出路径，再读相关实现及调用方，不扩为全目录审计。

按当前步骤选工具，不依次执行整表；参数不明先看 `--help`，不为满足参数补造事实。

| 当前需要解决的决定 | 调用方式（从创建器根目录运行） | 结果如何用于下一步 |
| --- | --- | --- |
| 交付命令是否真的产生期望结果 | 单条直接运行；多命令需可复核记录时用 `python scripts/verify_run.py --manifest <json> --output <plan.json> --dry-run`，核对后去掉 `--dry-run` 并改用结果路径 | manifest 只接受可信的显式 argv，期望先由任务契约确定；核对 stdout/stderr、退出码、JSON 值与类型，再判断交付是否成立 |
| 已有反馈是否能形成候选改进 | `python scripts/improve.py <target> --iteration <run-dir> --proposal-file <proposal.json> --prepare-candidate` | 冻结 source 起始身份并保存候选；真实反馈无需先伪造 trace/analysis，按 §6 验证审查后提交 |
| 当前运行版是否对应验收内容 | `python scripts/skill_manifest.py <source> --runtime <installed-skill> --release-file <release.json> --json` | 区分内容对应与发布证据；无旧发布记录可省略 release 参数，状态为 unknown，不冒充已验收 |

`verify_run.py` 的 dry-run 会写指定计划文件，区别于下文 runner 的零写入 dry-run。其期望退出码缺省为 0；不能把本次 stdout 回填成期望来证明自己正确。命令符合期望不自动证明业务正确；期望按作者测试方法独立确定。

`evals/verify_delivery.py` 默认只把报告写到 stdout；需要留存时显式传 `--output <path>`，已有文件会拒绝覆盖并以 exclusive create 写入。

核验 manifest 顶层为 `{"runs": [...]}`；每项必须有唯一 `id`、字符串数组 `argv`，并声明至少一种期望：`expected_exit_code`、精确文本 `expect_stdout` 或完整 JSON 值 `expect_stdout_json`。后两种互斥，JSON 比较区分布尔值与数字。可选 `cwd` 相对 manifest 所在目录解析，另可给 `stdin` 和正数 `timeout_s`；输出路径不得覆盖 manifest。按当前任务填实际命令和事前期望，不从 Markdown 自动提取后执行。

## 2. 执行准备与材料分配（需要运行评估时）

`eval_runner.py` 负责准备和执行带技能/基线运行。先用：

```bash
python scripts/eval_runner.py <skill-path> --iteration N --dry-run
```

`--dry-run` 是整批预检：检查用例、输入、前置、技能版本、路径、后端能力、预算和材料，但不调用模型、不写运行目录、不写 `run_end`。预检失败要在执行前报告，不能把缺输入计为模型失败。

需要给 native/人工执行者准备材料而不执行模型时，用：

```bash
python scripts/eval_runner.py <skill-path> --iteration N --prepare-only
```

该模式只生成准备结果：输入副本、运行副本、实际提示和 `material-manifest`，不执行模型调用、不写 `run_end`。准备结果中的 `provided` 只表示路径/副本已给出；执行者是否读取需由原文或工具轨迹证明，无法确认则写 `unknown`。

材料边界按后端固定：

- **CLI**：with_skill 运行副本只放 `SKILL.md`、`scripts/`、`references/`、`assets/`、`agents/` 等运行材料，排除 `evals/`、缓存和链接。提示只暴露该副本；副本不是严格文件系统沙箱，外部 CLI 仍需自行隔离。
- **native**：先给执行者技能 `SKILL.md`，执行者按正文触发读取资源；不要把完整冻结 bundle 的存在当作全部资源已读。保留真实分派提示、代理标识、最终产物和可得的原始工具输出。
- **API**：提示只注入 `SKILL.md` 与用例 `reference_files` 白名单文件正文。无白名单时只说明可用资源路径，不能动态读取目录；非 UTF-8、越界、缺失或超过材料预算在准备阶段失败，不静默截断。

执行者接收用户目标、原始输入和共同约束；用户明确提供的改进反馈属于任务输入，按 prompt/files 传递给两侧。未授权或隐藏的 `expectations`、`quality_criteria`、评分答案、其他配置产物和内部先前反馈属于评分/审查材料，不注入执行提示。

评估执行者是否能从入口自主发现材料时，在用例写 `"input_discovery": {"root": "evals/fixtures/workspace", "entrypoints": ["START.md"]}` 和 `"requires_tools": true`。`root` 相对于技能根，`entrypoints` 相对于该根，所有 `files` 在根下且包含入口。启用时，CLI 执行者的当前目录是 `input-workspace/` 内的指定工作区根，提示只列根和入口。运行器另在 `inputs/` 冻结原始字节，并把实际工作副本变化归档到 `outputs/_input_workspace_changes/`。评分可对照改前原件、改后正文与逐路径 SHA256。native 可用 `--prepare-only` 准备同样副本并自行留存改动与工具证据；API 在预检拒绝该模式。普通用例照常展示 `files`。执行限制依赖 CLI/native 隔离；工作区副本本身无文件系统沙箱能力。

## 3. 工程闸与追踪

执行器后端可插拔（`--backend cli|api`）：

- CLI 超时用 `taskkill /T /F` 清理进程树；API 使用连接/读取超时；
- `--max-tokens` 是 API 请求的生成 token 限制，输入和总费用另计。任意 CLI 的单次限制须由其自身配置；
- `--stop-after-tokens`（旧参数 `--max-total-tokens` 同义）按调用后观测的总用量决定下一次。累计达到阈值或某次用量缺失即暂停后续调用，当前调用仍可能跨过阈值。未设阈值时未知用量不阻断运行。CLI 需要可信的总量字段，API 依响应中的完整 usage；
- `--max-runs` 限制本次新启动的调用数。续跑预算从本次新调用计起，读取缓存不重新计费；
- Ctrl+C 清理进程树并退出 130；可用 `--skip-existing` 续跑；
- 每次运行写 `trace.jsonl` 的 `run_start`/`run_end`/`run_skip`/`run_stop`，`view_trace.py` 可摘要；
- API key 只从环境变量读取，不落盘、不打印、不进命令行。

只有观察到执行完成后才记录 `run_end`。若事后整理 native 记录，写明是 `recorded_after_run`，不把记录时间冒充开始时间；未知的 token、耗时、退出码填 `null` 并解释，不能填写 0。失败、取消和未完成保持真实状态，不能写成 `completed`。

`budget_used` 仅在本次所有调用用量均已知时有效。用 `budget_known_tokens` 读已核对小计，用 `budget_unknown_calls` 看缺失数。需要累计 token 或费用硬上限时，先核对供应商或执行器是否有能兑现的调用前额度约束，再决定是否运行；当前通用运行器提供调用后停止和调用次数限制。

触发评估的 `--skip-existing` 只复用与本次提示、用例、执行后端设置、超时及已挂载技能内容一致且原始 stdout 可核对的有效结果。缺失、异常和旧格式结果会重跑。自主发现用例的业务续跑也核对模式、原始输入、技能材料、实际提示和执行配置；切换输入模式时不复用。修改 CLI 外部配置、账号或运行环境时用新迭代，执行命令参数本身无法证明这些外部条件。

接入现有汇总时使用 `trace.TraceLogger`，不是新增执行后端。`run_end` 至少含 `eval_id`、`config`、真实 `status`、`stdout` 或 `files_created`，并附模型/effort/代理标识、`skill_sha256`、`duration_ms`、`tokens`、`recorded_after_run` 与缺失原因。native 没有退出码时写 `exit_code: null`。

## 4. 评分运行

正式评分使用：

```bash
python scripts/grade.py <workspace>/iteration-N --mode rubric --backend api
```

当前配置的评分材料必须完整、可读、未截断且属于当前用例。`item.files` 声明的输入或 `run_end.files_created` 声明已经产生的文件丢失，属于采集缺口；只有准备材料而没有实际执行终止记录，也不能评分。已结束但没有按任务要求交付、执行失败或超时，在运行记录完整时交给评分者判断任务失败，不能排除失败样本来抬高收益。纯 stdout 任务不因没有 outputs 目录阻断。两侧是否齐全、可比是 `aggregate.py` 计算相对收益的额外前置；`--allow-incomplete` 是聚合器的冒烟选项，不是评分器跳过证据检查的开关。

`score` 事件先通过 `grade.validate_rubric`，包含完整适用维度、非空 evidence 和 `rubric_version: "absolute_quality_v2"`。模型的 overall 不作为程序事实，程序按维度重算；重复评分各轮均成功才可聚合。具体分值和 JSON schema 以 [rubric](../../skill-create/agents/rubric.md) 为准。

## 5. native 子代理记录

当前 `eval_runner.py` 的命令行后端只有 CLI/API；native 分派应由平台或人工完成，不能把它宣称为 eval_runner 的 native backend，也不能擅自接入付费 API。冻结任务、技能版本、模型、reasoning effort、输入和权限；with/without 只在材料上有预期差异。

优先独立上下文；若复用上下文，记录复用范围。不要让执行者读取评分答案、另一配置产物或未授权的内部先前迭代反馈；用户明确提供的反馈仍属于任务输入。准备副本和提示限制不构成 OS 文件隔离。

## 6. 任务内维护、验收与发布

维护强度随影响变化。只读查询、提案和普通工作区编辑按委托交付。决定正式写回本库并生成回执时，工具以候选、实际检查、独立审查和内容身份关联这一版。发布另核目标根和授权。无需为一次局部编辑启动模型评测。

从最可能改变结论的反例开始。发现新证据就针对根因修订，保留失败原件。只剩重复尝试或不断添加单题例外时停下，说明未知项。需要子代理、费用或额外权限时以本次已有授权为准。

创建新技能的源码编写完成后，也可以用空 changes 的提案冻结现有工作区，验收后发布；这不伪称源码此前已经验收。

验收工具自身改变时，在目标外保留旧工具和相对依赖，记录版本。用稳定版本核对发布，用候选版本运行新增行为和兼容回归，明确各自证明了什么。

### 准备可复核候选

迭代目录必须位于目标技能目录外。先保存真实反馈与提案：

```json
{
  "skill_name": "demo",
  "rationale": "本次用户反馈要求修复的具体问题",
  "evidence": ["反馈记录的完整路径或可定位来源"],
  "changes": [
    {"file": "SKILL.md", "action": "replace", "before": "唯一匹配原文", "after": "修改后内容", "rationale": "对应上述反馈"}
  ]
}
```

现有文本修改支持 replace/append/delete；复杂或新增文件可在授权工作区完成后用空 changes 冻结候选，不把文件编辑 DSL 扩成通用开发平台。健康任务无需为了形成提案而修改。模型提案的 reference 通过重复 `--reference-file` 全文提供，`--prompt-budget` 限制提示字符数，超限或缺失先报告，不能截断后继续生成。

```bash
python scripts/improve.py <source> --iteration <run-dir> --proposal-file <proposal.json> --prepare-candidate
```

输出 `<run-dir>/candidate/<skill-name>`、`candidate.json` 和提案记录。source 保持原状，candidate.json 绑定 source 起始 digest、candidate digest、runtime 分发 digest 和提案路径/hash。已有候选不可覆盖，失败不删除原件。未执行评测的 native 反馈不需要伪造 run_end、analysis 或历史来源。

### 实际验证与独立审查

在候选上运行本次需要的检查；完整 source 检查与精确 adapter 检查是发布底线，业务回归按受影响行为选择。核验命令仍使用 §1 的 manifest：

```bash
python scripts/verify_run.py --manifest <checks.json> --output <run-dir>/checks-result.json --skill-path <candidate>
```

`--skill-path` 记录检查前后的候选身份；检查结果放在候选外。检查过程中候选变化、失败或 dry-run 都不能用于提交。检查期望必须来自任务契约；exit 0 只证明该命令成功，不自动证明业务正确性。语义判断由独立审查补充。

非实施者读候选、依据及验证后保存 review JSON：

```json
{
  "schema_version": 1,
  "skill_name": "demo",
  "candidate_path": "候选绝对路径",
  "candidate_digest": "从实际内容清单取得",
  "reviewer_id": "实际审查代理标识",
  "implementer_id": "实际实施者标识",
  "status": "passed",
  "findings": [],
  "evidence": ["实际阅读与检查的依据"],
  "reviewed_at": "实际审查时间"
}
```

未解决阻塞不得 passed；offline/diagnostic 不作独立审查通过。标识与 hash 只证关联，真实审查须有分派／转录；审美及领域判断需相应复核。

汇总 acceptance JSON（schema_version=1）：`skill_name`、`source_digest`、`candidate_path`、`candidate_digest`、`proposal_sha256` 从 candidate.json 取得；`checks` 是实际验证结果的 `{path, sha256}` 数组，`review` 为独立审查文件的 `{path, sha256}`。路径用绝对路径，sha256 从文件字节计算；没有证据不得补写。验收、提案和检查文件保存在候选外。

### 提交、同步与重试

```bash
python scripts/improve.py <source> --iteration <run-dir> --apply --acceptance-file <run-dir>/acceptance.json
python scripts/package_skill.py <source> --output <run-dir>/dist
python scripts/install_skill.py <run-dir>/dist/<skill-name>.skill --root <runtime-root> --force --release-file <run-dir>/release.json
python scripts/skill_manifest.py <source> --runtime <runtime-root>/<skill-name> --release-file <run-dir>/release.json --json
```

发布前核对目标根、包清单和影响。包输出在技能外，禁止包含自身；`--force` 只用于已授权更新，不改 enabled/scope/notes/added_at。

分发契约：打包先校验 source；默认排除所有 `evals/`、缓存、`.pyc`、`.DS_Store`。runtime 继承作者文件／adapter要求，但 evals 可省略，存在仍须合法且至少一条；trigger 仍可选。只授权打包可用 `package_skill.py <source>`；安装授权才运行 `install_skill.py <file.skill> --root <root>`，并执行 `validate_skill.py <installed> --profile runtime`。无环境时给包内清单／排除项及未执行状态，包和安装成功都不代替业务验收。

`--apply` 缺少 acceptance、source 已变、候选已变、提案或验收附件损坏时拒绝提交。描述更新采用同一候选/acceptance 路径，`improve_description.py` 同样需要 `--iteration`，已有候选 apply 不重新调用模型。旧提案和实验可以阅读；新提交必须重新准备与验收，不能把旧分数迁移为新发布证据。

源码提交成功后生成 `release.json`，状态先为 `unsynced`；安装前复核包、内容身份与验收附件，成功后核对运行内容，再写 `published`。source/runtime 是两个事务；运行安装失败不冒充整体成功，保留已验收源码与旧 runtime，修复安装缺口后用原 release 重试。重试前重新核对内容，源码后来改变则回到新候选流程。

候选提交复用 `skill_transaction.py`：准备期间并发修改、路径越界、索引损坏或校验失败则拒绝；提交异常尝试恢复旧目录与索引，恢复失败保留恢复材料。面向单写者，不提供跨 source/runtime 的断电原子性。正常成功清理事务临时目录，持久候选与验收证据保留在迭代目录；后续整理按 [清理与收尾](cleanup.md) 的保留集和依赖保护处理，不按目录年龄直接删除。

## 7. 内容身份与生命周期记录

`skill_manifest.py` 以排序的相对文件路径与文件字节 SHA256 构造内容身份。source 包含 evals；runtime 投影沿用打包排除项（evals、缓存等），比较投影、包与运行副本，不能直接比较完整 source 与 runtime。索引的旧 checksum 仍表示 SKILL.md，新内容字段覆盖整份技能；重建索引不表示新版本已验收。

无发布证据时状态为 `unknown`；有记录且源码后来改变为 `stale`；源码已验收但运行版未同步为 `unsynced`；只有内容与有效发布证据对应时才为 `published`。显式给出的记录损坏不能静默当作不存在。旧索引兼容读取，新增字段由工具生成，不手工编造。

有历史处置需求时再看[清理与收尾](cleanup.md)。清理若改变已验收源码内容，回到新候选验收与同步，不能只重建索引后沿用旧 release。

`evals/` 随源码保留，迭代证据位于技能目录外；维护文档记录当前版本、验收范围、来源链接和未完成项。健康任务记录“不需改动”的依据即可。工程自检可用 `selftest.py --contract-only`、`--recovery-only`、`--lifecycle-only`；这些是工程机制检查，不能宣称生成质量或长期维护成本收益。
