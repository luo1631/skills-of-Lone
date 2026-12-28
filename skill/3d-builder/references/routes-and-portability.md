# 选型证据与可移植交付

## 在网页中建模

可编辑的 Web 资产通常由构建函数接收尺寸和项目的 Three.js 实例，返回独立的模型根。把网格放在承担旋转或挂接的父节点下。用几何尺寸与局部位置表达厚度和连接关系，先用相邻部件的世界坐标核对接触，再在实际相机下看比例。适合沿路径成形的截面可用 `ExtrudeGeometry`，其他引擎同样可用其原生几何接口。[Three.js 拉伸几何](https://threejs.org/docs/pages/ExtrudeGeometry.html)

若网页本身就是接收端，保留可调用的参数或交互。若要另交 GLB，浏览器可以同时承担制作与导出。下例适用于项目已安装 Three.js，`modelRoot` 是整理过的交付根，`clips` 是实际要分发的标准动画片段，静态模型可传空数组。

```js
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

export async function makeGlb(modelRoot, clips = [], { includeHidden = false } = {}) {
  const bytes = await new GLTFExporter().parseAsync(modelRoot, {
    binary: true,
    animations: clips,
    onlyVisible: !includeHidden,
  });
  return new Blob([bytes], { type: 'model/gltf-binary' });
}

// 在接收页传入刚保存、重新选取的 File。
export async function openSavedGlb(file) {
  return new GLTFLoader().parseAsync(await file.arrayBuffer(), '');
}
```

Three.js 默认只导出可见节点。模型外观可能完全正确，下游用来挂接的隐藏空节点却已经丢失。若交付根里只含应分发的节点，可传 `{ includeHidden: true }`。若隐藏的辅助网格与必需挂点混放，先在交付副本中选出所需层级，再保留指定挂点。回载后按名称查找节点，用世界位置或实际挂接验证；同查辅助物是否混入。运行时的隐藏状态还要按接收端的显示约定复核。[Three.js 导出选项](https://threejs.org/docs/pages/GLTFExporter.html)

页面的逐帧回调、DOM 标签、自定义着色器和后处理依赖应用环境。便携资产要保留的效果，可转为受支持的变换轨道、网格、PBR 材质或纹理。按加载器实际支持的压缩扩展配好解码器，离线交付时从干净环境检查对外资源请求。glTF 的线性单位为米、Y 向上，源端和目标端可能各自做轴转换，直接核对导入后的世界方向。独立加载的几何与动画可用文件检查；可见度、光照、性能仍需在相应显示入口实测。[Three.js 导出器](https://threejs.org/docs/pages/GLTFExporter.html) · [Three.js 加载器](https://threejs.org/docs/pages/GLTFLoader.html) · [Khronos glTF 2.0 规范](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html)

## 从照片得到候选或量测依据

图生 3D 模型可以提供形状、贴图与材质起点。TRELLIS.2 提供图像到带材质三维资产的本地推理实现；Meshy 提供从图像异步生成并下载模型的服务。选用前按本次条件核对算力、模型和输入的许可、素材是否允许上传、预计费用及输出是否能继续编辑。候选绕物查看后，根据用途检查未见面、孔洞、表面光照残留、纹理与网格预算，再决定精修或重做。[TRELLIS.2 项目](https://github.com/microsoft/TRELLIS.2) · [Meshy 图生 3D 接口](https://docs.meshy.ai/en/api/image-to-3d)

多角度实拍可通过对应特征和相机位姿重建表面。遮挡、重叠不足和无纹理等都会影响结果。需要实物尺寸时引入可靠的尺度依据，另留有独立实测的特征检验误差，关键部位缺证时补拍或改用适合的扫描设备。设计件则可把尺寸、约束和布尔关系作为可编辑实体的源。[COLMAP 重建教程](https://colmap.github.io/tutorial.html) · [CadQuery 介绍](https://cadquery.readthedocs.io/en/latest/intro.html)

## 怎样解读 AI 建模评测

2026-11-22 查阅。Rapidata 让模型从短文本写 Three.js，比较成品的人类偏好。3DCodeBench 让模型写 Blender Python，评估可执行性与二维、三维相似度等。两者各自固定了工具。网页也可以用 GLTFLoader 展示来自 DCC 或生成服务的网格；追溯制作路线时查构建源码、生成记录与中间资产。以上材料没有给出各工具在 AI 建模市场的份额。[Rapidata 方法](https://www.benchmark.ai/text-to-3d-code/methodology) · [3DCodeBench 论文](https://arxiv.org/abs/2606.01057) · [作者代码](https://github.com/gaoypeng/3dcodebench)

如果看重可编辑和可装配，Procedura 的作者在规则装配与硬表面任务上，比较了有具名部件和装配约束的程序与多种生成方法。要判断自己的任务能否获益，可固定同一输入和交付条件，在接收端改一次尺寸或接一次部件，记录形体误差与返工。论文所测的任务和指标限定了结论的适用范围。[Procedura 论文](https://arxiv.org/abs/2608.26238)
