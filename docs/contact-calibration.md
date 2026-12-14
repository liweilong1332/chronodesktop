# 结构和夹具的接触标定

`scripts/contact_calibration.py` 从**同一接触对**的压入量、法向力和可选的相对速度拟合 Hooke 法向参数。结果只打印到终端。根据试验对象，在工作台的结构或夹具接触设置中填写经过验证的参数。结构与线间接触目前共用一组参数，改变结构参数也会影响联合求解的线间接触。

## 准备试验数据

使用 UTF-8 逗号分隔 CSV，表头带单位。各行应取自同一材料组合、同一接触规律。先消除传感器零偏，扣除试验架自身变形和惯性影响，按接触法向分解力和速度。

| 字段 | 如何测量或取得 |
| --- | --- |
| `penetration_mm` | 接触处相对初触状态的压入量，压缩为正，单位 mm。 |
| `normal_force_N` | 同一时刻同一对的法向压缩力，单位 N。 |
| `closing_speed_m_s` | 法向相对速度，靠近为正，退开为负，单位 m/s。动态试验需要此列。 |
| `effective_mass_kg` | 该模型在 Chrono 中使用的有效接触质量，单位 kg。动态试验需要此列。 |

静态试验只填前两列，程序仅拟合 Kn，`normal_damping_s_inv` 返回 `null`，表示无法从这些数据确定 Gn。动态试验填写全部四列，建议包含不同深度、不同速度、静止压紧和退开样本。若速度与压入量始终成比例且有效接触质量相同，无法把刚度和阻尼分开。

拟合文件只接收正压入量、正法向力，避免将已卸载至零力的样本当成线性关系。可将零力、分离样本留在独立验证文件中。多接触点的总压缩力、带摩擦的合力以及指标 CSV 中各自取最大值的 `penetration_mm` 和 `peak_N` 都不适合作为单对试验输入。仅有整段压缩试验时，可针对同一夹具、运动、网格做整段仿真与试验曲线对比，不能直接把整段刚度填作每个节点的 Kn。

## 运行示例

以下为验证单位和方向的合成样本。将拟合数据保存为 `train.csv`。

```csv
penetration_mm,normal_force_N,closing_speed_m_s,effective_mass_kg
0.5,0.15,0,0.5
1,0.4,0.1,0.5
1,0.15,-0.1,0.75
```

另存 `check.csv` 做独立验证。

```csv
penetration_mm,normal_force_N,closing_speed_m_s,effective_mass_kg
1,0.45,0.1,0.75
1,0,-0.4,0.5
0,0,0.1,0.5
```

在项目根目录运行，只有拟合数据时可省略 `--check .\check.csv`。

```powershell
$python = '.\scripts\python312\python.exe'
& $python -B -X utf8 .\scripts\contact_calibration.py fit .\train.csv --check .\check.csv
```

示例应得到 `normal_stiffness_N_m` 约 300、`normal_damping_s_inv` 约 2。`fit` 与 `check` 分别给出拟合组和验证组的样本数、法向力均方根误差 `rmse_N` 和最大绝对误差 `max_abs_error_N`。本例误差接近零。实测应结合传感器精度和工况判断可接受误差，避免用同一组数据验证自身。此工具没有拟合摩擦、切向刚度、切向阻尼或梁材料参数。

## 质量和力的定义

本项目使用 `ChSystemSMC`、`UseMaterialProperties(False)`、无黏附的 Hooke 力。记压入量 δ 的单位为 m，闭合速度为 u。δ ≤ 0 时法向力为零，δ > 0 时按下式计算。

```text
m_eff = m1 × m2 / (m1 + m2)
Fn = max(0, Kn × δ + Gn × m_eff × u)
```

Kn 的单位为 N/m，Gn 的单位为 s⁻¹，实际乘速度的阻尼系数为 `Gn × m_eff`，单位 N·s/m。工具用无截距最小二乘拟合正力分支，在验证时按上式截断。拟合得到负阻尼或非正刚度时请检查符号、单位和模型适用性。

`m1`、`m2` 取自两个碰撞对象的 `GetContactableMass()`。本机 Chrono 11 构建的梁接触节点返回 1 kg，即使显式节点质量为 0.001 kg 也如此。指定运动的固定刚体仍返回其 `GetMass()`。测试中刚体质量为 1 kg、3 kg 时，`m_eff` 分别为 0.5 kg、0.75 kg。该值依赖后端版本和对象类型，不能用线缆总质量或试验台砝码质量代替。有效接触质量未知时，只用静态数据标定 Kn。

