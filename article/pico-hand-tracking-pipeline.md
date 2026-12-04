# PICO Emulator 摄像头手部追踪：一帧的完整路径

本文按数据流顺序拆解 PICO Emulator 6.3 的单目 RGB 手部追踪，重点在深度解算，
尤其是几何位姿那一路（`cv::solvePnP`）。所有参数来自包内
`handtracking/hand_depth_runtime.conf`，A 段结构来自 `handtracking/libhand_landmarker.dll`，
B 段的调用点来自 guest 里的 `libopenmr-backend.so`——三者都是逐字节可核对的。

> **勘误（2026-12-04）**：本文此前把几何路写成 EPnP（`SOLVEPNP_EPNP`），依据是
> 二进制里的断言串和 `EOperatorType=27`。把 `libopenmr-backend.so` 取出来反编译后，
> 这条判断被代码否掉了：真正的调用点传 `flags = 0`，也就是 `SOLVEPNP_ITERATIVE`，
> **整条链上没有 EPnP**。4.2 与 4.2.1 已按代码重写，4.2.2 记录原推断错在哪。
> 算子编号也从 27 更正为 **13**。

证据标记：

- `[conf]` —— `hand_depth_runtime.conf` 里的键与值，原文可查；
- `[dll]` —— `libhand_landmarker.dll` 的导出表、字符串、反汇编；
- `[so]` —— guest 里 `libopenmr-backend.so` 的符号、反汇编、反编译；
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
| A. 推理 | Windows，`qsn.exe` 的 `QnnRpcOnnxPipe` + `lib64/onnx/directml/onnxruntime.dll`，模型取包内 `handtracking/*.onnx` | 一帧 RGB → 21 image landmarks + 21 world landmarks + handedness + presence |
| B. 解算 | guest（`system.img` 里的 `MRService` / `OpenMR` 组件） | 上述 42 个点 → 深度 → 26 关节位姿 |

A 段有 A 级证据。B 段的**调用点**也已经找到，而且能读到实参：guest 的
`system.img → super → ext4 → OpenMR.apk → lib/arm64-v8a/libopenmr-backend.so` 里，
`OpenMR::DataPipeline::OperatorSolvePnP`（`EOperatorType = 13`，模板参数 `<13,3,2>`）
唯一一次调用 `cv::solvePnP`，`flags = 0`、`distCoeffs = noArray()`
（见 4.2.1）。但**这几个 Mat 里装的是哪组点、结果怎么融合**仍然只有 `[conf]`
与 `[article]`，那部分标 `[推断]`。

### 0.1 它到底在哪台机器上执行

先说一件容易被绕过的事：Windows 从来不加载 `libopenmr-backend.so`，也没法加载——它是
AArch64 的 ELF，宿主加载器不认这个格式。它也不是"在 x86 上模拟 ARM"，因为**这个模拟器的
guest 本身就是 x86_64**：

| 元数据 | 值 |
|---|---|
| `source.properties` | `SystemImage.Abi=x86_64`，API 36 |
| `package.xml` | `<abi>x86_64</abi>` |
| `build.prop` | `ro.product.cpu.abi=x86_64`、`ro.build.flavor=picosdk_spaceos_x86_64-user` |
| `emulator-build.info` | `SmartBuild-...-emulator-x86_64-v2` |

`qsn.exe` 里能读到 `WHPX` 与 `AEHD`，`haxm` 已归零，说明走硬件虚拟化，指令直接执行。
（`emulator.exe` 仍是标准 AOSP 启动器，`C:/emu/external/qemu/android/emulator/main-emulator.cpp`；
本包没有 `qemu\` 目录，引擎就是同级的 `qsn.exe`。）

那 arm64 的库靠什么跑？guest 里装了 Intel Houdini：

```
vendor.img:  ro.dalvik.vm.native.bridge=libhoudini.so
             ro.dalvik.vm.isa.arm=x86
             ro.vendor.enable.native.bridge.exec64=1 → 注册 /proc/sys/fs/binfmt_misc
             device/generic/goldfish/sepolicy/houdini/property_contexts
