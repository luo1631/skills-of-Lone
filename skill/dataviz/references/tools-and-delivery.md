# 工具能力与交付

已有栈满足所需能力就复用。选型时找会改变选择的约束，如目标文件、数据规模或从框选到原值的操作。查项目依赖、包装组件、实际宿主和导出入口，按所用版本查询官方资料，并用相关样本验证。能力不足时说明具体缺口及对交付的影响。

| 影响选型的需求 | 能力、代价与查证入口 |
| --- | --- |
| 报告、印刷或可重复生成的静态图 | 核对目标格式的输出后端。复合统计图还要确认函数是接收现有 Axes 还是管理整张 Figure，核对统计变换。[Matplotlib 输出后端](https://matplotlib.org/stable/users/explain/figure/backends.html) · [Seaborn 函数分类](https://seaborn.pydata.org/tutorial/function_overview.html) |
| 常见 Web 图表和联动 | ECharts 可用 `dataset` 绑定字段，事件和动作连接选择与缩放。核对当前组件的字段映射与事件载荷。[Dataset](https://echarts.apache.org/handbook/en/concepts/dataset/) · [事件与动作](https://echarts.apache.org/handbook/en/concepts/event/) |
| 声明式探索 | 对照筛选范围、联动、可扩展性及导出，评估 Vega-Lite 点选和框选参数或 Observable Plot 的图元和变换。[Vega-Lite 选择参数](https://vega.github.io/vega-lite/docs/selection.html) · [Observable Plot](https://observablehq.github.io/plot/why-plot) |
| 已有 Plotly 图需静态输出 | 交互预览和导出有各自的运行条件。核对 Kaleido 和浏览器依赖，含 WebGL 图层时检查矢量文件是否混入栅格。[Plotly 静态导出](https://plotly.com/python/static-image-export/) |
| 高层库覆盖不了的定制编码 | 可复用 D3 的尺度、形状或选择等模块，按实际缺口衡量定制与维护成本。[D3 能力](https://d3js.org/what-is-d3) |

简单拓扑可用 Mermaid 或 SVG，复杂布局可评估 Graphviz、ELK 或已有图库。空间数据需要相机与投影时用 Three.js 等成熟库。按图元量、设备、更新、交互和导出评估 SVG、Canvas 或 WebGL，测量目标场景的数据处理、绘制和交互开销。[ECharts 渲染器说明](https://echarts.apache.org/handbook/en/best-practices/canvas-vs-svg/)

## 宿主与联动

沿用包装组件契约，明确数据、筛选、选择与实例归属。联动共享稳定 ID 或范围，定义筛选、高亮与清除语义。排序后仍用实体身份，图、摘要及明细对应同一状态，注意事件回环与迟到响应。

容器有可用尺寸时初始化，正常数据更新走现有接口，保留仍有效的选择或视口。隐藏后恢复时处理尺寸变化，实例失效时重建，卸载时清理监听和实例。DOM 的所有权交给单一一方。用受影响的操作路径检验状态与原值一致性。以下是 ECharts 本体的参考，包装器能力以宿主为准。[容器和尺寸](https://echarts.apache.org/handbook/en/concepts/chart-size/) · [动态更新](https://echarts.apache.org/handbook/en/how-to/data/dynamic-data/)
