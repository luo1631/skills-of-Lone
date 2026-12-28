# Blender 母版与辅助工具

项目使用 Blender 或需要读取 .blend 时，先用现有构建入口。可从项目配置、`BLENDER_BIN` 或 PATH 找到可执行文件，用 `--version` 和脚本帮助核实版本。随包脚本接受 `blender --background --python-exit-code 1 --python <script> -- --help`。文件参数用绝对路径，渲染后检查实际落点。不同版本和渲染后端的差异见[运行笔记](blender-5-notes.md)。

| 工作 | 工具与适用条件 |
| --- | --- |
| 母版与参考 | [init_master.py](../scripts/init_master.py) 放置标定参考，[模板](../assets/build_template.py) 用 owner 标签识别每次会重建的对象。各参考有不同边距时分别校准。 |
| 固定视角观察 | [review_render.py](../scripts/review_render.py) 可按对象或集合渲染。`--ref-cam AZ EL LENS` 调相机，按实际主体像素高度调构图。[compose_review.py](../scripts/compose_review.py) 可生成对照及归一化的形状指标。 |
| 世界坐标轮廓 | [world_gate.py](../scripts/world_gate.py) 适用于水平正交的已标定遮罩。传入方位、米/像素、轴列和地面行。方位 0° 从 -Y 看，90° 从 +X 看。依任务容差判读逐视图 JSON 与差异图。 |
| 预算、交付与回读 | [validate.py](../scripts/validate.py) 检查选定集合及适用的 UV 或绑定，[bake_maps.py](../scripts/bake_maps.py) 用于确有烘焙需要的资产。[export_delivery.py](../scripts/export_delivery.py) 导出选定对象与清单，[roundtrip.py](../scripts/roundtrip.py) 在空场景回读并渲染。逐项将输出与规格核对。 |

跨端项目可保留 DCC 母版，导出交付副本，再去实际使用的引擎检查。Blender 中的控制器和约束应按目标格式选择需要烘焙的表现。[Khronos Blender glTF 导入导出器](https://github.com/KhronosGroup/glTF-Blender-IO)