build.prop:  ro.system.product.cpu.abilist=x86_64,arm64-v8a
```

`OpenMR.apk` 只发 `lib/arm64-v8a/` 一份（13 个库，没有 `lib/x86_64/`），Android 于是把该
进程的主 ABI 判成 arm64，进程在 `libhoudini64.so` 下启动，linker 照常加载 ELF，指令逐条翻成
x86_64。**这就是"x86 上跑 arm64 .so"的那一层，它在 guest 里，不在 Windows 里。**

### 0.2 跨过 Windows 边界的只有一条管道

guest 与宿主之间只剩虚拟硬件。这条链上用的是 PICO 自己加的一个 pipe：

```
guest:  libQnnHtp.so → qnn_rpc_client → pipe 名 "qnn-rpc-onnx"
        /dev/goldfish_pipe ＋ /dev/goldfish_address_space（张量走共享内存）
host :  qsn.exe 里的 QnnRpcOnnxPipe.cpp → onnxruntime.dll（DML / CUDA / CPU）
        模型缓存键 %016llx_%zu（模型哈希 + 长度）
```

两边的字符串一一咬合：guest 有 `qnn_rpc_client`、`pipe:qnn-rpc-onnx`、
`QNN_RPC_ONNX_PROVIDERS`、`QNN_RPC_ONNX_AUTO_LAYOUT_COMPAT name=%s dims=[1,3,%u,%u]`；
宿主有 `QnnRpcOnnxPipe.cpp`、`QNN_RPC_ONNX_ORT_LIB`、`QNN_RPC_ONNX_EP`、
`\onnx\directml\onnxruntime.dll`、`f32_hwc_rgb_to_chw`。

所以分工是：**模型推理在宿主 GPU 上跑（DML），图与几何在 guest 里跑（arm64 → houdini）。**
`solvePnP` 属于后者。完整证据见 `pico/binary/host-guest-bridge.txt`。

两处仍然存疑，一并记在那里：模型字节怎么到宿主（两边都没有指向对方的路径字面量），
以及 `libhand_landmarker.dll` 由谁 `LoadLibrary`（三个 exe 里对它的引用数都是 0）。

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
│  ④ 两路深度：PnP 位姿（几何） + 掌部投影尺寸（统计）         │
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

  这一条很重要：**PnP 解出的深度与 f 成正比**，f 错 10%，z 就错 10%。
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
这两句话决定了下一节 PnP 的输入怎么用。

**关键点：world landmarks 是模型"想"出来的米制手型，不是测量值。**
它的绝对尺度继承自训练数据里的人手尺寸先验，因此 PnP 解出来的平移也是"按模型手上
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

### 4.2 几何那一路：`cv::solvePnP` 在算什么

输入三样东西：

- **3D 模型点** `p_i`（i = 1..21）：world landmarks，单位米、手部几何中心为原点；
- **2D 观测点** `u_i`：image landmarks 乘上画面宽高，得到像素坐标；
- **内参** `K`：由上游节点算好、以 Mat 形式传进算子（`ops[2]`，见 4.2.1），
  数值上应等于 `fov_x_deg = 60` 反推的 `f_px = 1108.5`、主点取画面中心 `[推断]`；
  畸变系数传 `noArray()`，等于按零畸变算。

要解的是经典 PnP——找 `R`、`t`，让重投影落点贴近观测：

```
min Σ_i || π(K (R p_i + t)) − u_i ||²        π 为透视除法
```

`[so]` 里这次调用是 `cv::solvePnP(objectPoints, imagePoints, cameraMatrix,
noArray(), rvec, tvec, false, 0)`，两个布尔/整型实参都是硬编码的 0：

- `useExtrinsicGuess = false` —— 不接受外部初值，位姿从零算起；
- `flags = 0` —— 即 `SOLVEPNP_ITERATIVE`，**迭代法**。

迭代法在 OpenCV 里的意思很具体：先构造一个闭式初值，再用 Levenberg-Marquardt 最小化
重投影误差。初值按点集是否共面分两条：非共面走 DLT（把投影方程线性化求 `P` 矩阵，
再从 `P` 里剥出 `K`、`R`、`t`），共面或近共面走单应分解（`findHomography` 得 `H`，
再用 `decomposeHomographyMat` 拆出若干组候选位姿）。之后 LM 在 6 个参数
（`rvec` 3 个 + `tvec` 3 个）上迭代，残差是 21 个点 × 2 = 42 个分量，超定 7 倍，
一般十几次迭代内收敛。

`t_z` 就是手部几何中心到相机的深度，也就是这一路的输出。

`[so]` 的符号分布和这个结构对得上：`cv::solvePnP`（本地定义 `0x6973ac`）转发给
`cv::solvePnPGeneric`（`0x6975e4`），同一镜像里 `findHomography`（三处重载）、
`decomposeHomographyMat`、`Rodrigues`、`projectPoints`、`solvePnPRefineLM` 全部在。
函数体内部没有逐条跟（`solvePnPGeneric` 有 7.4 KB），这条"初值 + LM"的路径是
OpenCV 的公开行为，加符号旁证，标 `[推断]`。

顺带一个和 Windows 侧容易混的点：这份 OpenCV 不是 3.4，而是 **4.12.0**
（`getBuildInformation` 原文 `General configuration for OpenCV 4.12.0`，
Version control `17f060be-dirty`，构建时间 `2026-10-28`）。它来自 CMake FetchContent
依赖 `openmr_opencv_source`，源路径是
`/Users/bytedance/Repositories/OpenMR/app/.cxx/RelWithDebInfo/65314n3u/arm64-v8a/_deps/openmr_opencv_source-src/`。
`libhand_landmarker.dll` 里静态链的那份才是 3.4.11，两者不是同一套。

### 4.2.1 实现落在哪：`OperatorSolvePnP`，`EOperatorType = 13`

在 Windows 包（103 个 DLL + 3 个 exe）里搜 `epnp` / `EPnP` / `solvePnP` /
`SOLVEPNP`，命中 **0**。`libhand_landmarker.dll` 确实静态链接了 OpenCV 3.4.11 的
world 构建（build info 里 `To be built:` 列了 calib3d），但按需链接只拉进了 `core`
（27 个源文件路径）与 `imgproc`（5 个），**calib3d 的目标文件没有进来**。

调用点在 guest 的 APK 里。定位链条是：

```
system.img (6.98 GB, raw)
  └ GPT  →  0x200000 起是 super（LP 元数据，非 sparse）
      └ ext4 逻辑分区 product
          └ /priv-app/OpenMR/OpenMR.apk
              └ lib/arm64-v8a/libopenmr-backend.so
