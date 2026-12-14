# 第三方许可声明

[Chrono Desktop 线缆仿真工作台](README.md) 使用下列第三方软件。各项许可仅适用于对应组件。工作台代码、Blender 插件、文档和示例数据的许可见[授权范围与资产说明](ASSETS_LICENSE.md)。

## Project Chrono 与 PyChrono

工作台通过 PyChrono 使用 [Project Chrono](https://projectchrono.org/) 的动力学、有限元和可选的 VSG 可视化功能。Chrono 和 PyChrono 由用户另行安装，仓库未附带其源码或二进制运行库。

本项目验证过的 Windows x64 构建标注为 11.0.0，对应[上游提交 `71c44269`](https://github.com/projectchrono/chrono/commit/71c4426932c69a14f7d3995574a9686959b468b3)。该构建采用三条款 BSD 许可（BSD-3-Clause）。以下为该提交的 [LICENSE 原文](https://github.com/projectchrono/chrono/blob/71c4426932c69a14f7d3995574a9686959b468b3/LICENSE)。

```text
Copyright (c) 2016, Project Chrono Development Team
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

 - Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
 - Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
 - Neither the name of the nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## 随仓库分发的网页组件

### Three.js 与 OrbitControls

网页三维视图使用 [Three.js `0.160.1`（r160 系列）](https://www.npmjs.com/package/three/v/0.160.1)。[网页组件目录](web/vendor/) 中的 `three.module.min.js` 与该版本发布包一致。`OrbitControls.js` 的模块导入路径由 `three` 改为 `./three.module.min.js`，以便离线加载。

[上游 MIT 许可](https://github.com/mrdoob/three.js/blob/02d4c5aa091ea8b6137db5bf1ad38819308246e3/LICENSE)同时保存在 [THREE-LICENSE.txt](web/vendor/THREE-LICENSE.txt)。

```text
The MIT License

Copyright © 2010-2023 three.js authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

### Mapbox Earcut

随附的 `three.module.min.js` 包含 [Three.js 移植的多边形三角剖分代码](https://github.com/mrdoob/three.js/blob/02d4c5aa091ea8b6137db5bf1ad38819308246e3/src/extras/Earcut.js)，源自 [Mapbox Earcut 2.2.4](https://github.com/mapbox/earcut/tree/v2.2.4)。以下为其 [ISC 许可原文](https://github.com/mapbox/earcut/blob/v2.2.4/LICENSE)。

```text
ISC License

Copyright (c) 2016, Mapbox

Permission to use, copy, modify, and/or distribute this software for any purpose
with or without fee is hereby granted, provided that the above copyright notice
and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS
OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER
TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.
```

## 其他另行安装的依赖

以下软件未随仓库分发。版本号对应 [Windows 安装说明](README.md#windows-上运行) 中的配置。安装包内其他组件的许可见各自随附文件。

| 组件 | 用途 | 许可与来源 |
| --- | --- | --- |
| CPython 3.12.10 | Python 脚本运行环境 | [PSF License Version 2 及随附声明](https://github.com/python/cpython/blob/v3.12.10/LICENSE) |
| NumPy 2.4.6 | 数值运算与 NPZ 数据读写 | [主许可 BSD-3-Clause](https://github.com/numpy/numpy/blob/v2.4.6/LICENSE.txt)，二进制包另含其他组件的许可 |
| Blender 5.3 | 通过 `bpy` 和 `mathutils` 导出模型、检查净空、制作回放 | [Blender 许可说明](https://www.blender.org/about/license/)（Blender 整体采用 GPL-3.0-or-later） |

## 再分发注意事项

- 单独分发网页文件时，请随附 Three.js 和 OrbitControls 的 MIT 声明以及 Mapbox Earcut 的 ISC 声明。可将本文件与网页组件一起提供。
- 若将 Chrono 或 PyChrono 打入安装包，请按实际分发版本保留版权声明、许可条件及免责声明。分发源码时在源码中保留，分发二进制文件时在随附文档或其他材料中提供。未经事先书面许可，请勿使用上游项目或贡献者的名称为衍生产品背书或推广。
- 若一并分发 Python、NumPy、Blender 或其他运行库，请按实际安装包核对所含组件的许可及分发要求。
