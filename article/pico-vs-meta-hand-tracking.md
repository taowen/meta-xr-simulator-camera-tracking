# PICO Emulator 的手部追踪：能拿到什么，和 Meta 差在哪

上一篇把 Meta XR Simulator 的 `webcam_tracking_server.exe` 拆到了字节码层。这一篇换到 PICO：
`developer-cn.picoxr.com` 的《让双手进入模拟器》描述了 PICO Emulator 的摄像头手部追踪，
PICO Spatial Plugin 的 `lib/` 目录摆在手边，问题是——里面到底有什么。

结论先说：**没有**。`lib/` 里没有一行手部追踪。真正的东西在 PICO Emulator 安装包的
`handtracking/` 目录下，三个文件。取到之后能确认的第一件事有点意外：两家发的模型文件
是**逐字节相同**的。

本文的证据分四档，后文逐句标注：

| 标记 | 含义 |
|---|---|
| `[字节]` | 从文件里读出来的，可复现（哈希、导出表、配置项） |
| `[官方]` | PICO 博客或文档原文的说法 |
| `[conf]` | PICO 自己发的运行时配置，键名即语义 |
| `[推断]` | 我根据键名和数值推的，没有代码可证 |

---

## 0. 七条对照

| 问题 | Meta XR Simulator | PICO Emulator |
|---|---|---|
| 检测器 | MediaPipe 0.10.33 (Python)，`LIVE_STREAM` | MediaPipe Tasks (C++)，静态链接，`DetectForVideo` |
| 模型文件 | `hand_landmarker.task` | 同一个文件，sha256 相同 `[字节]` |
| 深度 | 21 点针孔拟合（3 未知量平移 + 2 轮受限旋转），失败回退掌宽 | 掌部尺寸标定 + `solvePnP`，按固定比例融合 `[官方]`；另有 edge-trend 差分量与 hybrid 门控 `[conf]` |
| 21 → 26 | 5 个点取中点，`PALM` 与 `MIDDLE_METACARPAL` 重合 | 掌骨沿腕→近节"按比例插入"，掌心取中指掌骨与近节中点 `[官方]` |
| 减抖 | 1€ 滤波，掌部参考点与相对位移分开滤 | 速度/加速度上限 + anchor 步进 + motion/z 门 + snap 限制 `[conf]` |
| 捏合 | 模拟量 `[0,1]`，0.22–0.75 掌长斜坡，2D/3D 取更保守 | 离散事件（click / long press）+ 指针曲线 `[conf]` |
| 交付形态 | 独立 sidecar，gRPC 33797 | 进程内 DLL + `.conf`，模拟器属性 `hw.handtracking.enable` |

一句话：**检测层是同一套，之后的每一层都是两套设计**。

---

## 1. 取材：`lib/` 是 IDE 插件，不是追踪器

`C:\Users\taowen\Downloads\lib` 来自 `PICOSpatial(CN)-v6.3.0-release.zip`，是 PICO Spatial Plugin
（IntelliJ 插件）的依赖目录。`[字节]`

```
SpatialPlugin-6.3.0.jar   25 MB   1,439 个 .class，包名 org/byted/ide/spatial/**
libs/winx64/libspatial_editor-0.0.9.dll   5.1 MB   Qt 场景预览
jogl-all-2.4.0 / gluegen-rt-2.4.0                   JOGL 3D 预览
```

对 `SpatialPlugin-6.3.0.jar` 做全量关键字扫描（1,439 个 class + 两个原生库，查
`hand`/`landmark`/`mediapipe`/`epnp`/`palm`/`onnx`），命中为 0——目录里唯一带 "hand" 的
是 `SpatialMoveDirectoriesHandler` 这类 `Handler`。插件负责的是建工程、拉起模拟器、看日志，
手部追踪是模拟器进程自己的事。

模拟器本体在另一处下载（约 4.7 GB ZIP64），布局是这样 `[字节]`：

```
handtracking/hand_depth_runtime.conf                    2,865 B
handtracking/hand_landmarker.task                   7,819,105 B
handtracking/libhand_landmarker.dll                10,629,632 B
handtracking/mediapipe/windows/libhand_landmarker.dll  同上，sha256 相同
```

取法见第 9 节——不用下 4.7 GB，读 ZIP 中央目录再按 `Range` 取三个条目就够了，全程约 4 MB。

