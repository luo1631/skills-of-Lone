# 来源与演进

`3d-builder` 是个人库维护的通用 3D 资产技能。参考图标定、Blender 母版、材质烘焙和导出工具沿用了 Majid Manzarpour 的 `blender-image-to-3d` 及个人库此前的改进。随包保留原作者版权与 MIT 条款。[上游固定版本](https://github.com/majidmanzarpour/blender-game-skills/tree/f0ef29385a03de139957e6f700b801cdc00b7e29/skills/blender-image-to-3d) · [许可](../LICENSE)

2026-11-02 从已有项目副本纳入个人库。2026-11-18 增加只读评估、局部精修和标定多视图的制作回归。2026-11-22 更名并重写，增加按交付用途选择建模表示、网页程序化几何、生成网格与实测重建的路径，以及跨端交付的验证办法。固定版本的 Blender 脚本、模板和来源说明仍可单独使用。

源码的 `evals/curated-regressions.json` 保留早期五道测试的原题与材料路径；缺少参考图片的上游示例在 `evals/upstream-examples.json` 保留原始归属。两者均为源码资料。[当前路线依据](routes-and-portability.md)
