# PICO Emulator 摄像头手部追踪：一帧的完整路径

本文按数据流顺序拆解 PICO Emulator 6.3 的单目 RGB 手部追踪，重点在深度解算，
尤其是 EPnP 那一路。所有参数来自包内 `handtracking/hand_depth_runtime.conf`，
所有结构来自 `handtracking/libhand_landmarker.dll`，两者都是逐字节可核对的。

证据标记：

- `[conf]` —— `hand_depth_runtime.conf` 里的键与值，原文可查；
- `[dll]` —— `libhand_landmarker.dll` 的导出表、字符串、反汇编；
- `[article]` —— PICO 官方博客《在 PICO Emulator 中用一颗 RGB 摄像头做手部追踪》的表述；
- `[推断]` —— 由参数名与数值关系推出，没有直接证据，阅读时请当作假设。

---

## 0. 边界：哪一段在 Windows，哪一段不在这里

`[dll]` 的导出表只有 6 个手部函数，全部是 MediaPipe Tasks C API：

```
184  MpHandLandmarkerClose
185  MpHandLandmarkerCloseResult
186  MpHandLandmarkerCreate           RVA 0x010E00
187  MpHandLandmarkerDetectAsync      RVA 0x010E60
188  MpHandLandmarkerDetectForVideo   RVA 0x010FD0
189  MpHandLandmarkerDetectImage      RVA 0x011060
```

Windows 侧到此为止：像素进，21 + 21 个关键点出。`[conf]` 里那 60 多个键
（`[pinch_classifier]`、`[hybrid]`、`[abs_fix]`…）在这 103 个 DLL、3 个 exe 里
**一处都没有被读取**，唯一被 DLL 认识的是 `[mediapipe]` 的两个字段
（`num_hands`、`min_tracking_confidence`，且只是 proto 字段名）。

所以下面的流程分成两段：

| 段 | 位置 | 输入 → 输出 |
|---|---|---|
| A. 推理 | Windows，`libhand_landmarker.dll`（由 `qsn.exe` 的 `QnnRpcOnnxPipe` 装载） | 一帧 RGB → 21 image landmarks + 21 world landmarks + handedness + presence |
| B. 解算 | guest（`system.img` 里的 `MRService` / `OpenMR` 组件） | 上述 42 个点 → 深度 → 26 关节位姿 |

A 段有 A 级证据。B 段的**调用点**已经找到：EPnP 在 guest 里就是
`libopenmr-backend.so` 中 `OpenMR::DataPipeline::Operator_OpenCVWrapper` 调用
静态链入的 mobilecv2 `cv::solvePnP(..., SOLVEPNP_EPNP)`（见 4.2 末）。
但**参数怎么填、结果怎么融合**仍然只有 `[conf]` 与 `[article]`，那部分标 `[推断]`。

---

## 1. 总览

```
webcam / 虚拟摄像头 (camera = 0, 1280×720 回退)
        │  一帧 RGB
        ▼
┌───────────────────────────────────────────────────────────┐
│ A. MediaPipe Hand Landmarker（libhand_landmarker.dll）      │
│                                                           │
│  ① 掌检测 192×192  → 2016 anchors × 18 + 2016 × 1         │
│        │ NMS / 阈值 0.5                                    │
│        ▼  手掌 ROI（7 个关键点 + 旋转矩形）                  │
│  ② 裁剪 224×224 → 关键点回归                                │
│        │ 63(image) + 1(presence) + 1(handedness) + 63(world)│
│        ▼                                                   │
│  ③ 投影回原图（LandmarkProjection / WorldLandmarkProjection）│
└───────────────────────────────────────────────────────────┘
        │ 21 image (归一化 x,y,z) + 21 world (米，手部几何中心为原点)
        ▼
┌───────────────────────────────────────────────────────────┐
│ B. 深度与关节解算（guest OpenXR 运行时）                     │
│                                                           │
│  ④ 两路深度：EPnP（几何） + 掌部投影尺寸（统计）             │
│  ⑤ 仲裁：手掌朝向 / 伸直度 / 面积 → 选绝对路或差分路         │
│  ⑥ 差分路 edge_trend：逐帧尺度变化累加，抗姿态旋转            │
│  ⑦ abs_fix：慢速绝对纠偏（≤5 cm/s，误差 >12 mm 才动）        │
│  ⑧ 映射到模拟深度：sim = (0.6 − z) × 2.0                    │
│  ⑨ 21 → 26：插 4 根掌骨 + 1 个掌心                          │
│  ⑩ 朝向：相邻关节 + 掌法向建轴                              │
│  ⑪ 稳定化：限速 / anchor / motion gate / z gate / snap       │
└───────────────────────────────────────────────────────────┘
        │ 26 × {position, orientation, radius, flags}
        ▼
   应用（XrHandTrackingAimStateFB / 捏合 / 指针）
```