---

## 2. 第一个硬结论：两家发的是同一个模型

```
fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1  PICO  hand_landmarker.task
fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1  Meta  hand_landmarker.task
     与 Google 上游 hand_landmarker/float16/1 一致，7,819,105 字节
```

`[字节]`。这条不只是"都用 MediaPipe"那么弱：模型文件逐字节相同，意味着 **21 个 image
landmarks 和 21 个 world landmarks 的数值，两家拿到的完全一样**，包括那个"腕点 z 恒为 0"
的坑、包括 world landmarks 以手掌几何中心为原点、轴向跟着裁剪框走的坑。

所以后面所有的差异，都不是"谁的模型好"，而是"拿到同样的 21 + 21 个点之后怎么处理"。

（6.3 起 PICO 还多带了两个 ONNX 版本的同源模型，见 3.1 节；那个 `.task` 仍然在包里，两份并存。）

---

## 3. 推理栈：Python 边车 vs 静态链接的 C++

| | Meta | PICO |
|---|---|---|
| 运行时 | CPython 3.12 + mediapipe 0.10.33 | MSVC C++，静态链接 MediaPipe Tasks |
| 调用方式 | `LIVE_STREAM`（异步回调） | `MpHandLandmarkerDetectForVideo`（同步，带时间戳） |
| 部署 | 12.4 MB PyInstaller onefile | 10.6 MB DLL，导出 30 个 `Mp*` 符号 |
| 加速 | TFLite CPU | TFLite + XNNPACK delegate（导出 13 个 `TfLiteXNNPack*`） |
| 单帧手数 | 两只（有 identity tracker 做左右手连续性） | `num_hands = 1` `[conf]` |

`[字节]`：DLL 的导出表里只有三类符号——MediaPipe Tasks C API（30）、TFLite/XNNPACK（13）、
glog（158），**没有一个是 PICO 自己的**。COFF 时间戳 2026-04-20，编译机 CMake 3.31.6-msvc6。

`[conf]`：`[mediapipe] num_hands = 1`，三个置信度阈值都是 0.5。博客里说"要给双手留出可见空间"，
但随包发的配置是单手——这大概是 6.0 那版的历史遗留，或者运行时另有覆盖，我没有证据，先记一笔。

### 3.1 补记：6.3 把 TFLite 换成了 ONNX Runtime + DirectML

上面那张表是 6.0.0 的。后来拿到 6.3.0（包内构建日期 2026-12-02），`handtracking/` 从 3 个文件变成 5 个，
多出两个模型，而 DLL 的导入表里多了一行 `onnxruntime.dll`。导出表一个符号都没少：还是 30 个 `Mp*`、
13 个 `TfLite*`、158 个 glog。**接口没动，后端换了。**

`[字节]`：

- DLL 里 206 个 MediaPipe 源文件路径，除 `mediapipe/calculators/tensor/inference_calculator_onnx_directml.cc`
  之外全部与上游 `google-ai-edge/mediapipe` 逐字对应；
- 新增节点类 `InferenceCalculatorOnnxDirectml` / `…Impl`，注册名 `OnnxDirectml`，委托名 `mediapipe_onnx_directml`；
- 给 `HandDetectorGraphOptions` 和 `HandLandmarksDetectorGraphOptions` 各加了一个 `onnx_model_path` 字段；
- 报错原文：`ONNX DirectML hand landmarks detector requires an onnx_model_path.`、
  `Failed to create ONNX Runtime DirectML session: `、`ONNX input tensor dimensions must be concrete.`。

`[结构]` 两个新模型的输入输出，正是 MediaPipe 那条两阶段流水线：

| 模型 | 输入 | 输出 | 对应上游 |
|---|---|---|---|
| `hand_detector.onnx` | `1×192×192×3` | `1×2016×18` + `1×2016×1` | `palm_detection_full`（2016 anchors） |
| `hand_landmarks_detector.onnx` | `1×224×224×3` | `63` + `1` + `1` + `63` | `hand_landmark_full`（屏幕点、手性、存在、世界点） |

两个都是 `tf2onnx 1.17.0` 转的，opset 17。而那个 7.8 MB 的 `.task` **还在包里**——
说明 `onnx_model_path` 是"另开一条路"，不给就退回 TFLite，这也解释了 `Mp*` 导出为什么没被删。

