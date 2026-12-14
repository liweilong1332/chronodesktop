# Chrono Desktop · 线缆仿真工作台

在 Blender 中定义机构运动、线缆、夹点、结构和夹具，用开源多体动力学引擎 [Project Chrono](https://projectchrono.org/) 求解柔性线缆，在本机网页中查看三维姿态、截面载荷、接触力和干涉。换装配时可保留原有物体名。工作台按模型清单中的 ID 和连接关系生成参数、批量扫描、曲线和分析报告，无需修改 Python 代码。

一个模型可以包含多根独立走线，每根线可有不同的外径、材料及分段方式。活动段可分别求解，也可在同一动力学系统中计算线间接触。固定段跟随输入运动。

[安装](#windows-上运行) · [第一次试算](#第一次试算) · [接入自己的模型](#换成自己的装配) · [文档与目录](#文档与目录) · [许可](#许可)

![折叠支架示例的模型树、三维走线、夹点和线缆材料设置](docs/workbench.png)

## 求解引擎与工作台

本工作台是基于 [Project Chrono](https://github.com/projectchrono/chrono) 独立开发的应用，与 Project Chrono 团队无隶属关系。Project Chrono 采用[三条款 BSD 许可](THIRD_PARTY_NOTICES.md#project-chrono-与-pychrono)。

- **动力学求解**由 Project Chrono 提供。[求解脚本](scripts/solve_chrono.py) 通过其 Python 接口 PyChrono 调用有限元模块 `pychrono.fea`，用欧拉梁单元 `ChElementBeamEuler` 离散活动段，在 `ChSystemSMC` 中采用 HHT 时间积分和稀疏 LU 或 QR 求解器。
- **接触与求解校验**由项目内的 Python 代码实现。工作台通过 PyChrono 计算线间接触力并分配到梁节点，记录各积分步的接触量，按需加密网格和复算时间步。使用官方安装包即可，无需修改或重新编译 Project Chrono。
- **建模与分析**由工作台组织，包括 Blender 夹点绑定、模型清单、分段与滑动导向建模、批量扫描、净空检查和报告生成。网页使用 Three.js 展示结果，也可通过 `pychrono.vsg3d` 打开原生三维回放窗口。

## Windows 上运行

1. 下载 Project Chrono 的 Windows x64 包，解压为仓库根目录下的 `chrono_install_win64`。确认其中有 `bin\pychrono` 和 `data`。本项目验证过 Chrono 11.0.0 构建 `71c44269`。运行需要本机的 x64 Visual C++ 运行库，VSG 回放需要支持 Vulkan 的显卡驱动。 [Project Chrono 下载](https://projectchrono.org/download/) · [Visual C++ 运行库](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)
2. 将 Python 3.12.10 x64 嵌入版 ZIP 解压到 `scripts\python312`，使该目录下直接包含 `python.exe`。用已安装的标准版 Windows x64 Python 3.12 给嵌入版准备 NumPy。在仓库根目录运行以下命令。 [嵌入版 ZIP](https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip) · [标准版安装程序](https://www.python.org/downloads/release/python-31210/)

   ```powershell
   py -3.12 -m pip install --target '.\scripts\sitepackages' 'numpy==2.4.6'
   ```

3. 导出新模型、检查几何净空或制作 Blender 回放需要 Blender 5.3。工作台默认在 `C:\Program Files\Blender Foundation\Blender 5.3\blender.exe` 查找。只运行已有输入包并在网页回放时可以关闭净空检查。
4. 双击仓库根目录的 [start.cmd](start.cmd)。计算期间请保留命令窗口。

网页在 `http://127.0.0.1:48761/` 运行。建议使用新版 Edge 或 Chrome 并启用 WebGL。网页三维组件随项目提供，可离线使用。更新程序后，如已有旧版服务在运行，请等当前计算结束后按 `Ctrl+C` 退出再重新启动。

## 第一次试算

1. 打开「模型与夹点」，选择「三活动段 · 折叠支架」。模型树中应有 3 个活动段、2 个固定段、8 个夹点。点「中间弯」或三维夹点标签查看属性。
2. 选择「分段独立求解」或「联合求解 · 线间接触」，点「使用当前设置求解」进入「仿真分析」。点「试算 5 帧」计算 F10–F14。试算会保留完整工况设置。
3. 点「运行求解」计算完整运动 F10–F22。点最小弯曲半径可查看对应姿态。勾选净空检查后，可在「线间与固定段净空」逐对复核干涉。点「分析报告」可打印或另存 PDF。

| 随附输入 | 适合检查的功能 |
| --- | --- |
| [单段 · 摆动夹头](examples/single/) | 一根线、两个夹点的最小示例 |
| [三活动段 · 折叠支架](examples/triple/) | 多段走线、随动固定段、逐段参数与跨段净空，首次启动默认打开 |
| [双线缆 · 并行走线](examples/twin/) | 两根不同外径和材料的线缆、铰接、联合求解 |
| [滑动导向 · 自由端](examples/slider/) | 连续穿线、导向反力、材料滑移与实际端点位置 |

示例由程序生成，用于学习和验证流程。实际工程计算前，请标定材料及接触参数，检查梁单元数和时间步对结果的影响。

### 检查时间步与接触

1. 在「仿真分析 → 求解校验与自动加密」勾选「自动减半步长并复算」。若初始积分细分为 2，默认最多计算 2、4、8 三档，所有活动段都从同一初态开始。
2. 计算结构或夹具接触时，可同时开启「按线径加密梁网格」，点「检查模型」查看预计单元数。两种加密默认关闭。建议先小范围试算，再覆盖完整运动。
3. 在「计算结果 → 求解校验」查看超差项、穿透报警和净空风险。点穿透或单对力峰值可查看逐步曲线。**计算完成只代表算到了终点。** 若显示「步长敏感」或「验证不足」，请先复核差异最大的时刻。即便所查指标都在容差内，仍要单独检查梁网格与实测参数。

[校验方法、计算成本和归档](docs/running.md#求解校验与自动加密) · [接触参数标定与节点覆盖](docs/contact-calibration.md)

### 检查出线位置是否会擦碰夹具

1. 选择「单段 · 摆动夹头」，在「模型与夹点 → 夹具」点随动端夹头。核对所属夹点和沿线标成青色的安装排除区。示例两端各排除 `10 mm`，只跳过各自夹头内的预期装夹范围。夹紧、铰接或滑动仍由夹点约束决定。
2. 在「仿真分析」勾选求解后净空检查，填入示例安全间隙 `2 mm`，点「试算 5 帧」。点「最小夹具净空」跳到间隙最小的一帧，查看对应部件和走线位置。红色表示干涉，橙色表示尚未干涉但间隙不足。安全间隙默认 `0 mm`，只标记干涉。
3. 需要评估夹具对线缆的推挤时，再勾选「求解时计算夹具接触」，在「载荷与接触」单独设置夹具刚度、阻尼和滑动摩擦系数。夹具接触默认关闭。重新求解后可点接触力或摩擦力峰值查看时程。[查看定位与读数示例](docs/visualization.md#核对结构和夹具净空)

## 换成自己的装配

1. 在「模型与夹点 → 新建模型」下载 [chrono_blender.py](scripts/chrono_blender.py)，从 Blender 插件偏好设置安装并启用。3D 视图按 `N` 打开「Chrono」侧栏。
2. 每根线选择一条开放中心线，绑定或创建夹点，指定活动段、固定段及导向，选择结构与夹具。插件会尝试自动关联夹具与夹点，请核对关联和安装排除区。设置运动范围和循环起点，点「检查模型」再导出。另存 `.blend` 可保留绑定。夹点改名后仍可按持久 ID 识别。
3. 将同一目录的 `model.json`、`kinematics.npz`、`rigid_meshes.npz` 和 `fixture_meshes.npz` 一起交给工作台。在「导入模型」中选这个目录，核对走线后开始试算。

本机模型库位于 `data/ui_runs/models/`。每个算例单独保存在 `data/ui_runs/<算例ID>/`，其中 `inputs/` 是原始输入快照，算例目录的 `model.json` 记录实际使用的长度、材料、约束和夹具关联，`run.json` 记录安全间隙和接触参数。模型库、算例历史以及命令行复算目录 `data/recalc/` 均由 Git 忽略。

从旧版迁移时，请保留原工程目录。已有的四文件模型包可直接导入。只有三份 NPZ 的旧输入缺少分段和夹点清单，需要在 Blender 里绑定并重新导出。工作台不会自动迁移历史算例。

## 文档与目录

| 目录 | 内容 |
| --- | --- |
| [scripts/](scripts/) | Python 求解、任务队列、Blender 插件、回放与验证工具 |
| [web/](web/) | 本机网页界面、三维视图、曲线和批量扫描 |
| [examples/](examples/) | 可直接载入的四个教学模型包 |
| [docs/](docs/) | [Blender 建模](docs/blender.md) · [试算与批量复算](docs/running.md) · [三维回放与结果分析](docs/visualization.md) · [约束与联合求解](docs/constraints.md) |

完成安装后，可从仓库根目录运行以下命令，检查四个示例的预览、短算、归档、曲线和报告。安装了 Blender 时可追加 `--clearance` 检查净空。

```powershell
.\scripts\python312\python.exe -B -X utf8 .\scripts\verify_chrono_models.py --solve
```

以下命令分别检查自动复算与归档、时间步比较、逐步曲线、接触载荷分配以及合成试验数据拟合。

```powershell
$python = '.\scripts\python312\python.exe'
& $python -B -X utf8 .\scripts\verify_chrono_quality.py
& $python -B -X utf8 .\scripts\verify_chrono_convergence.py
& $python -B -X utf8 .\scripts\verify_chrono_step_curves.py
& $python -B -X utf8 .\scripts\contact_calibration.py coverage
& $python -B -X utf8 .\scripts\contact_calibration.py fit-test
```

## 许可

| 适用范围 | 许可证 |
| --- | --- |
| 本项目的工作台代码、网页、启动脚本和文档，以下单列内容除外 | [Apache-2.0](LICENSE) |
| Blender 插件、示例生成、模型导出、净空检查、Blender 回放与验证脚本 | [GPL-3.0-or-later](LICENSES/GPL-3.0-or-later.txt) |
| `examples/` 中四个教学模型的清单和输入数据 | [CC BY 4.0](LICENSES/CC-BY-4.0.txt) |
| `web/vendor/` 中的第三方组件 | [各自的上游许可](THIRD_PARTY_NOTICES.md) |

具体文件范围和示例署名方式见[授权范围与资产说明](ASSETS_LICENSE.md)。本项目的许可不授予他人使用你的工程模型、输入数据或仿真结果的权利。

## 开源依赖与致谢

感谢以下开源项目的开发团队和贡献者。各组件的版本、来源、许可条款和再分发说明见[第三方许可声明](THIRD_PARTY_NOTICES.md)。这些许可仅适用于对应组件。

| 组件 | 用途 | 获取方式 |
| --- | --- | --- |
| [Project Chrono / PyChrono](https://projectchrono.org/) | 多体动力学、柔性梁有限元求解和可选的 VSG 回放 | 另行安装 |
| [CPython](https://www.python.org/)、[NumPy](https://numpy.org/) | 运行求解脚本与本机网页服务、读写和处理数值数据 | 另行安装 |
| [Blender](https://www.blender.org/) | 导出模型、检查几何净空、制作 Blender 回放 | 按需安装 |
| [Three.js 与 OrbitControls](https://threejs.org/) | 网页三维渲染与视角控制 | 随仓库提供，采用 MIT 许可 |
| [Mapbox Earcut](https://github.com/mapbox/earcut) | 多边形三角剖分 | 内嵌于 Three.js，采用 ISC 许可 |
