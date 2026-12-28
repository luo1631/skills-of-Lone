# Agent 架构决策手册

> 何时读：按当前决定读取：拓扑 §1–2、状态 §3–4、工具 §5、路由/并行 §6、恢复/审批 §7、生命周期 §8、验证 §9、实施 §10；局部修改从受影响契约开始。本文解决“该用什么拓扑、状态和失败语义”；具体框架映射见 [框架对照与证据](framework-comparison.md)。

## 1. 从任务不确定性选择边界

理解自然语言、权衡不完整信息或选择能力可交给模型。规则、审计和授权由实际执行层落实，业务真相来自负责相关记录的系统。

固定流程可以在一个或多个节点调用模型，例如结构化提取或语义判断。后续动作需要依据工具反馈改变时，可以用 loop。框架对 Agent 的定义各异，顺着一次任务核对谁决定下一步、谁实际执行。

## 2. 拓扑选择

| 拓扑 | 适用线索 | 按支持的能力核对 | 常见误用 |
| --- | --- | --- | --- |
| 单 Agent loop | 一个目标域，模型根据反馈选择下一步 | 工具反馈、继续或结束的条件、运行预算 | 为每个工具造一个 Agent |
| Sequential workflow | 阶段和顺序确定，可在节点使用模型判断 | 每步输入输出、失败与补偿 | 用自然语言保证顺序 |
| Graph / event workflow | 分支、循环、暂停、重放或多入口 | 状态或事件、路由、需要恢复时的 checkpoint | transcript 兼任控制状态 |
| Fan-out / fan-in | 子任务独立，汇合规则清楚 | 隔离写入、并发限额、排序/聚合、partial failure | 未定义 merge 就并发共享 state |
| Handoff / delegation | 专家上下文或权限需转移 | allowlist、上下文投影、所有权转移、返回协议 | 任意名称路由；多方同时拥有任务 |
| Manager / selector | 动态选人、复核或协调确有收益 | selection policy、round limit、termination、仲裁 | 用 group chat 代替 workflow |
| Agent tree | 子任务递归、需要独立生命周期与容量控制 | parent/child、预算继承、mailbox、join/cancel | 无界 spawn；只看最终文本不清理子任务 |

先选择满足任务硬约束的最简单拓扑。初始就要求权限、上下文或执行域隔离时，比较普通代码、隔离的模型节点和多 Agent 各自能强制的边界。为质量、吞吐或成本增加复杂度时，用已有可行方案和固定任务比较收益。

<a id="3-canonical-turn-state-machine"></a>
## 3. 状态转换示例

下图是一种同时支持路由、审批和恢复的运行方式。可在现有循环、图或事件协议中表达所需的转换。图中的 committed 在进程内表示状态一致更新，跨进程恢复则需要相应的持久记录。

工具或路由在运行中可变时，可保存本轮声明的快照或版本。分发用这份定义解释模型请求，再校验当下权限与批准。把模型结果识别为运行时可验证的动作，例如完成、工具调用或需要批准，再根据相关结果推进状态。

```text
READY
  -> SNAPSHOT_BUILT
  -> MODEL_PENDING
  -> ACTION_PLANNED
      -> FINAL_VALIDATION -> COMPLETED | OUTPUT_REPAIR | FAILED
      -> POLICY_CHECK -> APPROVAL_PENDING | INTENT_COMMITTED | DENIED
      -> HANDOFF_PENDING -> READY(new owner)
  -> INTENT_COMMITTED -> EXECUTING
      -> OUTCOME_COMMITTED
      -> OUTCOME_UNKNOWN -> RECONCILING -> OUTCOME_COMMITTED | SUSPENDED
  -> RESULT_COMMITTED
  -> READY(next turn)

APPROVAL_PENDING -> INTENT_COMMITTED | DENIED
OUTPUT_REPAIR -> FINAL_VALIDATION | FAILED（保留已确认提交）
任何非终态 -> CANCEL_REQUESTED -> CANCELLING -> RECONCILING(若存在未知副作用)
实际工作停止且副作用状态已判定 -> CANCELLED | COMPLETED_WITH_CANCEL_REQUEST | FAILED
预算耗尽 -> LIMIT_REACHED
可恢复基础设施故障 -> SUSPENDED
```

按实际能力核对运行语义。