同时 `hand_depth_runtime.conf` 在 6.0 与 6.3 之间**逐字节相同**（`sha256 41949aa5…`）。
换的只是关键点怎么算出来，深度那套 `abs_fix` / `edge_trend` 参数没动——反过来印证第 4 节的读法：
深度策略是独立于模型后端的一层。

宿主侧 `qsn.exe` 里还能读到 `onnx-rpc` 式的痕迹：`qnn-rpc-onnx: default CUDA strategy unavailable,
DML runtime active`、`qnn-rpc-onnx: failed to preload handtracking DML runtime`。
所以这条 DML 路径由代理进程预加载，`emulator.exe` 自己只认识 `hw.handtracking.enable` 这个开关。

证据全部落在仓库 `pico/` 目录，含重建的接口头文件与两处 proto 改动。

---

## 4. 深度：同一个问题，两种解法

两家都撞上同一堵墙：**单目 RGB 没有测距，只能靠手在画面里的大小**。

Meta 的 docstring 把坑写得很直白（`src/positioning.py`）：

> We deliberately do NOT use the wrist landmark's image-space `z` for depth — in MediaPipe
> `hand_landmarks` the wrist (index 0) is the depth origin, so its `z` is always ~0.

PICO 博客的说法是同一件事的另一种表述 `[官方]`：

> 但手没有前后移动时，原地转动手掌也会改变参考连线的投影长度，或掌部区域的投影面积。
> 如果只按投影尺寸估计距离，就可能把姿态变化带入深度。

然后两边分道扬镳。

### 4.1 Meta：一次最小二乘，三道否决，失败就退

把 21 个 world landmarks 当刚体，只解**平移**三个未知量，每个点贡献两个线性方程：

```
xn · (Z + tz) = X + tx        xn = (u − 0.5) / f
yn · (Z + tz) = Y + ty        yn = (v − 0.5) · aspect / f
```

`lstsq` 一遍；按 `w = 1/max(depth, 0.02)` 加权再来一遍（远处点噪声大，权重低）。
外面套**两轮**受限旋转：只允许把光轴转到手的方向（2 个自由度），因为平面手形放开三轴会
在镜面解之间跳。解完连过三道闸门（深度有限且中位数为正 / 解有限 / 腕点深度在 `(0, 3]`），
任何一道不过就 `return None`；腕点比 8 cm 还近时不算失败，而是沿视线把整只手推回去。

回退分支只有一个启发式：食指根(5)到小指根(17)的图像距离，除以 0.15 的参考掌宽，
`offset = −0.4 × (rel − 1)`，夹在 ±0.4 m。**互斥**，不是融合——拟合过了就是米制位姿，
被拒就整只手退回启发式。

### 4.2 PICO：绝对 + 相对，两路融合还有第三路

`[官方]` 的说法是两路按固定比例融合：

> 当前实现既使用掌部投影尺寸估计远近，也引入 EPnP，将图像点与模型给出的局部三维点配对…
> 两路计算都有效时，我们按固定比例融合结果…一路无法给出有效结果时，则使用另一路。

博客这里说的"EPnP"跟代码对不上：把 guest 的 `libopenmr-backend.so` 反编译后，
接管这第二路的算子是 `OperatorSolvePnP`（`EOperatorType 13`），它调用
`cv::solvePnP(..., flags = 0)`，也就是 **`SOLVEPNP_ITERATIVE`**，不是 EPnP。
两路融合、两路互补的结论不变，只是几何路的解法换了名字。详见
`pico-hand-tracking-pipeline.md` 的 4.2.1 / 4.2.2。

`[conf]` 里的配置说明这套东西比博客写的还多一层：

```ini
[depth_model]
calibration_constant = 0.123      # 绝对路径：掌部尺寸标定的系数
min_real_distance_m  = 0.1        # 物理距离窗口下界
max_depth_m          = 0.6        # 上界
min_depth_m          = 0.01
depth_ratio          = 2.0

[filters]
use_edge_trend_depth = true       # 相对路径：跟踪"边缘长度随帧变化"的差分量
use_hybrid_depth     = true       # 两路之间的仲裁
use_stable_point_depth = false
use_trend_consensus    = false

[hybrid]
straightness          = 0.99      # 手指伸直度判据
min_palm_area         = 0.003     # 掌部投影面积下限（归一化）
min_palm_normal_z     = 0.85      # 掌面法线朝向相机的程度
min_finger_px         = 30.0
max_finger_depth_ratio = 0.28
abs_stable_time       = 0.35      # 绝对路径需要稳定多久才接管
abs_fix_mode          = clamp     # 绝对路径向相对路径纠偏的方式
abs_fix_rate          = 1.2
abs_fix_max_mps       = 0.05      # 纠偏速度上限 5 cm/s
abs_fix_min_error_m   = 0.012     # 误差小于 12 mm 不纠
abs_fix_min_scale     = 0.5       # 纠偏后尺度夹在 0.5–2 倍
abs_fix_max_scale     = 2.0
```

