# 技能目录

[仓库首页](../README.md) · [AI 协作手册](../AGENT.md) · [机器可读索引](index.json)

## 项目协作与代码维护

- [project-workbench](project-workbench/SKILL.md)　为长期项目设计、创建或改进人和 AI 共用的协作工作台。按项目特点展示全貌与变化，传递人的决定，支持 AI 接手、自查和反馈。也用于解决工作台记录膨胀、过期信息误导和提醒失效，涵盖非软件项目。
- [project-memory](project-memory/SKILL.md)　恢复项目上下文，提炼和更新长期项目记忆。跨会话接手、环境切换或决定变更时，核对哪些约束、测试结论和失败经验仍适用，修正过期交接。
- [project-investigator](project-investigator/SKILL.md)　调查已有代码库，追踪生效分支与下游影响，评审架构。也用于实施大项目的跨模块重构，安排迁移、验证中间状态和回退，接续未完成的切换。
- [fuck-code](fuck-code/SKILL.md)　体检代码健康与膨胀，分析大项目架构、返工和隐性耦合，指导持续重构与复评。区分紧急故障和长期治理。可单查测试漏报、误拦、文档过期，或将 SHIT.md 压缩为项目指导规则。
- [workspace-maintainer](workspace-maintainer/SKILL.md)　整理工作区、合并重复文档、修正误导入口，核查缓存与历史的保留和恢复。也适合 Git 选择性提交及私有文件追踪审查。

## 设计与开发

- [agent-built](agent-built/SKILL.md)　研究、设计或修复由模型决策的 Agent 系统。涉及工具调用、上下文与记忆、多智能体编排、审批、恢复、取消和评测，也适合比较这些机制与框架。
- [desktop-builder](desktop-builder/SKILL.md)　构建和排查桌面应用的作品打开、编辑、保存、重开与安装包行为。涉及原生输入、会话和进程边界、数据恢复及交付验证，尤其适合 Electron。
- [front-style](front-style/SKILL.md)　设计、实现或评审网页与桌面 Web UI 的信息层级、视觉和交互。处理从零设计、定稿落地、响应式布局、组件反馈、动效，以及 3D 网页的导航与操作。
- [art-direction](art-direction/SKILL.md)　创作、改写或评审文学、品牌、系列视觉与交互作品的艺术方向。处理叙事视角、情绪、封面、视觉识别、场景和跨媒介表达。
- [dataviz](dataviz/SKILL.md)　设计、实现或评审数据图表、仪表盘、拓扑与机制示意。处理指标趋势、分布、模型结构、张量和空间数据，排查误导性比较、选择联动与导出失真。
- [3d-builder](3d-builder/SKILL.md)　构建、精修或验收可交付的 3D 模型与场景资产。按尺寸、参考或现有母版选择参数化建模、重建或绑定修复，在网页、引擎或制造端验证比例、连接和动作。

## 技能开发与评测

- [skill-search](skill-search/SKILL.md)　为未定方案寻找和比较技能、工具或社区实现。按任务缺口查本地与上游能力，判断能否复用、是否值得引入，给出选型依据。已选工具的参数查询沿原任务处理。
- [skill-create](skill-create/SKILL.md)　创建、评审或改进 Agent Skill，修正漏触发、误触发和技能间的职责重叠。设计 SKILL.md、适配提示、资源和反例，提炼可复用的方法与反馈。
- [skill-test](skill-test/SKILL.md)　比较有无 Skill 的交付差异，查盲评证据、收益与退化，按原条件复测。支持从技能目录接入单题或 A–E 题组，区分技能改动与输入、裁判变化的影响。
- [skill-manage](skill-manage/SKILL.md)　管理技能安装、版本与发布，启动或续跑指定执行器的评测和评分。查源码与运行版漂移，处理引入、打包、移除恢复、审查轨迹、发布回执和历史清理。

## 学习与个人规划

- [study-helper](study-helper/SKILL.md)　围绕学习疑问讲解原理、推导或材料，诊断误解并反馈练习。适合一次概念追问、迁移应用、学习规划或阶段回顾。排错请求以修复和验证为主。
- [personal-divider](personal-divider/SKILL.md)　权衡跨项目或个人目标、排期与现实约束，复盘重要决定。也用于查看、更正或移除这些决定依赖的长期个人背景。
