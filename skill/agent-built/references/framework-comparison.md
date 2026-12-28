# 框架对照与在线证据

> 何时读：按问题定位来源：loop §2、workflow/多 Agent §3、工具/权限/恢复 §4、生命周期/trace §5；无需通读全部框架。证据不足时参考 [Agent 研究手册](research-playbook.md) 确定问题与证据口径。本页基于 2026-09-13 的本地源码蒸馏；`repos/` 的证据链接绑定当时 commit。Codex 本地快照没有独立 Git 元数据，因此只链接官方仓库现行源码，不冒充精确快照身份。

## 1. 额外资料如何查

本技能运行不依赖本地框架克隆。遇到版本、API、provider capability、experimental 状态或实现细节会改变方案时，在线检索项目的官方文档和官方仓库；优先使用绑定 release/commit 的源码链接，并在结论旁给直达链接。若只能找到 `main`，明确它是当前在线状态，不把它当作本页旧快照。不要用博客二手总结覆盖当前源码，也不要未经授权重新下载仓库或依赖。

| 来源 | 蒸馏时身份 | 可借鉴的主轴 | 不应照搬 |
| --- | --- | --- | --- |
| Codex | 本地无独立 `.git`；读取于 2026-09-13 | 产品级 loop、step snapshot、tool 并发/审批、resume、agent tree | Rust crate/API、Guardian、rollout 细节 |
| OpenAI Agents Python | [`5250cb86053f`](https://github.com/openai/openai-agents-python/commit/5250cb86053f50abea9d30e7d06b8fc4b5b6adb1) | provider-neutral loop、typed next step、handoff、resumable approval | Responses 专属会话字段与具体类名 |
| Claude Agent SDK Python | [`be2d0dfbd9ee`](https://github.com/anthropics/claude-agent-sdk-python/commit/be2d0dfbd9ee884ff43efd44e5a3158aa09a6a34) | subprocess/control protocol、permission exposure、session resume | 把薄 SDK 误当 in-process loop |
| LangGraph | [`644815f9e5bc`](https://github.com/langchain-ai/langgraph/commit/644815f9e5bc52ad8f7a5227a456227e9c3e639b) | typed graph state、reducers、checkpoint、interrupt/replay | Pregel/channel/thread_id 成为通用接口 |
| LangChain | [`0727992d4a0d`](https://github.com/langchain-ai/langchain/commit/0727992d4a0da611502ba453fe55f4b5d7fdc719) | 标准 model↔tools loop、middleware、structured output/HITL | GraphBubbleUp 等 LangGraph 绑定实现 |
| LlamaIndex | [`a2b8ee27b20c`](https://github.com/run-llama/llama_index/commit/a2b8ee27b20c834d1963c1b93316635ae0499a5e) | typed event workflow、tool retrieval、RAG 生态 | 将外部 workflow primitives 误算为 core 自有 runtime |
| Pydantic AI | [`d016333dc53e`](https://github.com/pydantic/pydantic-ai/commit/d016333dc53e9228e7eee569f86e8dc06098dd48) | typed DI、output validation、toolset lifecycle、durable adapters | marker/capability/Temporal 注册细节 |
| Google ADK | [`a56f6e13ae38`](https://github.com/google/adk-python/commit/a56f6e13ae38296b608808c7a3b37efe4b8c862e) | Agent/Workflow node、routing、event delta、HITL | experimental 2.0 API 与旧 sequential API |
| Microsoft Agent Framework | [`27d82b1567a6`](https://github.com/microsoft/agent-framework/commit/27d82b1567a6372b54fcf892d5a7af15676c50e0) | typed executor/message/checkpoint、functional HITL、orchestration | 可选/experimental package API |
| CrewAI | [`28d868c4f4d2`](https://github.com/crewAIInc/crewAI/commit/28d868c4f4d2e9a17ce00db3444e99b7f41347bb) | role/task contract、Crew vs Flow、manager 与 event bus | persona 模板、默认 memory/cost 行为 |
| MetaGPT | [`11cdf466d042`](https://github.com/FoundationAgents/MetaGPT/commit/11cdf466d042aece04fc6cfd13b28e1a70341b1f) | SOP、watch/cause/address pub-sub、有限 ReAct | 软件公司固定角色、全局 registry |
| Semantic Kernel | [`c028a0c7dc4f`](https://github.com/microsoft/semantic-kernel/commit/c028a0c7dc4f0814cdcbaba9d998f187a41197bf) | actor/message routing、handoff allowlist、Process workflow | experimental orchestration 与 provider 特例 |

## 2. Loop ownership 与统一状态机

Codex 在产品 runtime 内持有双层循环：外层吸收 steer/mailbox，内层 turn 根据 pending input、compaction、stop hook 与 follow-up 决定继续；`TurnContext` 固定当轮 model/provider/environment/permission 视图。在线核对入口：[RegularTask](https://github.com/openai/codex/blob/main/codex-rs/core/src/tasks/regular.rs)、[TurnContext](https://github.com/openai/codex/blob/main/codex-rs/core/src/session/turn_context.rs)。因为链接指向 `main`，只用于继续调查当前实现。

OpenAI Agents Python 把模型响应归一化为 handoff、function/computer/shell、approval 等工作，再把下一步收敛为 handoff、final、run-again 或 interruption；run state 保存 current agent、turn 与 pending work，resume 不应重复模型轮。[run_steps.py](https://github.com/openai/openai-agents-python/blob/5250cb86053f50abea9d30e7d06b8fc4b5b6adb1/src/agents/run_internal/run_steps.py#L116-L200)；[run_loop.py](https://github.com/openai/openai-agents-python/blob/5250cb86053f50abea9d30e7d06b8fc4b5b6adb1/src/agents/run_internal/run_loop.py#L767-L790)；[run.py](https://github.com/openai/openai-agents-python/blob/5250cb86053f50abea9d30e7d06b8fc4b5b6adb1/src/agents/run.py#L217-L284)。

Claude Python SDK 的 `query()`/`ClaudeSDKClient` 委托 `claude` subprocess，Python 层负责参数翻译和双向 control protocol；它证明需要先确定 loop owner，而不是所有 SDK 都在应用进程内实现循环。[query.py](https://github.com/anthropics/claude-agent-sdk-python/blob/be2d0dfbd9ee884ff43efd44e5a3158aa09a6a34/src/claude_agent_sdk/query.py#L11-L42)；[subprocess_cli.py](https://github.com/anthropics/claude-agent-sdk-python/blob/be2d0dfbd9ee884ff43efd44e5a3158aa09a6a34/src/claude_agent_sdk/_internal/transport/subprocess_cli.py#L216-L245)；[internal query.py](https://github.com/anthropics/claude-agent-sdk-python/blob/be2d0dfbd9ee884ff43efd44e5a3158aa09a6a34/src/claude_agent_sdk/_internal/query.py#L78-L158)。

Pydantic AI 的内部图是 `UserPromptNode → ModelRequestNode → CallToolsNode → ModelRequestNode/End`，并分开 graph state 与 deps。[agent graph state](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/_agent_graph.py#L293-L419)；[agent graph nodes](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/_agent_graph.py#L493-L517)。LlamaIndex 则用 AgentInput/Output/ToolCall/ToolCallResult 事件完成 retry、fan-out 与 collect。[base_agent.py](https://github.com/run-llama/llama_index/blob/a2b8ee27b20c834d1963c1b93316635ae0499a5e/llama-index-core/llama_index/core/agent/workflow/base_agent.py#L520-L685)；[workflow_events.py](https://github.com/run-llama/llama_index/blob/a2b8ee27b20c834d1963c1b93316635ae0499a5e/llama-index-core/llama_index/core/agent/workflow/workflow_events.py#L24-L113)。共同结论是控制流使用有限 typed action/event。

## 3. Agent、Workflow 与多 Agent

LangGraph 的 `StateGraph` 把 node 定义为 `State → Partial<State>`，state key 可带 reducer；compile 注入 checkpointer，支持 pause/resume/replay。Pregel step 内写入下一 superstep 才可见，说明并行需要明确 merge 语义。[state.py](https://github.com/langchain-ai/langgraph/blob/644815f9e5bc52ad8f7a5227a456227e9c3e639b/libs/langgraph/langgraph/graph/state.py#L131-L153)；[compile/checkpointer](https://github.com/langchain-ai/langgraph/blob/644815f9e5bc52ad8f7a5227a456227e9c3e639b/libs/langgraph/langgraph/graph/state.py#L1177-L1214)；[pregel step](https://github.com/langchain-ai/langgraph/blob/644815f9e5bc52ad8f7a5227a456227e9c3e639b/libs/langgraph/langgraph/pregel/main.py#L2959-L2969)。

LangChain v1 的 `create_agent` 编译 model/tools conditional loop，并接入 checkpointer、store、interrupt；structured output 与 HITL 是运行协议而非文案约定。[factory.py](https://github.com/langchain-ai/langchain/blob/0727992d4a0da611502ba453fe55f4b5d7fdc719/libs/langchain_v1/langchain/agents/factory.py#L836-L936)；[structured_output.py](https://github.com/langchain-ai/langchain/blob/0727992d4a0da611502ba453fe55f4b5d7fdc719/libs/langchain_v1/langchain/agents/structured_output.py#L196-L284)；[human_in_the_loop.py](https://github.com/langchain-ai/langchain/blob/0727992d4a0da611502ba453fe55f4b5d7fdc719/libs/langchain_v1/langchain/agents/middleware/human_in_the_loop.py#L400-L458)。

ADK 的 Agent 有唯一 name、供 delegation 的 description 和 parent/sub-agent tree；graph workflow 再承担 route、retry、timeout、WAITING 与 resume。[base_agent.py](https://github.com/google/adk-python/blob/a56f6e13ae38296b608808c7a3b37efe4b8c862e/src/google/adk/agents/base_agent.py#L94-L148)；[workflow base node](https://github.com/google/adk-python/blob/a56f6e13ae38296b608808c7a3b37efe4b8c862e/src/google/adk/workflow/_base_node.py#L39-L120)；[workflow graph](https://github.com/google/adk-python/blob/a56f6e13ae38296b608808c7a3b37efe4b8c862e/src/google/adk/workflow/_graph.py#L40-L83)。

Microsoft Agent Framework 的 executor 区分内部 message 与调用方 output；checkpoint 保存 graph signature、committed state、pending request 和 lineage，handoff/group chat 另行定义允许连接、selector 与 max rounds。[executor.py](https://github.com/microsoft/agent-framework/blob/27d82b1567a6372b54fcf892d5a7af15676c50e0/python/packages/core/agent_framework/_workflows/_executor.py#L31-L73)；[checkpoint.py](https://github.com/microsoft/agent-framework/blob/27d82b1567a6372b54fcf892d5a7af15676c50e0/python/packages/core/agent_framework/_workflows/_checkpoint.py#L31-L98)；[handoff.py](https://github.com/microsoft/agent-framework/blob/27d82b1567a6372b54fcf892d5a7af15676c50e0/python/packages/orchestrations/agent_framework_orchestrations/_handoff.py#L79-L154)。

CrewAI 把 Agent persona 与 Task contract 分开，`Crew` 管 agents/tasks 与 process，`Flow` 另管 typed state、router、persistence 和 pause。[agent core.py](https://github.com/crewAIInc/crewAI/blob/28d868c4f4d2e9a17ce00db3444e99b7f41347bb/lib/crewai/src/crewai/agent/core.py#L179-L258)；[task.py](https://github.com/crewAIInc/crewAI/blob/28d868c4f4d2e9a17ce00db3444e99b7f41347bb/lib/crewai/src/crewai/task.py#L120-L236)；[flow runtime](https://github.com/crewAIInc/crewAI/blob/28d868c4f4d2e9a17ce00db3444e99b7f41347bb/lib/crewai/src/crewai/flow/runtime/__init__.py#L361-L438)。可泛化的是 role/task 需求建模与 workflow 控制分层，不是 persona 模板。

MetaGPT 的 RoleContext 分开 message buffer、memory、state/todo/watch，并为 ReAct/by-order/plan-and-act 设置有限循环；Environment 通过 cause/watch/address pub-sub 投递。[role.py](https://github.com/FoundationAgents/MetaGPT/blob/11cdf466d042aece04fc6cfd13b28e1a70341b1f/metagpt/roles/role.py#L82-L150)；[role loop](https://github.com/FoundationAgents/MetaGPT/blob/11cdf466d042aece04fc6cfd13b28e1a70341b1f/metagpt/roles/role.py#L261-L282)；[environment.py](https://github.com/FoundationAgents/MetaGPT/blob/11cdf466d042aece04fc6cfd13b28e1a70341b1f/metagpt/environment/base_env.py#L124-L210)。

Semantic Kernel 将 actor orchestration 与 Process workflow 分开：handoff 是 source→target allowlist，RoutedAgent 按 typed message/predicate 路由，ProcessBuilder 使用显式 step/event edge。[handoffs.py](https://github.com/microsoft/semantic-kernel/blob/c028a0c7dc4f0814cdcbaba9d998f187a41197bf/python/semantic_kernel/agents/orchestration/handoffs.py#L51-L123)；[routed_agent.py](https://github.com/microsoft/semantic-kernel/blob/c028a0c7dc4f0814cdcbaba9d998f187a41197bf/python/semantic_kernel/agents/runtime/core/routed_agent.py#L29-L124)；[process_builder.py](https://github.com/microsoft/semantic-kernel/blob/c028a0c7dc4f0814cdcbaba9d998f187a41197bf/python/semantic_kernel/processes/process_builder.py#L33-L148)。

## 4. Tools、权限、HITL 与 durability

Codex 冻结 step tool view、区分可并行/独占执行，并把模型建议与实际审批 reviewer 分开。在线核对入口：[tool registry](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/registry.rs)、[parallel tool execution](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/parallel.rs)、[approvals](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/approvals.rs)。

ADK transfer tool 用 JSON Schema enum 限制合法 agent names，直接支持“动态路由只在 allowlist 内”。[transfer_to_agent_tool.py](https://github.com/google/adk-python/blob/a56f6e13ae38296b608808c7a3b37efe4b8c862e/src/google/adk/tools/transfer_to_agent_tool.py#L26-L70)。Pydantic AI 的 toolset 契约覆盖唯一 ID、per-run/per-step lifecycle、instructions、发现与调用。[abstract toolset.py](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/toolsets/abstract.py#L76-L182)。

LangGraph `interrupt()` 依赖 checkpointer，resume 时节点从头重放；这要求审批之前的副作用隔离、幂等或有 intent/receipt 对账。[types.py](https://github.com/langchain-ai/langgraph/blob/644815f9e5bc52ad8f7a5227a456227e9c3e639b/libs/langgraph/langgraph/types.py#L799-L871)。Pydantic AI 用按 tool call ID 对齐的 deferred request/result handshake，并通过 Temporal/DBOS/Prefect adapter 建 durable boundary。[deferred.py](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/_deferred.py#L27-L170)；[durable base.py](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/durable_exec/_base.py#L40-L167)。

LlamaIndex 当前 core 明确依赖 `llama-index-workflows`，并把 Workflow、Context、events、RetryPolicy 等 primitives 以 shim 暴露；本地 core 没有现行 `checkpointer.py`，旧 notebook 不能证明 checkpoint runtime 仍由 core 持有。[pyproject.toml](https://github.com/run-llama/llama_index/blob/a2b8ee27b20c834d1963c1b93316635ae0499a5e/llama-index-core/pyproject.toml#L83)；[workflow shim](https://github.com/run-llama/llama_index/blob/a2b8ee27b20c834d1963c1b93316635ae0499a5e/llama-index-core/llama_index/core/workflow/workflow.py#L1)。

## 5. Lifecycle、trace 与边界

Claude control protocol 在 Result 后若仍有 background work，会继续处理 hook/MCP 控制响应；最终内容不等于资源已清理。[internal query.py](https://github.com/anthropics/claude-agent-sdk-python/blob/be2d0dfbd9ee884ff43efd44e5a3158aa09a6a34/src/claude_agent_sdk/_internal/query.py#L322-L348)。CrewAI event bus 把 replay 与真实 handler 分开，并明确 replay 不能重复副作用。[event_bus.py](https://github.com/crewAIInc/crewAI/blob/28d868c4f4d2e9a17ce00db3444e99b7f41347bb/lib/crewai/src/crewai/events/event_bus.py#L68-L104)。Pydantic AI 在 model boundary 记录 schema、outcome、token 和 cost。[instrumentation.py](https://github.com/pydantic/pydantic-ai/blob/d016333dc53e9228e7eee569f86e8dc06098dd48/pydantic_ai_slim/pydantic_ai/_instrumentation.py#L445-L539)。共同结论是 lifecycle、trace、replay 与副作用必须一起设计，而不是强制某个 exporter。

- 这些来源支持架构取舍，不证明单一“最佳框架”。
- experimental、deprecated、provider-specific 或外置 runtime 能力只用于说明边界，不承诺稳定 API。
- 选型以当前项目语言、现有依赖、部署边界、durability/HITL 需求和固定任务评测为准。
- 需要新增资料时在线查官方源并标明版本；无法确认就保留未知，不用旧快照补猜。