`[推断]`：键名连起来读，是一套"绝对估计 + 差分估计"的仲裁器。

- **绝对路径**（`calibration_constant`）＝掌部尺寸 → 米，会随摄像头焦距、坐姿、
  手的胖瘦整体偏移，但给出的是真·米制；
- **相对路径**（`edge_trend`）＝若干对图像点的边缘长度在相邻帧间的变化，积分成位移。
  尺度无关（不需要知道掌宽多少米），因此对姿态和个体差异鲁棒，但会漂；
- **仲裁**（`hybrid`）：掌面朝向相机（`min_palm_normal_z`）、掌部面积够大、手指伸直度
  够高时才信绝对路径；否则以相对路径为主，再用 `abs_fix` 把绝对路径**慢慢拽回去**
  （限速 5 cm/s、误差 12 mm 以内不动、尺度夹在 0.5–2 倍）。

这套设计的动机很合理：绝对路径怕姿态（转手掌就变距离），相对路径怕漂（积分误差），
两边恰好互补。绝对路径的第二个来源（博客称为 EPnP，实为迭代式 PnP）不像掌宽那样
依赖单一跨度，21 个点的整体投影约束能吸收一部分姿态变化。

### 4.3 失败模式对照

| 场景 | Meta | PICO |
|---|---|---|
| 原地转手掌 | 21 点整体拟合，跨度变化被整体吸收；仍可能小幅漂 | PnP 分摊 + 相对路径主导 |
| 握拳/遮挡 | 拟合可能被闸门拒 → 退掌宽，整只手跳一下 | `min_finger_px` 等闸门把该路置为无效，另一路兜底 |
| 摄像头焦距不同 | `focal_length = 0.741`（68° FOV）写死，需改配置 | `fov_x_deg = 60.0`＋`calibration_constant`，同样是标定值 |
| 手贴到镜头 | 腕点 < 8 cm 时沿视线推回 8 cm，不判失败 | `min_real_distance_m = 0.1`，可能直接夹住 |

---

## 5. 21 → 26：拓扑一样，补点规则不一样

OpenXR 要 26 个关节，MediaPipe 给 21 个，缺的 5 个是四个掌骨和掌心。两家都补这 5 个，
但**补法不同**，而且这次是 PICO 说得更讲究。

Meta（`src/retargeting.py`）：

```python
positions[PALM]              = (lm[0] + lm[9])  / 2
positions[INDEX_METACARPAL]  = (lm[0] + lm[5])  / 2
positions[MIDDLE_METACARPAL] = (lm[0] + lm[9])  / 2   # 与 PALM 逐字节相同
positions[RING_METACARPAL]   = (lm[0] + lm[13]) / 2
positions[LITTLE_METACARPAL] = (lm[0] + lm[17]) / 2
```

全部取腕点与指根的中点，比例固定 0.5。副作用是 `PALM`(0) 和 `MIDDLE_METACARPAL`(11)
落在同一个位置——26 个关节只有 25 个独立位置。

PICO `[官方]`：

> 掌骨沿手腕到近节关节的连线按比例插入，掌心取中指掌骨与中指近节关节的中点。

两点差别：一是掌骨用「按比例」而不是 0.5，比例没公开；二是掌心不在腕→中指的连线上，
而是**中指掌骨与中指近节的中点**。这意味着 PICO 的 `PALM` 与 `MIDDLE_METACARPAL`
不会重合。

这是一个可以当场验证的预测：在 PICO Emulator 里读一帧 26 关节，比较
`HandJointType.PALM` 与 `MIDDLE_METACARPAL` 的位置——重合就是 Meta 那套中点法，
不重合就是 PICO 这套。

---

## 6. 朝向：一边写清楚了，一边没说