```

取出来的文件 10,592,040 字节，ELF64 AArch64 `ET_DYN`，27 个节区、6.7 MB `.text`、
9,187 个动态符号，sha256 前缀 `cbeaef4971554b75`。

> 一个踩过的坑：先前按 `0x132D84000` 直接切 system.img 得到的"同一份 .so"其实是坏的。
> APK 在 ext4 上不连续，切出来的字节 CRC 对不上（`0xf9b0450b` vs 头部写的 `0x103dc352`），
> 节表读出来全是零、`.dynamic` 解析成乱码。必须走一遍文件系统拿真文件。

拿到真文件后，`[so]` 的四条证据串成一条链：

1. 有 `typeinfo for Operator_OpenCVWrapper<(EOperatorType)13, 3, 2>` 这个模板实例
   （`0x9db338`）。它的 vtable（`0x9db298`）布局很规整，第 3/5/7 槽是三个只有两条
   指令的小函数：

   ```
   [2] 0x446194  mov w0,#3 ; ret       getNumInputs()   → 3
   [4] 0x44632c  mov w0,#2 ; ret       getNumOutputs()  → 2
   [6] 0x44647c  mov w0,#0xd ; ret     getType()        → 13
   ```

   同一套槽位在 `<27,1,1>` 上返回 1/1/0x1b，在 `<34,1,3>` 上返回 1/3/0x22。
   **算子编号本身就是从 `getType()` 读出来的，不是猜的。**
2. `0x44619c` 是它的 `computeInternal`：整段只有一个 `bl`，调的是 PLT 桩
   `0x9c9b80`，也就是"取存下来的 `std::function` 再调用"。算法本体不在这个函数里，
   而是被塞进来的可调用对象。
3. 该可调用对象就是 `OperatorFactory::create` 在 `case 13` 里装的那个 lambda
   （`0x43f090` 附近的块；它先校验 config 为空）。lambda 的类型名里直接写着签名
   `void(array<shared_ptr<Tensor>, 3>, array<shared_ptr<Tensor>, 2>)`——3 进 2 出，
   与 PnP 完全一致；它的 vtable（`0x9db1b8`）里槽 `0x9db1f8` 存着 `0x445718`
   （一条 `R_AARCH64_RELATIVE` 重定位，加载时才填，所以静态反汇编里搜不到 `bl`）。
4. `0x445718` 里，全库唯一一处 `cv::solvePnP` 调用在 `0x4458b8`。

反编译出来的骨架（Ghidra 12.1.2，ET_DYN 的 image base 是 `0x100000`，地址要加偏移）：

```c
// OperatorSolvePnP::compute(ops[3], results[2])
InputArray objectPoints = tryAsCVInputArray(ops[0], "OperatorSolvePnP");
InputArray imagePoints  = tryAsCVInputArray(ops[1], "OperatorSolvePnP");
InputArray cameraMatrix = /* ops[2]，必须是 Tensor_Mat，
                             否则抛 "operand 2 is not a Mat tensor" */;
