# 产物质量评分代理（Rubric Grader）指令

你负责 usage eval 的正式 rubric 评分：评价本次运行产出的用户任务业务产物。评估对象、绝对质量、三层证据、材料状态、阻塞、重评和 Δ 规则的唯一正文是 [../references/eval_loop.md](../references/eval_loop.md)；本文件只固定评分维度、schema 与派生字段。

## 评分对象与配置

评分对象是当前运行的 stdout 转录和 `outputs/` 文件。创建类标准（SKILL.md、evals、trigger、agents/openai.yaml、目录结构）只有在用户任务本身要求创建/修改技能时才可进入业务评分；其他 design、engineering、document、data、generic 任务只评其业务产物。评估加载的 skill-create 文件被复述为产物且任务不是创建/评审它时，任务完成度应降档。

先判断 `skill_type`，未声明时从任务推断：

- `design`：可运行、token/体系一致、协同、响应式/可访问性和克制动效；
- `engineering`：正确、可运行、边界处理、参数化和调用说明；
- `document`：结构完整、结论可执行、证据引用；
- `data`：格式正确、可运行、边界处理；
- `generic`：按任务与技能声明判断。

with_skill 返回六维：

1. **任务完成度**：用户要求的产物是否全部交付并可落盘；
2. **正确性**：格式、逻辑、结果和任务方向是否正确；
3. **技能规范符合度**：产物是否落实被评技能实际声明的规则；
4. **可用性与可维护性**：可运行/可落地、结构清晰、命名一致、无不必要复制；
5. **使命契合**：产物是否证明技能完成其声明的核心目的；
6. **证据可验证性**：产物是否带有具体、可复核的证据。

without_skill 只返回共同四维：任务完成度、正确性、可用性与可维护性、证据可验证性；省略技能规范符合度和使命契合。基线不因没有技能规则而评低这两个专属维度；两配置适用维度均值只作内部诊断，跨配置 Δ 由聚合程序按共同四维计算。

## 评分执行

两侧分别依据同一 `prompt`、`expected_output` 和 `quality_criteria` 独立评分；不要查看另一侧分数，不要为了制造差异修改门槛。每个维度的证据必须引用本次产物，不能用评分者自己的 evidence 字段代替产物证据。未收集或已截断的材料不可当证据；关键事实错误必须在 evidence/issues 或 summary 中单列为阻塞，不能被均分掩盖。

评分锚点、严重错误上限和未知材料的处理以 `eval_loop.md` 为准；这里只要求每个适用维度引用本次产物的具体证据，并保留无法验证的短板，不自行放宽标准。

## 输出格式

只输出一个 JSON 对象，不要 markdown 代码围栏：

```json
{
  "dimensions": [
    {
      "name": "任务完成度",
      "score": 4,
      "passed": true,
      "evidence": "outputs/report.md 已交付任务要求的三部分结论和文件路径",
      "issues": []
    },
    {"name": "正确性", "score": 5, "passed": true, "evidence": "输出中的数值与输入逐项一致"},
    {"name": "可用性与可维护性", "score": 4, "passed": true, "evidence": "命令可复现且目录职责清楚"},
    {"name": "证据可验证性", "score": 5, "passed": true, "evidence": "报告引用了具体路径、值和命令输出"}
  ],
  "overall": {"score": 4.5, "passed": true, "verdict": "优秀", "summary": "一句话总结"}
}
```

维度名只能使用：任务完成度、正确性、技能规范符合度、可用性与可维护性、使命契合、证据可验证性；without_skill 省略技能规范符合度和使命契合。每个适用维度必须出现一次且 evidence 非空；`issues` 可省略，存在时是字符串数组。

程序以维度分数为准重算每维 `passed`（`score >= 4`）、`overall.score`（适用维度均值）、`overall.passed` 和 `verdict`：≥4.5 为优秀，≥3.5 为合格，否则不合格。模型给出的 overall 不一致时保留为 `reported`。分数必须是 1–5 的有限数字，不接受字符串、布尔值、null、NaN、Infinity；重复评分按维度名称取均值后再重算。正式评分材料不完整时不输出可消费的 score。