Meta 是构造的：`-Z` 指向远端，四指用掌面法线做 up-hint，拇指用自己的 hint（拇指不在掌平面里），
往下的关节**继承父关节的 x 轴**（屈伸轴），只把 z 重设为骨段方向再正交化。理由是握拳时
掌面法线导出的 roll 会翻 180°，蒙皮会拧。

PICO `[官方]` 只有一句"再根据相邻关节与掌部方向建立坐标轴、计算朝向"。没有细节可比，
不猜。

---

## 7. 减抖：频域低通 vs 一串闸门

Meta：1€ 滤波。`min_cutoff = 4`、`beta = 16`，深度方向单独一套（2/4），根部 `d_cutoff = 6`；
关键是把掌部参考点（腕 + 四个掌骨）与各关节的**相对位移**分开滤，再合成回去——这样手平移时
手指形状不会被拖，滤波强度还可以按速度自适应。预测位移上限 2 cm（根部 5 cm）。

PICO：不是滤波器，是**状态机加速率限制** `[conf]`：

```ini
[filters]   max_speed_mps = 0.8    max_accel_mps2 = 6.0    limit_jumps = false
[anchor]    smallest_k = 3    base_step_m = 0.0015    motion_gain = 0.05    ratio_thresh = 0.7
[motion_gate] enter_threshold = 0.1   exit_threshold = 0.02   history_frames = 4   cooldown_ms = 200
[z_gate]    z_threshold = 0.1
[hybrid]    max_wrist_speed = 0.9   max_palm_speed = 0.65   max_joint_speed = 1.0
            snap_sim_thresh = 0.15   snap_max_count = 50   calib_blend = 0.5
```

`[推断]`：`anchor` 那一组（`smallest_k=3`、`base_step_m=1.5mm`、`motion_gain=0.05`）看起来像
"用最小的 k 个尺度观测做稳健锚点，静止时按 1.5 mm 步进微调"——也就是**只在静止时收敛、
运动时放行**。而 `motion_gate` 的滞回（进 0.1 / 出 0.02）＋ `cooldown_ms=200` 是典型的手势
去抖；`snap_sim_thresh=0.15`、`snap_max_count=50` 则是"模拟深度跳变超过 15 cm 就吸附，
但最多 50 次"这种防跑飞的上限。

对比很清楚了：Meta 是**连续的、每帧都滤**；PICO 是**离散的、按状态决定准不准动**。
前者对抖动更平滑，后者对"手停住"这件事更狠。

---

## 8. 交互：模拟量 vs 事件

Meta 输出的是**连续量**：每根手指的 pinch strength ∈ [0,1]，拇指尖到食指尖的距离按掌长归一化，
0.22 掌长记为接触、0.75 记为张开，中间线性斜坡；图像 2D 间距与 26 关节 3D 间距各算一次，
**取更保守的那个**（手指只在两边都认为闭合时才算闭合）。输出结构刻意对齐
`XrHandTrackingAimStateFB`，运行时可以直接转发不用换算。

PICO `[conf]` 里是**事件分类器**，还有一套指针映射：

```ini
[pinch_classifier]
ready_threshold = 0.32      direct_pinch_threshold = 0.13   pinch_drop_threshold = 0.1
enable_z_gate = true        max_z_delta_ratio = 0.50
trend_window_ms = 320       fast_drop_ratio = 0.14
click_rise_ratio = 0.10     click_return_ratio = 0.72      click_window_ms = 650
long_press_stable_ms = 220  long_press_release_threshold = 0.30

[pointer_sensitivity]
multiplier = 1.1   dead_zone = 0.002   curve = 1.5
```

`[推断]`：这是给模拟器的"眼手模式"用的——捏合被拆成 ready → direct pinch → drop 三段，
带 320 ms 趋势窗和 z 门控（拇指在食指前方/后方超过 0.5 的比例就不算捏），
再派生出 click（快速下降又回升到 0.72 以内，650 ms 窗口）和 long press（稳定 220 ms），
最后用 `curve = 1.5` 的幂曲线把位移映射到屏幕指针，`dead_zone = 0.002` 消手抖。

这跟文档里那两个可调参数对得上：**注视点偏移倍数**（左右手映射到屏幕的灵敏度）和
**拖拽灵敏度**。也就是说 PICO 的 pinch 输出是给鼠标事件服务的，不是给应用读的模拟量。

