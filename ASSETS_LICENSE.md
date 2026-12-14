# 授权范围与资产说明

以下条款适用于 [Chrono Desktop](README.md) 仓库中对应的文件。各项许可并行适用，不能任选一种覆盖整个仓库。

## 工作台与文档

除下文单列的内容外，工作台自有代码、[启动脚本](start.cmd)、[网页界面](web/)、[README](README.md) 和 [使用指南](docs/) 采用 [Apache License 2.0](LICENSE)。[工作台预览](docs/workbench.png)和[夹具净空定位](docs/fixture-clearance.png)展示公开教学示例，作为文档的一部分提供。

## Blender 插件和脚本

以下文件使用 Blender 的 Python API，采用 [GNU GPL 第 3 版或任何后续版本](LICENSES/GPL-3.0-or-later.txt)（`GPL-3.0-or-later`）。每个文件均标有 SPDX 许可标识。

| 文件 | 功能 |
| --- | --- |
| [chrono_blender.py](scripts/chrono_blender.py) | 单文件插件，绑定、导出和导入回放 |
| [create_chrono_examples.py](scripts/create_chrono_examples.py) | 从空场景生成教学示例 |
| [export_chrono_inputs.py](scripts/export_chrono_inputs.py) | 从绑定好的场景导出模型包 |
| [check_clearance.py](scripts/check_clearance.py) | 使用 Blender 几何运算库检查净空 |
| [make_chrono_replay.py](scripts/make_chrono_replay.py) | 从工作台算例生成独立回放 |
| [verify_chrono_replay.py](scripts/verify_chrono_replay.py) | 校验回放中的中心线和结构运动 |

分发这些脚本或其修改版时，请保留许可及相关声明，随附 GPL 文本，按 GPL 的规定提供对应源码并标明修改。Blender 本体由用户另行安装。

## 教学示例

[single](examples/single/)、[triple](examples/triple/)、[twin](examples/twin/) 和 [slider](examples/slider/) 四个目录内的 `model.json`、`kinematics.npz`、`rigid_meshes.npz`、`fixture_meshes.npz` 采用 [知识共享署名 4.0 国际许可协议](LICENSES/CC-BY-4.0.txt)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）。可按该协议分享、修改并用于商业用途。请保留合理署名、来源与许可链接，注明所作修改及已有的修改记录。

引用示例时可使用以下格式，并按实际情况调整示例名称和修改说明。

> 「三活动段 · 折叠支架」，[Chrono Desktop 项目贡献者](https://github.com/liweilong1332/chronodesktop)，[原始示例](https://github.com/liweilong1332/chronodesktop/tree/main/examples/triple)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。本次修改了夹点位置和线长。

## 工程模型与仿真结果

上述示例授权仅覆盖列明的教学文件。实际工程的 `.blend` 文件、几何网格、运动轨迹、求解输入、回放、截图、报告及其他结果由相应权利人保留权利。本仓库不对这些工程资产授予许可。使用工作台处理自己的数据不会自动更改其许可。若输入包含他人作品或改编自教学示例，仍须遵守相关许可和约定。

## 第三方软件

[网页依赖](web/vendor/) 及另行安装的 Project Chrono、Python、NumPy、Blender 等软件沿用各自上游的许可。来源、原文和分发说明见[第三方许可声明](THIRD_PARTY_NOTICES.md)。
