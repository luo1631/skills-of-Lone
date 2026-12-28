# 选择性 Git 收尾

只有请求包含 Git 收尾/提交才进入；纯文档或文件维护不自动提交。使用当前安装的 Git CLI，先核对仓库和项目提交约定，复杂历史调查交给 project-investigator。以下命令是需要填入准确路径的操作示意，不从本文提取后批量执行。

1. 用 `git status --short`、`git diff -- <path>`、`git diff --cached -- <path>` 核对本次修改与已有暂存。记录无关暂存文件/patch 身份，检查 submodule 和嵌套仓库，不能跨仓库收尾。
2. 以已授权对象的实际 diff 决定暂存集合；用 `git add -- <exact paths>` 或经审查的 patch，不用 `git add .` / `-A`。同文件混有无关或部分暂存改动时，避免整文件 add；使用项目既有的精确 patch 流程，无法可靠分离则把该文件留待处理，继续独立部分，不 reset/unstage 用户 index。
3. 跑覆盖本次行为的项目必需检查，检查 `git diff --cached` 与预期一致。既有暂存不属于本次提交时，普通 `git commit` 会将它们一并提交；简单、互不混合的独立文件可用已核实支持的 `git commit --only -- <exact paths>`。`--only` 读取所选路径当前工作树，不能用来提交同文件中仅一部分预期内容；需部分暂存时使用独立临时 index/项目既有工具并保护原 index，或说明无法安全分离，不能擅自挪走用户暂存。隔离 index 推进 HEAD 后，原 index 条目即使未变，也可能反向暂存刚提交的改动。先在隔离副本核对新 HEAD 下的实际暂存差异，确认只保留用户原有暂存改动，并核对工作树和无关 index 条目。需要协调时仅按已核对结果更新目标路径的条目；不能保全用户改动、出现并发变化或缺对应授权时停止。
4. 提交前核对上述差异、message、hook 的实际影响与授权；任务已明确授权本地提交可继续，不把普通 commit 扩为 push/PR/history rewrite。不跳过失败 hook 来制造成功。
5. 提交后读取 commit ID 和 `git show --stat --oneline HEAD` / 具体内容，确认只含授权范围。再次检查 status 和原无关暂存 patch；hook 改动、未提交部分及失败如实报告，不以提交命令退出 0 代替内容验收。

固定临时 Git fixture 验证独立文件 `commit --only` 时无关暂存保持；这不覆盖同文件混合 hunk、各种 hooks、submodule 或并行 Git writer。实际项目出现这些情况时按上述边界选入口，不把 fixture 成功推广为所有提交安全。
