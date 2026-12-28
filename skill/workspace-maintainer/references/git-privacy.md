# Git 隐私文件追踪审查

用户要求审查私有文件是否进入 Git 时读取；普通维护不自动扫描个人记录或秘密正文。先核对指定仓库和用户给定私有路径，最小化访问范围。文件名与目录规则只形成候选：`.env`、credentials、私钥、个人记录/导出等需要审查；已定义的私有记录名 `personal-divider-current.md`、`personal-divider-decisions.md`、`study-helper-record.md` 也纳入，不泛化所有Markdown。`.env.example` 等模板不能无条件判作泄露。用户明确指定私有路径时优先纳入。

## 只读路径与状态检查

```powershell
python scripts/git_privacy.py --root 'D:/project' --private-path '.private' --private-path 'exports/report.csv'
python scripts/git_privacy.py --root 'D:/project' --private-path '.env' --history
```

Python 3.12+ 与本机 Git，无第三方依赖。必须指定实际 Git worktree 根目录；输出路径、命名规则依据、HEAD/index/暂存变化、当前 ignore 匹配来源与行号；隐藏 ignore 模式正文，不读取工作文件内容。默认最多检查 5000 个路径（`--max-paths`），按点名的确切路径、点名目录的子路径、常规候选排序，重复命中只占一个名额。超限退出 1 并返回 `partial`。`explicit_scopes` 逐项报告实际检查数、Git 元数据中的匹配总数和状态。遇到 `partial`，交付时给出该范围的覆盖数；`not_found_in_git_paths` 只说明本次 Git 元数据没有匹配。Git 命令仍需枚举仓库元数据。仓库或路径错误退出 2。路径本身也可能私密，不擅自向外分享输出。

四类必须分清：当前被 index 追踪（含 staged 新增）、已暂存的新增/修改/删除、未追踪且未 ignore 的误加入候选、未追踪且被 ignore 的文件。另以 `git check-ignore --no-index` 识别“已追踪但新匹配 ignore”：`.gitignore` **不停止已追踪文件的追踪**。状态和疑似敏感内容是不同结论，`tracked` 不能直接说已推送或公开泄露。

`--history` 只对显式 `--private-path` 检查本地 `git log --all` 可达历史中的路径出现，使用literal pathspec保护`[]`、`*`等文件名，结果可能含本地缓存的remote refs；没有网络查询，不知道实际远端发布状态。找不到路径不证明全部历史清洁（改名、不可达对象、其他副本/远端未覆盖）。不输出历史文件正文。需要更全面的密钥内容扫描时，先评估已安装的 [Gitleaks](https://github.com/gitleaks/gitleaks)，核对当前版本、扫描模式、脱敏输出与授权；本脚本只报告其可用性，不安装或执行它，不自建全套secret scanner。未运行必须写明。

## 从审查到修正

审查交付准确路径、追踪/暂存/ignore状态、命中依据、未知项及建议，保持只读。用户确认文件应私有并明确授权修正后，再按对象更新 ignore 或用 `git rm --cached -- <exact paths>` 停止当前追踪；该命令保留工作文件，但会暂存删除，先保护既有 index 与混合改动，并验证工作文件仍在。仅添加 ignore 对已追踪文件无效。

停止当前追踪不会清除旧 commit。历史清除属于独立高影响操作，需准确范围、恢复与协作者影响的明确授权；不默认 rewrite/push，也不声称运行 `rm --cached` 后秘密已从所有历史/远端消失。若内容已知泄露，凭证失效/轮换等处置由所有者决定，避免在报告复制秘密。发现敏感值时只给脱敏定位，不能把秘密正文写入日志、截图或提交说明。

本轮 fixture 使用虚构敏感标记，检查已追踪后追加ignore、已暂存私有文件、未追踪未ignore、未追踪被ignore、模板区分、指定私有路径及本地历史，并断言stdout/stderr不含文件正文。它不证明真实库无秘密或远端已清洁。

依据：[Git ignore](https://git-scm.com/docs/gitignore)、[Git ls-files](https://git-scm.com/docs/git-ls-files)、[Gitleaks](https://github.com/gitleaks/gitleaks)。主代理已核对原文；未执行上游工具。