原生实现可核对 [SMC 接触力](https://github.com/projectchrono/chrono/blob/71c44269/src/chrono/physics/ChContactSMC.cpp)、[梁节点接触质量](https://github.com/projectchrono/chrono/blob/71c44269/src/chrono/fea/ChContactSurfaceNodeCloud.h) 和 [刚体接触质量](https://github.com/projectchrono/chrono/blob/71c44269/src/chrono/physics/ChBody.h)。

## 节点覆盖与复核

在同一 PowerShell 窗口运行以下独立测试，使用临时生成的试件。

```powershell
& $python -B -X utf8 .\scripts\contact_calibration.py fit-test
& $python -B -X utf8 .\scripts\contact_calibration.py coverage
& $python -B -X utf8 .\scripts\contact_calibration.py sphere soup
& $python -B -X utf8 .\scripts\contact_calibration.py capsule soup
& $python -B -X utf8 .\scripts\contact_calibration.py capsule box
```

- `fit-test` 检查 CSV 拟合、独立验证、错误输入，并用移动平板检验原生法向力和质量。Kn = 300、Gn = 2、压入 1 mm、有效接触质量 0.5 kg，速度为 +0.1 和 −0.1 m/s 时，单对法向力分别为 0.4 和 0.2 N。以 −0.4 m/s 退开时法向力降至零。
- `coverage` 对直径 8 mm 的直梁，在跨中放置窄三角面。间距 10 mm 时跨中压入 1 mm 仍检测不到。增加一个跨中节点后间距为 5 mm，检测到一对 0.300 N 的接触。分离后将平面旋转 0.1 rad 再压入，单对力约 0.3045 N。测试还核对正交双梁、结构和滑动夹具同时启用时的分组、安装排除和摩擦力。
- `sphere` 和 `capsule` 分别检查节点球、梁球扫线段与给定表面的原生碰撞。在测试的 Chrono 11 构建中，梁球扫线段对实体盒能产生反力，对三角网格 `soup`、`static` 和 `mesh` 均未报告碰撞。结构与夹具网格仍采用节点球，线间接触采用梁球扫线段。升级后端时可重复检查这些组合。

对于半径 r 的直线缆，若相邻球心间距 h 不超过直径，两个球在跨中覆盖的半径为 `sqrt(r² − (h/2)²)`。即使 h 为半个直径，跨中仍可能少覆盖约 13.4% 的半径。检查实际最大间距，尤其要关注弯曲段、拉伸段和小夹具。加密梁单元会改变接触点数量和总罚力，需同时复核时间步、几何净空和力的收敛性。

节点加密无法保证连续碰撞检测。三角片尺寸、边缘和接触历史也会影响报告的压入量。持续受压时转动平板，单个节点可能同时报告多个接触点。接触对数与接触节点数应分别理解。接触设置和指标的含义参见[结构、夹具与约束说明](constraints.md)。

## 联合求解的线间接触

本机 Chrono 11 的 [Euler 梁接触表面](https://github.com/projectchrono/chrono/blob/71c44269/src/chrono/fea/ChContactSurfaceMesh.cpp)用 `(A, B, B)` 退化三角形表示一根梁单元。[三角形投影](https://github.com/projectchrono/chrono/blob/71c44269/src/chrono/utils/ChUtilsGeometry.cpp)遇到该退化情形会保留 `u = v = −1`，直接使用原生三角形插值时，两个端点权重变为 3 和 −2。在一组跨中压入试验中，报告单对力为 0.300 N，却在同一根梁的两端得到 +0.900 N 和 −0.600 N。只核对合力会遗漏这个问题。

项目在 `scripts/chrono_segment_contact.py` 中处理这一情况，保留原生 Chrono 库。每步使用 Bullet 返回的候选对，在两条有限线段上找最近点。将接触速度按线段位置线性插值，并计入截面转动。由 Chrono 的 `CalculateForceTorque` 计算 SMC 力。把两个表面接触点的中点作为共同作用点，按线段位置分配等大反向的力和相应的偏心力矩。使用 `ChLoadCustomMultiple` 将载荷传给梁节点，同一对不再走三角形接触装配。线间对数和力请读取 `cable_contact_*` 指标，原生 `GetNumContacts()` 此时只含结构及夹具接触。

`coverage` 从系统载荷向量复核结果。跨中 0.300 N 的法向力分配为 0.150 和 0.150 N。四分之一处的阻尼与摩擦试验中，法向力为 0.400 N，分配为 0.300 和 0.100 N，切向力为 0.080 N。两梁合力及关于同一原点的合力矩均为零。测试还覆盖 HHT 分离、精确节点交叉、端点、平行及部分重叠、三根梁同时接触、共享夹点附近的排除和远处回折再接触。

线间模型仍采用步初折线几何，步内保持该次接触载荷。实际梁的弯曲中心线和折线会有偏差，过大的时间步可能跨过一次接触。相邻单元共享的同一接触点只计一次。弯折处相邻单元各自出现局部最小间距时，若在公共边界仍有压入，优先保留压入较深的接触点。若公共边界已分离，则保留两处独立接触。直线平行且连续重叠的各段合并为重叠区中点的一对集中力，不能由此推算沿线分布载荷。

非排除区内两中心线重合时法向不唯一，程序会提示检查走线和时间步。对小弯曲半径、长距离贴靠及快速交叉的工况，建议同时复核梁网格、时间步和几何净空。