OutputArray rvec = results[0], tvec = results[1];

solvePnP(objectPoints, imagePoints, cameraMatrix, cv::noArray(),  // distCoeffs 空
         rvec, tvec, /*useExtrinsicGuess=*/false, /*flags=*/0);
```

对应汇编是两句清寄存器：`0x4458b0: mov w6, wzr`（第 7 个实参）与
`0x4458b4: mov w7, wzr`（第 8 个实参）。两个 0 都是编译期写死的，不受 `[conf]` 影响。

`ops[2]` 的类型检查说明内参在这张数据流图里是**上游节点算好传下来的 Mat**，
而不是算子自己按 `fov_x_deg` 现算——60° 那个假设大概在上游的 `UV2Cam` 或相机初始化里，
这一点还没追到。

另外两个算子编号要一起记住：`Operator_OpenCVWrapper<27,1,1>` 是一进一出
（更像 `Rodrigues` 或某种点变换），`<34,1,3>` 是一进三出。把 27 当成 solvePnP
是早前的误判，起因见下节。

### 4.2.2 之前为什么写成 EPnP，那个推断错在哪

原推断是三段串联：

```
libeffect.so 里的断言串 "flags must be one of SOLVEPNP_ITERATIVE and SOLVEPNP_EPNP"
   → 库里两种都支持，那么大概用的是 EPnP（迭代法"精度低"，EPnP"更快更稳"）
   → 又在 system.img 里看到 Operator_OpenCVWrapper<27,1,1>
   → 认定 27 就是 solvePnP，EPnP 就是它的 flag
