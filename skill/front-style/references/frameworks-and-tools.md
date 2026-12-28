# 用工具落实体验

锁文件确认实际版本，查看目标组件、真实 import、共享消费者和预览入口。新项目根据交付介质、交互难点与维护成本选栈。先说出现有能力在哪个操作上不足，按该版本的官方文档、源码或类型核实 API、限制及清理条件。无需为已能完成的任务换框架。

| 当前症状 | 优先核对 |
| --- | --- |
| 切换或排序后输入丢失 | 稳定身份、组件是否重建、状态所有者和寿命。Vue 可查 [KeepAlive](https://vuejs.org/guide/built-ins/keep-alive.html) 的激活与停用，缓存不等同于持久化 |
| 浮层裁切或关掉后焦点丢失 | 原生控件、项目已有原语及其关闭与焦点约定。Vue [Teleport](https://vuejs.org/guide/built-ins/teleport.html) 改变位置，仍要核对焦点、滚动和关闭后返回 |
| 动画中断后闪回 | 简单反馈先看 CSS，复杂时序检查现有库或 [Web Animations API](https://developer.mozilla.org/en-US/docs/Web/API/Web_Animations_API/Using_the_Web_Animations_API) 的接续、取消和结束条件。列表重排可看 [TransitionGroup](https://vuejs.org/guide/built-ins/transition-group.html) |
| 长列表、图表、画布或空间场景卡顿 | 对齐设备、数据量、画质、冷暖启动与路径，区分网络、布局、绘制和脚本开销。缩小更新区域，检查重复注册、隐藏恢复与卸载，再评估虚拟化或更换渲染器 |
| 成品组件难适配 | 对照真实文本、主题、可访问行为和覆盖成本。行为复杂而外观独特时评估无样式原语。共享改动要看相邻页面 |

在实际项目里完成最不确定的一段操作，观察关键状态、真实命中、时序和退出后资源。涉及图表核对字段、选择和显示范围。记录验证条件，单个函数用时不能代表整页手感。依赖下载、安装和环境改变按用户约定办理。