---

## 2. 取帧与相机模型

`[conf]`：

```ini
[runtime]
camera = 0
mirror = false
fov_x_deg = 60.0
capture_fallback_width_px = 1280
initial_fallback_depth_m = 0.30
sim_distance_to_depth_slope = 2.0
```

- `camera = 0` 选择正前方那一路；`mirror = false` 表示不做镜像，所以图像 x 方向
  与用户左右手是反的，`handedness` 要据此翻转 `[推断]`。
- 没有传内参，只有 `fov_x_deg = 60`。焦距按针孔模型反推：

```
f_px = (W/2) / tan(fov_x/2) = 640 / tan(30°) = 1108.5 px
```

  这一条很重要：**EPnP 的深度直接与 f 成正比**，f 错 10%，z 就错 10%。
  PICO 用一个固定 60° 视场代替真实标定，说明它接受这个量级的误差，并靠
  `abs_fix` 慢慢纠回来。
- 拿不到帧宽度时按 `capture_fallback_width_px = 1280` 兜底。
- `initial_fallback_depth_m = 0.30` 是冷启动深度，用于还没有任何测量的头几帧，
  也是 `abs_fix` 的初始锚点。

---

## 3. A 段：MediaPipe 两阶段

`[dll]` 里能直接读出这条链的每个节点：

```
HandDetectorGraph            (hand_detector_graph.cc)
  SsdAnchorsCalculator       2016 个 anchor
  TensorsToDetectionsCalculator
  NonMaxSuppressionCalculator
RectTransformationCalculator 旋转矩形 → 轴向对齐 ROI
ImagePreprocessingGraph      224×224，letterbox
SingleHandLandmarksDetectorGraph
  TensorsToLandmarksCalculator
LandmarkProjectionNode       把归一化坐标投回原图
WorldLandmarkProjectionNode
```

模型是 `[dll]` 里那两个 ONNX（`tf2onnx 1.17.0`，opset 17）：

```
hand_detector.onnx           1×192×192×3 → 2016×18 + 2016×1
hand_landmarks_detector.onnx 1×224×224×3 → 63 + 1 + 1 + 63
```

四个输出分别是：21 个点的 image 坐标（归一化）、presence、handedness、
21 个点的 world 坐标（米，手部几何中心为原点）。

`[article]` 对这一层的描述与张量形状完全吻合，且明确说了
"landmarks 的 z 是相对腕部深度，world landmarks 以米为单位、以手部几何中心为原点"。
这两句话决定了下一节 EPnP 的输入怎么用。

**关键点：world landmarks 是模型"想"出来的米制手型，不是测量值。**
它的绝对尺度继承自训练数据里的人手尺寸先验，因此 EPnP 解出来的平移也是"按模型手上
的尺子量的"。这是后面必须和掌宽路径融合的根本原因。

---

## 4. 深度解算

### 4.1 两条路，一路几何、一路统计

`[article]` 原话：

> 当前实现既使用掌部投影尺寸估计远近，也引入 EPnP，将图像点与模型给出的局部三维点配对，
> 把手部姿态纳入距离解算。……两路计算都有效时，我们按固定比例融合结果……一路无法给出
> 有效结果时，则使用另一路。

对应 `[conf]`：