---

## 9. 没拿到的部分（重要）

必须说清楚：上面 PICO 侧的分析里，**没有一条来自 PICO 的编排代码**。

`[字节]` 的证据是：

1. `libhand_landmarker.dll` 的导出表只有 MediaPipe / TFLite / glog 三类符号，没有 PICO 自己的函数；
2. 包里 459 个条目，我取下来逐个扫过 7 个可执行文件（`emulator.exe`、`qsn.exe`、`nimble_bridge.exe`、
   `emulator-check.exe`、`emulator-loginmanager.exe`、`emulator-pemessagebox.exe`、
   `emulator-nativeInfo.exe`）和这个 DLL，**没有任何一个引用** `mediapipe`、`libhand_landmarker`、
   `hand_depth_runtime` 这些字面量（唯一命中的字符串是硬件属性名 `hw.handtracking.enable`，
   `lib/hardware-properties.ini` 里写着它控制"是否显示手部追踪设置页"）；
3. DLL 的字符串里也找不到 `epnp`、`palm`、`pinch`、`XR_HAND_JOINT` 之类的痕迹。

所以包里那个 DLL 只是个**推理后端**：读写图片、跑 HandLandmarker、返回 21 + 21 个点。
把 21 点变成 26 关节、把像素变成米、做门控和纠偏的那一层，在别处——最大嫌疑是
`system-images/system.img`（6.0 版 11.8 GB，6.3 版 7.0 GB 的 GPT 里套着 6.5 GB `super.img`，
两次都没拆）。

`[conf]` 里有一条线索支持这个判断：`[debug] log_hand_frame_wire`。既然是 "wire"，
说明算完的帧要**发**给另一个进程（或另一个域），而不是在本地直接用。

于是本文的 PICO 部分，凡涉及具体算法行为的，都是**配置项和官方文档互相印证**得出的结论，
不是读代码读出来的。想更硬，只有两条路：装一次模拟器抓运行日志（`log_depth_debug`、
`log_hand_frame_wire`、`print_every_n` 都是现成的开关），或者啃 11.8 GB 的 system image。

---

## 10. 复现

不用下 4.7 GB。ZIP64 的中央目录在文件末尾，`Range` 读最后 64 KB 拿到偏移，再按偏移
取三个条目，全程 4 MB：

```bash
python tools/fetch_pico.py --list                       # 6.3，默认
python tools/fetch_pico.py --version 6.0 --list
python tools/fetch_pico.py handtracking/hand_depth_runtime.conf \
                          handtracking/hand_detector.onnx \
                          handtracking/hand_landmarks_detector.onnx \
                          handtracking/hand_landmarker.task \
                          handtracking/libhand_landmarker.dll
python tools/pico_dump.py --root .pico-raw             # 重新生成 pico/ 下的文本证据
```

脚本处理了四件容易踩的事：ZIP64 与经典 EOCD 两种中央目录（6.3 的包不到 4 GB，没有 ZIP64 记录）、
扩展字段里被 0xFFFFFFFF 顶掉的偏移、deflate 的 `-15` 窗口、以及 CDN 偶发的短读重试。

证据文件：

```
pico/conf/hand_depth_runtime.conf    PICO 发的运行时配置，原文
pico/models/models.txt               五个文件的哈希，与 Meta / 上游对照
pico/models/onnx-*.txt               两个 ONNX 模型的输入输出与算子分布
pico/binary/exports.txt              libhand_landmarker.dll 导出表分组
pico/binary/imports.txt              导入表（onnxruntime.dll 在这里）
pico/binary/mediapipe-sources.txt    206 个源文件路径，只有 1 个非上游
pico/binary/strings-onnx.txt         ONNX / DirectML 相关字符串与报错原文
pico/binary/host-apps.txt            emulator.exe / qsn.exe / nimble_bridge.exe
pico/src/                            重建的接口头文件、两处 proto 改动
evidence/pico/*                      6.0 版的早期取证（保留）
```

---

## 11. 一句话

两家用同一个模型、同一套 21 点，Meta 选择"每帧解一次绝对几何、失败就退、再滤"，
PICO 选择"绝对与差分两路互备、按姿态仲裁、靠门控和限速稳住"。
前者更像一个测地学的解算器，后者更像一个懂"人什么时候不动"的状态机。