1. 若限制的是模型调用次数，按真实发起的调用计数。恢复既有待办沿用已记录的进度。
2. 下一次决策读取已处理的实际结果。支持恢复时，记录已完成结果及待办，从仍需执行的步骤继续。
3. 有外部写入时，能以稳定标识关联意图和回执。结果未知时按该标识查明提交状态。见[工具与副作用 §5](#5-tool-与-side-effect-contract)。
4. 收到取消后，把信号传到接管工作的执行者。确认工作停止、已开始的副作用已查明，再按实际结果报告。
5. 终态关闭普通推进路径，向调用方给出可判定的结果。用实际任务退出和资源关闭核对完成状态，按契约补充用量、未完成事项或审批状态。

同步和流式入口共享业务语义。流式另需定义事件顺序、消费者断开时的取消传播以及资源关闭。两种入口按同一业务契约验证。

## 4. 状态与上下文所有权

### 4.1 从用途识别状态

模型输入包括当前指令、能力定义和推理所需的模型消息或工具结果。运行状态决定如何继续，例如下一步、剩余预算或待审批动作。长期记忆服务跨会话检索，checkpoint 记录恢复所需的控制进度。业务状态由负责提交的系统确认。

对会影响决定、外部写入或恢复的状态，确认权威来源和更新时间。需要持久保存时再确定编码、兼容、保留与脱敏要求。不同记录需要关联时，稳定标识或带版本的值能减少复制和漂移。

### 4.2 Context budget

- 根据模型窗口和任务预算限制上下文。需要复现的裁剪或压缩可记录来源和生效位置。
- 工具大输出先结构化提取或存 artifact，再给模型受限摘要与引用。
- memory 写入有触发条件、scope、去重/更新规则和删除路径；检索结果带来源与置信度。

### 4.3 查找对应的契约

下列名称来自常见实现，用于定位职责。可沿实际 SDK、应用流程、事件或存储找到这些职责。

| 常见表示 | 按业务能力核对 |
| --- | --- |
| `AgentSpec` | 稳定能力和运行约束。动态路由所用说明应能区分目标和适用条件 |
| `RunContext` | 本次实际依赖、身份、权限和取消信号 |
| `RunState` | 足以恢复或继续的运行进度，包括适用的待办、终点和预算 |
| `Conversation` | 构造推理上下文所用的模型消息及工具结果，受上下文预算约束 |
| `Tool` | 调用输入、输出和权限。涉及写入时还需核对提交和恢复的行为 |
| `Event/Message` | 可辨认的发送、接收与结果语义。流式结果区分增量和终点 |
| `Checkpoint` 与 `Memory` | checkpoint 应能恢复控制进度，memory 应能检索历史知识 |

## 5. Tool 与 side-effect contract

可用下列维度核对实际工具定义。

```text
identity + description
input_schema -> output_schema
required_context / credentials
side_effect: none | reversible | external_commit
concurrency: parallel_safe | exclusive
idempotency: key/receipt/query strategy
timeout + retryable_errors + max_attempts
approval_policy + redaction_policy
```

调用前核对参数、业务约束、执行权限和所需批准。工具可见性服务模型选择，实际准入由执行端决定。需要恢复的动作先留下可关联的意图。调用后按实际结果记录或查回执，向模型或调用方交付前校验并脱敏。

approval 绑定准确 tool/server、参数、调用 occurrence 与有效期。需要在重启后恢复写入或追查不可安全重试的动作时，执行前持久记录操作意图，可复用事务日志或 outbox。执行后用下游幂等契约、查询接口或可追溯的提交机制确定并记录实际结果。

observation 沿用项目的输出契约，提供本次事实、错误位置和允许的后续动作，保留脱敏与权限校验。纠错缺失时，对照实际送达的工具定义/schema、拒绝发生的阶段、反馈及再采样机会。若多个工具共用出错机制，修共同定义、校验或反馈入口，选另一受影响工具核对非法输入仍被拒绝、合法重提可执行。

| 观察与证据 | 后续动作与停止条件 |
| --- | --- |
| 输入或输出验证错误，已知未产生副作用且模型可修 | 指明字段、约束和失败阶段。在独立预算内修参或修格式，耗尽时报告失败 |
| 确认已提交，后续输出校验失败 | 从回执或已知结果修复输出。仍失败时如实报告已提交的结果和输出错误 |
| 瞬时基础设施错误，工具声明可重试且幂等成立 | 有限 backoff/jitter 重试，保留同一外部提交身份；无法确认幂等或是否提交时转对账 |
| 业务拒绝/权限不足 | 返回拒绝事实，按契约终局或发起准确审批；不包装成瞬时错误重试，也不把权限失败交模型反复猜参数 |
| interrupt/handoff/cancel/limit | 退出通用重试路径，由 runtime 接管对应状态转换 |
| 提交结果未知，包括 timeout 或断流后可能已提交 | 按原操作标识查回执或对账。确认未提交或同标识重试有下游保证时，按契约决定是否继续。其余暂挂或交人工 |
| 程序缺陷/协议破坏 | 失败并保留 trace，不让模型循环“修复”实现缺陷 |

以上 observation 的恢复提示与停止条件借鉴 [ECC agent-harness-construction](https://github.com/affaan-m/ECC/blob/25278e7d7b6cf6e6a4e7a6c8e10f14ff22f0eb5b/skills/agent-harness-construction/SKILL.md)（2026-10-26 读取，[MIT](https://github.com/affaan-m/ECC/blob/25278e7d7b6cf6e6a4e7a6c8e10f14ff22f0eb5b/LICENSE)），按本技能既有幂等、权限与未知副作用边界改写；不采用其固定响应字段、工具粒度分档或默认拓扑。

## 6. Routing、handoff 与并行

已知分支条件时可用固定 edge 或代码策略。需按语义路由时，给模型所需信息和可选目标，执行端强制 allowlist。给路由器的描述应区分能力和适用范围。

handoff 明确：谁拥有当前任务、向新 owner 投影哪些上下文、旧 owner 是否停止、完成后返回谁、输出 schema、错误和取消如何传播。`agent-as-tool` 是调用并返回，`handoff` 是所有权转移；不要混用。

并行分支可用稳定的读取视图和独立结果，或以事务等机制协调共享写入。汇合可等待全部、首个满足条件的结果或到达时限。按业务需要定义排序、去重、空结果、部分失败和取消未完成分支。

## 7. Durability 与 HITL

需要跨进程恢复时，能从受支持版本的记录重建控制进度、意图、待办和已知结果。明确 checkpoint 或事件记录的提交边界，以稳定标识关联外部回执。若重放受模型、工具或注册表版本影响，复用兼容定义或报告无法恢复。恢复从待办继续，按外部 I/O 契约处理幂等、回执及补偿。

HITL 定义请求、答复和批准范围。等待期间要支持重启时，可保存待审批动作及其准确影响，暂停推进。将答复与原请求核对并记录决定，再恢复执行。若 runtime 从节点开头重放，确保审批前的副作用可隔离或安全重放。

## 8. 生命周期、并发与取消

谁关闭模型流、工具任务或其他资源取决于实际调用方式。把取消传到相应的所有者，核对调用方能否按真实状态收尾。按支持的能力检查以下行为。

- timeout 取消的是单 step、单 tool 还是整个 run；
- parent cancel 是否级联，child final 后是否 join；
- queue/capacity/backpressure 与 spawn 上限；
- stream consumer 退出时 producer 如何 drain/close；
- terminal event 在资源清理前还是后发布。

取消按实际状态报告。区分收到取消、执行停止，以及外部提交已确认还是仍待对账。

## 9. Observability 与 eval

观测字段按实际能力选择，未实现的 route、approval 或 checkpoint 不必补造；可选字段包括：run/turn/step/agent/tool/correlation IDs、输入输出 schema 版本、route/approval/terminal reason、duration、model/tool usage、token/cost、retry、checkpoint version 与 redaction 状态。内容采集默认最小化并可关闭；秘密不得进入 trace。

按实际支持和本次受影响能力选择测试；没有 durability、并发或多 Agent 时不为测试新增能力：

- unit：工具/schema、policy、state transition、merge、redaction；
- loop integration：fake/stub model + fake tools 覆盖 final、tool round-trip、invalid output 与 max-turn；支持或修改 handoff/approval 时才加入对应分支；
- side effect：边界变化时注入适用的 timeout、重复投递与响应丢失；支持恢复时加入 resume，验证不会重复提交；
- durability：引入 durable checkpoint 才测序列化、版本、暂停点恢复与不兼容迁移；
- security：未授权 tool、prompt injection、approval scope、secret leakage；
- lifecycle：stream/cancel/并发/trace 变化检查取消传播、资源关闭与脱敏，并回归受影响的其他 API；
- task eval：需要判断模型/策略/拓扑效果时固定 inputs、预算与判分，比较 task success、terminal reason、错误类型、turn、latency、token/cost、tool errors、approval/denial 和人工介入率，不只看最终文风。

带预算的多步任务在副作用准入前，按剩余时间、步骤、上下文及费用核对必需读回、检查、报告和终态，纳入先前写入留下的义务。评测分记已提交动作、未履行义务和停止原因，整题完成按实际终态判定。

## 10. 实施顺序

新建时，从一个真实输入跑到业务终点。首条路径可用固定流程中的模型节点，也可用根据反馈继续的 loop。业务要求的隔离、审批等边界纳入该路径。已有系统从受影响的调用方及契约做增量。

用实际产物和状态验证首次路径及受影响的失败。需要固定模型响应或错误时，可用 fake model 和假工具复现。为质量或成本增加机制时，保留满足业务约束的基线，对照固定任务看改善了哪些可复现错误。