```ini
[depth_model]
calibration_constant = 0.123
min_real_distance_m = 0.1
max_depth_m = 0.6
min_depth_m = 0.01
depth_ratio = 2.0
```

`depth_ratio = 2.0` 我没有找到它作用在哪一步，可能是把某一路的尺度换成另一路的
（例如把掌宽距离换算成手中心距离）`[推断]`。`min/max` 是有效区间，超出即判该路无效。

### 4.2 EPnP 那一路，具体在算什么

输入两样东西，都来自 A 段：

- **3D 模型点** `p_i`（i = 1..21）：world landmarks，单位米，手部几何中心为原点；
- **2D 观测点** `u_i`：image landmarks 乘上画面宽高，得到像素坐标。

再配内参 `K`（由 `fov_x_deg = 60` 反推的 `f_px`，主点取画面中心）。

EPnP 要解的是：找到旋转 `R` 与平移 `t`，使 `K(R p_i + t)` 尽量落在 `u_i` 上。
它的做法不是迭代优化 6 个参数，而是把问题先化成线性最小二乘：

**第一步，选 4 个虚拟控制点。** 在模型点集上取

```
c1 = mean(p_i)                       // 质心
A  = Σ (p_i − c1)(p_i − c1)ᵀ         // 3×3 协方差
c_{k+1} = c1 + sqrt(λ_k) · v_k       // k = 1,2,3，λ/v 为 A 的特征值/特征向量
```

**第二步，把每个模型点写成控制点的重心坐标。**

```
p_i = Σ_{j=1..4} α_ij · c_j ,   Σ_j α_ij = 1
```

`α_ij` 只和模型点有关，一次算好，全程复用。注意 `Σ α_ij = 1` 这一条约束是后面
能线性化的关键。

**第三步，把投影写成 12 个未知量的线性方程。** 未知量是 4 个控制点在**相机系**下
的坐标，共 12 个。设 `p_i^c = Σ_j α_ij c_j^c = (x_i, y_i, z_i)`，透视投影
`u = f_x·x/z + c_x`、`v = f_y·y/z + c_y` 两边乘 `z` 就线性了：

```
Σ_j α_ij ( f_x · X_j + (c_x − u_i) · Z_j ) = 0
Σ_j α_ij ( f_y · Y_j + (c_y − v_i) · Z_j ) = 0
```

21 个点给出 42 个方程、12 个未知量，写成 `M x = 0`。

**第四步，解零空间。** 对 `MᵀM` 做特征分解，取最小的几个特征向量 `v_k`：

```
x = Σ_{k=1..N} β_k v_k        N = 4（非共面）或 3（共面）
```

`β` 不能随便取——控制点之间的**距离在模型系和相机系里必须一致**，这给出若干二次约束。
实践中用 Gauss-Newton 在重投影误差上迭代求 `β`，初值取 `β_1 = ...`（或用
`||c_i − c_j||` 的比例估计）。这一步是 EPnP 唯一的非线性部分，通常 5～10 次迭代收敛。

**第五步，从控制点反解位姿。** 现在手上有两组对应的控制点：模型系 `c_j`（已知）
与相机系 `c_j^c`（刚解出）。用绝对定向（Umeyama / Horn，带尺度约束为 1）求

```
R, t  ←  argmin Σ_j || c_j^c − (R c_j + t) ||²
```

`t` 就是手部几何中心在相机系的位置，`t_z` 即深度。

### 4.2.1 实现落在哪：guest 的 `libopenmr-backend.so`，不是任何 DLL

在 Windows 包（103 个 DLL + 3 个 exe）里搜 `epnp` / `EPnP` / `solvePnP` /
`SOLVEPNP`，命中 **0**。`libhand_landmarker.dll` 确实静态链接了 OpenCV 3.4.11
的 world 构建（`getBuildInformation` 里 `To be built:` 列了 calib3d），但按需链接
只拉进了 `core`（27 个源文件路径）与 `imgproc`（5 个），**calib3d 的目标文件没有进来**，
所以这个 DLL 里没有 EPnP 的代码。