```

三处都站不住：

- **断言串只说明库支持哪几种，不说明调用方传哪一种。** 那是 `solvepnp.cpp` 里的参数
  合法性检查，任何 flag 取值错误都会打到它；它出现在二进制里恰恰因为它是"兜底报错"。
- **`<27,1,1>` 一对进一对出，装不下 PnP。** PnP 至少 3 进 2 出。
- **"迭代法精度低"这个前提本身是错的。** `SOLVEPNP_ITERATIVE` 是"闭式初值 + LM
  精修重投影误差"，在点数足够、模型点可信时通常是这一族里最准的；EPnP 的优势是
  没有初值依赖、O(n) 闭式，适合 RANSAC 内部反复调用。手部只有 21 个点、又没有外点，
  选迭代法反而合理。

顺带把 EPnP 的样子记一下，免得以后又认错。它是"先线性化、再解二次约束"的四步：

1. 在模型点集上取 4 个虚拟控制点：质心 `c1`，加上协方差矩阵三个特征向量按
   `sqrt(λ_k)` 伸缩得到的 `c2..c4`；
2. 每个模型点写成控制点的重心坐标 `p_i = Σ_j α_ij c_j`（`Σ_j α_ij = 1`）；
3. 把透视投影两边乘 `z` 线性化，21 点给出 42 个方程、12 个未知量（4 个控制点在相机系
   的坐标），解 `M x = 0` 的零空间；
4. 零空间系数 `β` 由"控制点间距在模型系与相机系一致"这组二次约束定，用
   Gauss-Newton 迭代，最后对两组控制点做绝对定向（Umeyama）得到 `R, t`。

特征很明显：**不需要初值、不迭代重投影、共面时退化成 3 维零空间**。

判据不在这些特征上，而在那两句 `mov wN, wzr`：`flags` 编译期就写死为 0，
`solvePnPGeneric` 里 `case SOLVEPNP_EPNP` 那个分支永远进不去。旁证是这个二进制中
calib3d 的 `__FILE__` 只有 12 个，`epnp.cpp` 不在其中：

```
solvepnp  sqpnp  ippe  p3p  ap3p  levmarq
homography_decomp  calibration_base  compat_ptsetreg
fundam  ptsetreg  triangulate
```

而且搜 `epnp` 唯一命中的字节串其实是 `solv`**`epnp`**`.cpp` 里的子串，不是文件名。

还有一处此前被误当成证据的地方：`libeffect.so`（偏移 `0x136B8000`，SONAME 明确）
自带一份 mobilecv2 calib3d，里面那句
`The flags argument must be one of SOLVEPNP_ITERATIVE and SOLVEPNP_EPNP` 在
`0x13FC02AD`。那是字节跳动特效 SDK 给滤镜/贴纸用的副本，与手部无关；它的源路径是
`/Users/bytedance/mobilecv/...`，和 openmr 这份 4.12.0 也不是同一套。

教训写在 `pico/binary/guest-solvepnp.txt` 里：**能证明"库支持什么"的字节，
不能用来证明"调用方用了什么"；只有调用点的实参装载和分支跳转能。**

### 4.3 为什么这一路的深度"可信但会偏"

三个性质决定了它在工程上的用法：

1. **尺度是模型给的。** PnP 解的是刚体变换，不允许缩放。如果 world landmarks
   那只手比真手大 5%，`t` 就比真实距离近 5%。所以它稳定、不抖，但有一个系统性偏差。
2. **对姿态不敏感。** 这是它相对"数像素"的唯一优势：手掌转 90°，各点投影长度
   全变，但 `R` 吸收了旋转，`t` 基本不动。`[article]` 里"把姿态纳入距离解算"那段
   演示说的就是这件事。
3. **近共面时条件很差。** 手部 21 个点近似共面（掌部尤其）。迭代法在这种输入上
   走单应分解给初值，而平面目标本身存在两组都能解释投影的位姿（经典的平面位姿二义性），
   深度方向的可分辨性最弱——**轻微的关键点噪声会被放大成显著的前后跳动**。
   这正是 `[conf]` 里 `z_gate`、`edge_trend`、`abs_fix` 存在的理由。

还有一个隐含前提：`world landmarks` 与 `image landmarks` 必须一一对应且同姿态。
模型在遮挡、手指重叠时给出的是"猜"的世界点，此时 PnP 的 `R` 会去迁就一个不存在的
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
z = w · z_pnp + (1 − w) · z_palm      , 两路均有效，w 疑似 0.5
z = z_pnp                             , 掌宽路无效（尺寸超出 [0.1, 0.6] 或 L_px 过小）
z = z_palm                            , PnP 退化（近共面 + 重投影残差超限）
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
        绝对路可信  →  用 PnP / 掌宽（融合）给出的 z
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

这一整套的存在，等价于承认：**绝对路（PnP 与掌宽）各有系统偏差、差分路有累积漂移，
三者都不能单独用。**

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
| 深度 | 21 点针孔拟合，两遍 `lstsq`（第二遍按 `1/max(z,0.02)` 加权），失败才退掌宽，**互斥** | `solvePnP`（ITERATIVE）+ 掌宽**融合**，另有差分路与仲裁 |
| 姿态对深度的影响 | 由整体拟合吸收 | 由 PnP 的 `R` 吸收；差分路另有免疫机制 |
| 21→26 | 掌骨取腕点与指根中点；`PALM = MIDDLE_METACARPAL`，实际 25 个独立位置 | 掌骨按比例插入；`PALM` 取中点，26 个独立位置 |
| 减抖 | 1€ 滤波（4/16/2/4/6 Hz），掌部参考点与相对位移分开滤 | 速率/加速度上限 + anchor 死区 + 三道 gate + snap |
| 捏合 | 模拟量 `[0,1]`，0.22–0.75 掌长斜坡，2D/3D 取保守 | 离散状态机 + 320 ms 趋势 + z 门 + click/long press |
| 交付 | gRPC sidecar，端口 33797 | 进程内 DLL + conf，经 `qnn-rpc-onnx` pipe 供 guest |

一句话：**Meta 每帧解一次绝对几何再滤波；PICO 用两路绝对 + 一路差分互备，
靠仲裁选路、靠限速和门控压噪。** 面对"转手掌污染投影尺寸"这个共同敌人，
Meta 用 21 点整体拟合吸收，PICO 用 PnP 分担 + 差分兜底。

两边其实用了同一种数学：Meta 那侧是"自写 Gauss-Newton 拟合 2 个旋转 + 3 平移"，
PICO 这侧是"OpenCV 的 ITERATIVE，单应/DLT 给初值 + LM"。差别不在解法，而在
**PICO 把求解器外包给了 OpenCV，还叠了两路绝对、一路差分和一套仲裁**——
工程复杂度换鲁棒性。

---

## 11. 还没定下来的参数

诚实列出，避免把推断当结论：

| 参数 | 位置 | 为什么没定 |
|---|---|---|
| `calibration_constant = 0.123` 的量纲 | `[depth_model]` | 当掌宽用会偏大 45%，可能是等效长度或归一化值 |
| `depth_ratio = 2.0` | `[depth_model]` | 与 `sim_distance_to_depth_slope` 同名同值，无法区分作用点 |
| 融合权重 `w` | `[article]` "固定比例" | `calib_blend = 0.5` 可能是它，也可能属于 `abs_fix` |
| 掌骨插入比例 `s` | 无 | conf 里没有，应为硬编码 |
| PnP 的重投影/LM 终止阈值 | 无 | 走 OpenCV 默认 `TermCriteria`，算子没有暴露参数 |
| 26 关节最终由谁组装 | 无 | Windows 包里没有读取 conf 的代码 |

已经定下来两项：

1. **几何路的实现在 guest 的 `libopenmr-backend.so`**，算子
   `OperatorSolvePnP` = `EOperatorType 13`（`<13,3,2>`），调用
   `cv::solvePnP(..., flags = 0)`，也就是 `SOLVEPNP_ITERATIVE`；
   内参是上游传下来的 Mat，`distCoeffs` 为空。见 4.2.1。
2. **不是 EPnP。** 早前的判断来自断言串和 `<27,1,1>` 的误认，已被代码否掉，见 4.2.2。

`system.img` 已经拆开了：GPT → super（LP 元数据）→ ext4 `product` 分区 →
`OpenMR.apk` → `lib/arm64-v8a/*.so`。但 `hand_depth_runtime.conf` 的键还没
对应到具体函数——那需要顺着 `OpenMR.apk` 里的 dex / native 初始化看这张数据流图
是怎么被读配置建起来的，这是下一步。在那之前，第 4～9 节的公式仍是按参数名与数值
关系重建的，能解释现象，但**不是从源码抄出来的**。
