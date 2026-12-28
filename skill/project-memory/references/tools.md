# 已选工具的适配边界

默认查现有文件和报告。下列为 2026-11-05 核对的版本经验。使用时先核本项目的版本、配置、覆盖和副作用。安装、刷新索引、下载和调用服务分别按授权处理。

## Graphify

图用于找位置。核输入版本、排除项、输出根和缓存。没有路径可能是文档未纳入或目标未解析。核同名文件与标题、页内锚点、Windows 路径及悬空引用，JSON 回到原文件和字段。推断边不能证明决定已落实。

[0.9.92 的 Markdown 提取器](https://github.com/Graphify-Labs/graphify/blob/v0.9.92/graphify/extractors/markdown.py)读取标题和链接等结构，普通 code-only 或禁用后端的流程可能跳过文档。查询也可能更新时间戳。文档试验隔离输出，核实原件和既有图不变。冻结样本只验证结构，未测检索收益。

## Basic Memory

[v1.0.0 的同步配置](https://github.com/basicmachines-co/basic-memory/blob/v1.0.0/src/basic_memory/config_models.py)可能改写 frontmatter 或 permalink，[语义搜索](https://github.com/basicmachines-co/basic-memory/blob/v1.0.0/docs/semantic-search.md)可能下载模型。先查[读](https://github.com/basicmachines-co/basic-memory/blob/v1.0.0/src/basic_memory/mcp/tools/read.py)与[写](https://github.com/basicmachines-co/basic-memory/blob/v1.0.0/src/basic_memory/mcp/tools/write.py)对项目、路径和校验值的处理。可读文件未必已结构化索引。

试用时只取获准字段生成隔离副本，保留原路径、内容身份和失效标记，避免复制私密正文或维护两份事实。按相同接手问题验证中文检索、更新、撤回、原件回查和离线边界。核对源文件未变。失效时沿原有文件入口继续。