真正的调用点在 guest。对 `system-images/system.img` 做字节级扫描，可以定位到
一个 AArch64 `ET_DYN` 映像（起始偏移 `0x132D84000`，其后紧邻的 zip 条目名是
`lib/arm64-v8a/libopenmr-backend.so`，偏移 `0x132D83A94`），它的字符串里同时有：

```
0x132DEAF86  _ZN2cv8solvePnPERKNS_11_InputArrayES2_S2_S2_RKNS_12_OutputArrayES5_bi
0x132DEAF..  _ZTVNSt6__ndk120__shared_ptr_emplaceIN6OpenMR12DataPipeline
                22Operator_OpenCVWrapperILNS2_13EOperatorTypeE27ELi1ELi1EEEE
```

也就是说：**EPnP 没有独立函数，它就是 `cv::solvePnP` 的一个 flag 分支**
（`SOLVEPNP_EPNP`），由 OpenMR 数据管线里的 `Operator_OpenCVWrapper` 按
`EOperatorType` 模板参数调用。同一镜像里 `libeffect.so`
（`0x136B8000`，SONAME 明确）也自带一份 mobilecv2 的 calib3d，断言串
`"The flags argument must be one of SOLVEPNP_ITERATIVE and SOLVEPNP_EPNP"`
在 `0x13FC02AD`——但那是字节跳动特效 SDK 的副本，与手部无关，别抓错。

底层 OpenCV 不是官方版，是 ByteDance 的 mobilecv2 fork，路径直接写在二进制里：

```
/Users/bytedance/mobilecv/Android/ndk/jni/../../../mobilecv2/modules/calib3d/src/solvepnp.cpp
```

要下断点，目标不是 DLL，而是 guest 里的 `libopenmr-backend.so` +
`cv::solvePnP`（arm64，地址取 `st_value` 加上加载基址）。

### 4.3 为什么这一路的深度"可信但会偏"

三个性质决定了它在工程上的用法：

1. **尺度是模型给的。** EPnP 求的是刚体变换，不允许缩放。如果 world landmarks
   那只手比真手大 5%，`t` 就比真实距离近 5%。所以它稳定、不抖，但有一个系统性偏差。
2. **对姿态不敏感。** 这是它相对"数像素"的唯一优势：手掌转 90°，各点投影长度
   全变，但 `R` 吸收了旋转，`t` 基本不动。`[article]` 的 EPnP 开/关对比演示
   说的就是这件事。
3. **退化条件很差。** 手部 21 个点近似共面（掌部尤其），此时 `MᵀM` 的最小特征值
   接近 0，零空间维度塌到 3，深度方向的约束极弱——**轻微的关键点噪声会被放大成
   显著的前后跳动**。这正是 `[conf]` 里 `z_gate`、`edge_trend`、`abs_fix` 存在的理由。

还有一个隐含前提：`world landmarks` 与 `image landmarks` 必须一一对应且同姿态。
模型在遮挡、手指重叠时给出的是"猜"的世界点，此时 EPnP 的 `R` 会去迁就一个不存在的
手型，`t` 反而比掌宽路径更不可信。`[article]` 说"两路同时存在的偏差仍可能保留在
结果中"，大概就是指这种情形。

### 4.4 掌部投影尺寸那一路

最朴素的单目测距：

```
z ≈ (K_cal · f_px) / L_px        // L_px 为掌部参考长度在图像上的像素跨度
```

`[conf]` 的 `calibration_constant = 0.123` 就是 `K_cal`。代入 `f_px = 1108.5`：

| `L_px`（像素） | 推出的 z（米） |
|---|---|
| 941 | 0.145 |
| 454 | 0.300 |
| 314 | 0.434 |
| 157 | 0.868（超出 `max_depth_m`，判无效） |

注意 `0.123` 直接当"掌宽 12.3 cm"用会让 z 偏大（0.3 m 处算出 0.43 m），
所以 `K_cal` 未必等于掌宽，更可能是"掌宽 + 掌厚/姿态"的等效长度，或归一化到画面
宽度后的标定值。**具体是哪一个，没有证据，标为未定。** 但式子的形状是确定的：
`z ∝ 1 / 投影尺寸`，`K_cal` 是唯一的标定自由度。

