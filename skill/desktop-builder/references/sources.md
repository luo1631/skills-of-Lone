# 经验依据与迁移边界

查询日期：2026-10-04。本技能总结了一个桌面项目的成功经验和失败案例。这些经验能否迁移到其他项目、原项目的产品体验是否出色，仍需分别验证。

## 项目经验

以下案例来自同一个桌面项目，原始对话和本机工程记录未收录。

- 编辑与保存：关窗期间输入、富文本 schema 不一致、请求身份冲突、跨视图语义与共享规则收敛等实际案例。
- v0.5 契约及返工：表单化呈现、重复导航、差异显示生命周期、旧测试包与日常入口混淆。
- 实际包测试入口：运行对象、profile、packaged 身份检查及失败清理；它是实现例子，不要求复制其目录、环境变量或版本。
- 可靠性方案有历史验证证据，体验仍有用户负反馈；不把测试数量当作设计成功。L1/L2/L3、特定保留条数、小说领域模型与个人硬件不进入通用硬规则。

## 社区与官方一手资料

- [Ink & Switch：Local-first software](https://www.inkandswitch.com/essay/local-first/)强调本地数据主权、离线可用与长期访问。借此检查用户资产与网络依赖；它不要求单机工具现在就实现 CRDT 或多人同步。
- [VS Code：Working Copies](https://github.com/microsoft/vscode/wiki/Working-Copies)将工作副本的身份、dirty、save、backup 与生命周期建成契约。借鉴职责分离，不照搬其 DI、Extension Host 或完整服务树。
- [VS Code：Views UX](https://code.visualstudio.com/api/ux-guidelines/views)提醒减少重复功能与动作噪声、使用可识别图标。这里迁移信息职责原则；其扩展视图数量/结构规则不成为其他产品的固定布局。
- [Electron Security](https://www.electronjs.org/docs/latest/tutorial/security)用于具体进程隔离与 IPC 边界，实施时核对项目实际 Electron 版本。
- [Electron Automated Testing](https://www.electronjs.org/docs/latest/tutorial/automated-testing)提供 Playwright/WDIO 等集成方法；实际交付仍需验证用户将运行的包，不能止于教程里的开发模式。

以上支持的是特定方法，不是质量背书。新增框架或平台先确认其运行、输入、存储与发行机制，再决定哪些经验可迁移。

## 2026-10-26 补充参考

- [LobeHub desktop SKILL（固定版本）](https://github.com/lobehub/lobehub/blob/1649c38b25a1e7eb6b63e71559ac120e4c49b15c/.agents/skills/desktop/SKILL.md)：借鉴注册、暴露与消费者的完整功能链；本技能独立表述检查方法，不复制 controller 示例、目录或类型体系。仓库当日 83,499 Stars；[许可](https://github.com/lobehub/lobehub/blob/1649c38b25a1e7eb6b63e71559ac120e4c49b15c/LICENSE)为 LobeHub Community License，不将其写作标准 Apache-2.0。
- [OpenHands desktop-electron SKILL（固定版本）](https://github.com/OpenHands/OpenHands/blob/d1baed36caf4cb4d541b6e46278807a6ecc4a010/.agents/skills/desktop-electron/SKILL.md)及其[guide](https://github.com/OpenHands/OpenHands/blob/d1baed36caf4cb4d541b6e46278807a6ecc4a010/.agents/skills/desktop-electron/references/guide.md)：借鉴独立 ready 信号、运行依赖闭包与仓库外测试；不移植固定等待、HTTP 状态、依赖名单、下载及剥离实现。仓库当日 91,885 Stars，[MIT 许可](https://github.com/OpenHands/OpenHands/blob/d1baed36caf4cb4d541b6e46278807a6ecc4a010/LICENSE)。

Stars 仅满足本轮参考准入，不代表效果。上述方法进入 Electron 按需参考，主文保持；未运行上游代码或证明本地工程收益。
