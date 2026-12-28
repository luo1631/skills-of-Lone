# 盘点与可恢复处置

脚本 `scripts/workspace.py` 使用 Python 3.12+ 标准库，路径都以明确 `--root` 为界。只处理普通文件，保留空目录；目录归类、跨盘移动与最终物理删除需另用项目现有工具及准确授权，不由本脚本代办。

## 有界盘点

```powershell
python scripts/workspace.py inventory --root 'D:/project' --max-files 1500 --max-depth 6 --max-hash-bytes 4194304 --max-text-bytes 131072
```

仅 stdout JSON；不创建缓存或记录文件。扫描数量/深度有界，扫描到额度即停，结果按路径排序，跳过 `.git`；不沿 symlink/junction 进入。输出路径、类型、大小、Git 状态（无 Git 则 `not_repository`）、同 hash 候选、文件名/相对路径引用线索及截断/错误。仅对额度内普通文件计算 hash，从限额内 UTF-8 文本查字面引用；不展示正文。文本总量默认2MiB（`--max-text-total-bytes`），引用比较按每次行长累计默认8Mi字符工作量（`--max-reference-work`），达到预算报告截断。重复候选不等于可删，引用缺失不证明无依赖。大文件、压缩包、动态路径、数据库和外部引用未展开，保留判断不能只用此输出。私密目录应从本轮 root 排除，不为盘点扩大访问范围。

## 明确计划

先人工完成保留集，列当前入口、发布/验收、回退和进行中依赖。为已审查目标写一份 request JSON（相对 root；不要列根目录或通配符）：

```json
{
  "retained": [{"path": "releases", "reason": "当前发布附件及恢复材料"}],
  "items": [{"path": "cache/obsolete.bin", "reason": "输入和重建命令已验证；不含唯一证据"}]
}
```

`retained` 允许目录前缀，工具拒绝处置其后代；这只是显式保留集的辅助检查，不能自动发现所有依赖。由用户已批准的已有记录提供授权，不要求重做同范围确认。

```powershell
python scripts/workspace.py plan --root 'D:/project' --quarantine 'maintenance/quarantine' --request 'D:/review/request.json' --output 'D:/review/plan.json'
```

隔离目录必须已存在且位于 root 内；沿用项目目录，不自动新造顶层。plan 只写新的计划文件，冻结 root 身份、每个源文件的 size/mtime/device/inode/SHA256、派生目的路径和保留理由。仅支持同卷，拒绝根路径、重复/重叠候选、与隔离区/保留集重叠、已占目的、绝对/父级穿越及任何祖先或子级 reparse point。计划是建议，不是授权；审阅准确路径、理由、大小、依赖、影响和恢复方式后才进入执行。

## 执行、续跑与恢复

```powershell
python scripts/workspace.py execute --plan 'D:/review/plan.json' --receipt 'D:/review/receipt.json' --authorization-ref '本次用户已批准的准确对象与操作记录'
python scripts/workspace.py restore --plan 'D:/review/plan.json' --receipt 'D:/review/receipt.json' --authorization-ref '本次恢复授权记录'
```

`--authorization-ref` 仅记录操作者援引的授权依据，工具无法验证人类授权；它与 `execute` 参数均不能代替真实批准。不得编造“已确认”或用命令自身获得授权。

执行逐项重核父路径、root/文件身份和目的冲突，先持久化 `pending` 状态再移动，逐项更新回执。批准后内容变化只阻止相关文件，其余未变且已批准对象可继续。回执绑定 plan 内容 hash，重复执行读取同一回执续跑；已隔离对象重核隔离文件，不二次移动。中途失败与 `pending` 状态按源/目的实际身份对账，不确定或双份冲突就保留并报告，不能声称跨文件原子或断电事务保证。

Windows 使用同卷无覆盖 rename；其他平台用排他 hardlink 加 unlink，文件系统不支持时明确失败，不降级为覆盖或跨盘复制。执行期间有文件变化会再核对，但不防御恶意并发替换造成的所有 TOCTOU；该工具面向单操作者维护，暂停写入目标的其他流程，仍可保留其他文件上的工作。

恢复反向逐项核对隔离身份与原路径，不覆盖任何同名新文件；冲突项保持隔离，其他项可恢复。执行/恢复发生异常或冲突时退出 1 并保留逐项回执；参数/路径/计划错误退出 2。再运行同一命令可重试未完成项，勿手改回执将失败伪装成成功。检查回执与最终文件，报告实际隔离/恢复及未处理项；字节仍在同一卷时已释放空间为 0。

计划/回执应留在本次已有维护证据位置，不能位于候选文件或隔离 payload 内；新文件采用排他创建，不覆盖旧证据。重要依赖和计划 hash 需要通过其他手段审查，JSON 不是签名，也不提供访问权限边界。确认保留集、最终释放或归档政策仍由项目和用户决定。