这一路的弱点是 `[article]` 明说的：手没有前后移动、只转手掌，参考连线的投影长度
和掌部面积都会变，深度就被姿态污染。它没有任何机制把这个变化区分出来——
除非换成差分。

### 4.5 融合与仲裁

`[article]`："两路都有效时按固定比例融合，一路无效则用另一路"。
`[conf]` 里最像这个比例的是 `calib_blend = 0.5`，但同名参数也可能属于 `abs_fix`，
标为 `[推断]`。写成：

```
z = w · z_epnp + (1 − w) · z_palm     , 两路均有效，w 疑似 0.5
z = z_epnp                            , 掌宽路无效（尺寸超出 [0.1, 0.6] 或 L_px 过小）
z = z_palm                            , EPnP 退化（共面 + 重投影残差超限）
```

但 `[conf]` 还有一整组 `[hybrid]`，说明实际不是简单加权，而是**先判断哪一路
可信，再决定这一帧用"绝对"还是"差分"**：

```ini
[hybrid]
straightness = 0.99
min_palm_area = 0.003
min_finger_px = 30.0
max_finger_depth_ratio = 0.28
primary_max_finger_depth_ratio = 0.75
min_palm_normal_z = 0.85
min_straight = 2
abs_stable_time = 0.35
abs_cooldown = 2.0
calib_ramp_time = 0.3
abs_fix_mode = clamp
```

读法 `[推断]`：

- `min_palm_normal_z = 0.85` —— 掌法向与视线的夹角余弦 ≥ 0.85（约 32° 以内）才算
  "手掌大致正对相机"。低于这个值，掌部投影面积/边长会随姿态缩水，绝对路不可信。
- `straightness = 0.99` + `min_straight = 2` —— 至少两根手指接近伸直（指骨链的
  直线度 ≥ 0.99），避免握拳时指尖到掌心的投影被严重压缩。
- `min_palm_area = 0.003`、`min_finger_px = 30` —— 手太远/太小直接放弃绝对路。
- `max_finger_depth_ratio = 0.28` 与 `primary_max_finger_depth_ratio = 0.75` ——
  手指方向的深度跨度相对手部尺寸的比值，用来判断"手是朝着相机伸过来还是横着"。
- `abs_stable_time = 0.35`、`calib_ramp_time = 0.3`、`abs_cooldown = 2.0` ——
  条件满足要持续 0.35 s 才允许一次绝对锚定，锚定用 0.3 s 斜坡过渡，之后 2 s 冷却。

于是每一帧的决策是：

```
if 掌法向够正 && 手够大 && 至少两指伸直:
        绝对路可信  →  用 EPnP / 掌宽（融合）给出的 z
else:
        绝对路不可信 →  用差分路（edge_trend）在当前锚点上累加
```

### 4.6 差分路 edge_trend

`[conf]`：

```ini
[edge_trend]
min_px = 6.0
sign_eps_px = 0.35
consensus_frames = 3
majority_ratio = 0.65

[trend]
window = 6
min_consensus = 4
min_step = 0.0005
max_step = 0.03
```

思路是**不求绝对深度，只求"这一帧比上一帧近了还是远了、近了多少"**：
从若干条掌部/指骨参考线段的像素长度变化率反推尺度变化率，再乘回当前深度得到增量。

- `min_px = 6` —— 线段短于 6 px 时变化率噪声太大，直接弃用；
- `sign_eps_px = 0.35` —— 变化小于 0.35 px 视为"没动"，避免抖动被积分成漂移；
- `consensus_frames = 3` / `majority_ratio = 0.65` —— 至少 3 帧、65% 的线段方向
  一致才认这一帧的增量方向；
- `min_step = 0.5 mm` / `max_step = 3 cm` —— 单帧增量夹在这个区间里。

因为只用到**帧间差分**，它天然免疫"手掌旋转导致投影变短"这种**缓慢**变化——
旋转是连续的，每帧的尺度变化率很小，会被 `sign_eps_px` 和 `min_step` 吃掉；
而真实的靠近/远离在帧间是持续的单调变化，会被多数表决保留下来。
代价是**没有绝对基准**，只能从一个锚点往上积，误差会累积——所以必须有 `abs_fix`。

### 4.7 abs_fix：慢速把差分路拉回绝对路

```ini
abs_fix_mode = clamp
abs_fix_rate = 1.2
abs_fix_max_mps = 0.05
abs_fix_when_moving = false
abs_fix_require_motion = true
abs_fix_motion_frames = 1
abs_fix_motion_min_m = 0.0025
abs_fix_min_error_m = 0.012
abs_fix_error_frames = 2
abs_fix_min_scale = 0.5
abs_fix_max_scale = 2.0
abs_fix_same_dir_gain = 4.0
max_wrist_speed = 0.9
max_palm_speed = 0.65
max_joint_speed = 1.0
snap_sim_thresh = 0.15
snap_max_count = 50
```

`[推断]` 的状态机：

1. 绝对路给出一个 `z_abs`，与当前差分路深度 `z_diff` 比较，误差 `e = |z_abs − z_diff|`；
2. `e > 12 mm` 且连续 2 帧 → 允许纠偏；
3. 但只在**手确实在动**的时候纠（`abs_fix_require_motion = true`，位移 > 2.5 mm），
   静止时不动——因为静止时差分路最准，动绝对路反而会引入抖动；
4. 纠偏速度上限 5 cm/s、增益 1.2，所以 5 cm 的误差要 1 s 才能拉回；
5. 若纠偏方向与当前运动方向一致，增益 ×4（`abs_fix_same_dir_gain`）；
6. 缩放限制在 0.5～2.0 倍，模式 `clamp` 表示超界截断而不是重锚；
7. `snap_sim_thresh = 0.15` + `snap_max_count = 50`：模拟空间里误差小于 0.15 时
   允许一次性吸附，最多连续 50 次，防止无限吸附变成"瞬移"。

这一整套的存在，等价于承认：**EPnP 有系统偏差、差分路有累积漂移，两者都不能单独用。**

---

## 5. 映射到模拟空间

```ini
sim_distance_to_depth_slope = 2.0
initial_depth_scale = 1.0
min_real_distance_m = 0.1
max_depth_m = 0.6
```

`[article]`："手靠近正前方摄像头时，映射后的模拟深度增大；远离时减小；超出范围后
限制在端点。"

按字面就是一条下降直线：

```
sim_depth = (max_depth_m − z) × slope
          = (0.6 − z) × 2.0          // z ∈ [0.1, 0.6] → sim ∈ [0, 1.0] m
```

验证：`z = 0.1`（贴脸）→ 1.0 m；`z = 0.35`（常态）→ 0.5 m；`z = 0.6` → 0。
两端截断。`initial_depth_scale = 1.0` 是对模拟深度的整体缩放系数，供不同应用调整
"手能伸多远"。

注意 `[article]` 的提醒：这是**交互深度**，不是物理距离。真实移动 10 cm 不会让
虚拟手也移动 10 cm——斜率 2.0 加上截断，本来就不是 1:1。

---

## 6. 21 → 26

OpenXR 手部 26 关节 = 掌心 1 + 腕 1 + 拇指 4 + 四指各 5。
MediaPipe 给的是腕 1 + 每指 4 = 21，缺的正好是**四根掌骨 + 掌心**：

| 缺的关节 | 补法 |
|---|---|
| `INDEX_METACARPAL`（6） | 沿 腕 → `INDEX_PROXIMAL` 的连线按比例插入 |
| `MIDDLE_METACARPAL`（11） | 同上 |
| `RING_METACARPAL`（16） | 同上 |
| `LITTLE_METACARPAL`（21） | 同上 |
| `PALM`（0） | 取 `MIDDLE_METACARPAL` 与 `MIDDLE_PROXIMAL` 的中点 |

`[article]` 原文："掌骨沿手腕到近节关节的连线按比例插入，掌心取中指掌骨与中指近节
关节的中点。"

```
p_metacarpal(k) = p_wrist + s · (p_proximal(k) − p_wrist)
p_palm          = (p_middle_metacarpal + p_middle_proximal) / 2
```

`[article]` 没给 `s`，`[conf]` 里也没有，说明它是硬编码的 `[推断]`。这也带来一个
可直接验证的差别：Meta 那边把 `PALM` 直接取成 `MIDDLE_METACARPAL`（两者重合，
26 个关节里实际只有 25 个独立位置），PICO 取的是中点，两者**不重合**。
拿两台模拟器的同一帧比 `joint[0]` 与 `joint[11]` 的距离，就能一眼分开。

---

## 7. 朝向

`[article]`："根据相邻关节与掌部方向建立坐标轴、计算朝向。"

`[推断]` 的标准做法，逐关节：

```
forward = normalize(p_child − p_parent)      // 指骨方向
up      = palm_normal                        // 掌法向（由掌心三点的叉积得到）
right   = normalize(cross(forward, up))
up'     = cross(right, forward)
q       = quat_from_basis(right, up', forward)
```

拇指要特殊处理：它的 `forward` 与掌法向接近平行，叉积会退化，通常改用
`thumb_metacarpal → thumb_proximal` 与手掌平面的组合。

输出里还有 `radius`（关节半径，用于碰撞/手模包络）和 `flags`（有效位），
`[article]` 明确列了这四个字段。

---

## 8. 稳定化

`[conf]` 里的 `[filters]` + `[anchor]` + `[stable_point]` + `[stable_joint]`：

```ini
[filters]
limit_jumps = true
max_speed_mps = 0.8
max_accel_mps2 = 6.0

[anchor]
smallest_k = 3
stable_motion = 0.02
ratio_thresh = 0.7
base_step_m = 0.0015
motion_gain = 0.05
```

- **不是低通滤波。** 和 Meta 的 1€ 滤波器不同，PICO 这里没有截止频率、没有速度
  自适应系数，只有**速率上限**：整手 0.8 m/s、腕 0.9、掌 0.65、单关节 1.0，
  加速度上限 6 m/s²。超过就截断，不做平滑。
- **anchor** `[推断]`：取关节位移里最小的 3 个（`smallest_k`）作为"静止步长"的
  估计，基础步长 1.5 mm，运动增益 0.05，比值阈值 0.7——本质是给静止状态一个
  死区，手不动时不让噪声推动关节。
- `[stable_point]` / `[stable_joint]`：`k`、`min_pair_px`、`min_sin_view`、
  `consensus_window` 等，是对"哪些点足够稳定、可以参与深度解算"的筛选，服务于
  第 4 节的绝对路。
- 门控：`motion_gate`（进入 0.1 / 退出 0.02，历史 4 帧，冷却 200 ms）、
  `z_gate`（深度突变 0.1 即判无效）。

这些参数全部关掉也能跑（`use_*=false` 的默认值很多），说明它们是为"抖"做的补丁，
不是算法主干。

---

## 9. 手势与指针

`[conf]`：

```ini
[pinch_classifier]
ready_threshold = 0.32
direct_pinch_threshold = 0.13
pinch_drop_threshold = 0.1
max_z_delta_ratio = 0.50
trend_window_ms = 320
fast_drop_ratio = 0.14
click_rise_ratio = 0.10
click_return_ratio = 0.72
click_window_ms = 650
long_press_stable_ms = 220
long_press_hold_slack_ratio = 0.28
long_press_release_frames = 2
long_press_release_threshold = 0.30
```

捏合比 `r = |thumb_tip − index_tip| / palm_size`，`palm_size` 用掌宽或掌长归一化。
状态机 `[推断]`：

```
r > 0.32                  → idle
r < 0.32                  → ready（进入预备，开始记录 320 ms 趋势）
r < 0.13                  → pinch（触发按下）
r > 0.10 && 在 pinch 中    → release
```

- `max_z_delta_ratio = 0.50`：拇指与食指的深度差超过捏合比的 50% 就否决——
  防止"两根手指在画面上重叠但前后错开"被误判成捏合。这就是 `z_gate` 在手势上的用法。
- 点击：按下后在 650 ms 内抬起，且 `r` 回升到 0.72 以上、上升幅度 > 0.10 → click；
- 长按：保持 < 0.30 且波动不超过 0.28，持续 220 ms → long press，抬起需连续 2 帧
  超过 0.30 才释放。
- 指针：

```ini
[pointer_sensitivity]
multiplier = 1.1
dead_zone = 0.002
curve = 1.5
```

  归一化位移 → 去死区 → `pow(x, 1.5)` 曲线（近处细、远处快）→ ×1.1。

`[article]` 里"手套/剑盾"那些是应用侧逻辑（指根到指尖的直线距离与指骨链总长度之比
求四指平均曲率），不在运行时里。

---

## 10. 与 Meta 的逐步对照

| 步骤 | Meta（XRSIM webcam sidecar） | PICO（本文） |
|---|---|---|
| 模型 | MediaPipe HandLandmarker，`.task` | 同一份 `.task` + 两个 tf2onnx 的 ONNX，`[mediapipe] num_hands = 1` |
| 深度 | 21 点针孔拟合，两遍 `lstsq`（第二遍按 `1/max(z,0.02)` 加权），失败才退掌宽，**互斥** | EPnP + 掌宽**融合**，另有差分路与仲裁 |
| 姿态对深度的影响 | 由整体拟合吸收 | 由 EPnP 的 `R` 吸收；差分路另有免疫机制 |
| 21→26 | 掌骨取腕点与指根中点；`PALM = MIDDLE_METACARPAL`，实际 25 个独立位置 | 掌骨按比例插入；`PALM` 取中点，26 个独立位置 |
| 减抖 | 1€ 滤波（4/16/2/4/6 Hz），掌部参考点与相对位移分开滤 | 速率/加速度上限 + anchor 死区 + 三道 gate + snap |
| 捏合 | 模拟量 `[0,1]`，0.22–0.75 掌长斜坡，2D/3D 取保守 | 离散状态机 + 320 ms 趋势 + z 门 + click/long press |
| 交付 | gRPC sidecar，端口 33797 | 进程内 DLL + conf，经 `qnn-rpc-onnx` pipe 供 guest |

一句话：**Meta 每帧解一次绝对几何再滤波；PICO 用两路绝对 + 一路差分互备，
靠仲裁选路、靠限速和门控压噪。** 面对"转手掌污染投影尺寸"这个共同敌人，
Meta 用 21 点整体拟合吸收，PICO 用 EPnP 分担 + 差分兜底。

---

## 11. 还没定下来的参数

诚实列出，避免把推断当结论：

| 参数 | 位置 | 为什么没定 |
|---|---|---|
| `calibration_constant = 0.123` 的量纲 | `[depth_model]` | 当掌宽用会偏大 45%，可能是等效长度或归一化值 |
| `depth_ratio = 2.0` | `[depth_model]` | 与 `sim_distance_to_depth_slope` 同名同值，无法区分作用点 |
| 融合权重 `w` | `[article]` "固定比例" | `calib_blend = 0.5` 可能是它，也可能属于 `abs_fix` |
| 掌骨插入比例 `s` | 无 | conf 里没有，应为硬编码 |
| EPnP 的重投影阈值 | 无 | 判定"退化"的门限不可见 |
| 26 关节最终由谁组装 | 无 | Windows 包里没有读取 conf 的代码 |

已经定下来的一项：**EPnP 的实现在 guest 的 `libopenmr-backend.so`**，
走 `OpenMR::DataPipeline::Operator_OpenCVWrapper` → mobilecv2 `cv::solvePnP`
（`SOLVEPNP_EPNP`）。这一步从"推断"升级为"调用点已定位"，见 4.2.1。

剩下 6 行要靠拆 `system-images/system.img`（6.98 GB，直接可读，非 sparse）。
现在已经能用字节扫描定位 ELF 与字符串，但要把 `hand_depth_runtime.conf` 的键
对应到具体函数，还需要把里面的 ext4/APK 结构解出来，看 `MRService` 的反汇编。
在那之前，第 4～9 节的公式是按参数名与数值关系重建的，能解释现象，但**不是读出来的源码**。
