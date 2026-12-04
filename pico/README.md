# PICO Emulator 手部追踪：证据包

这个目录是 `article/pico-vs-meta-hand-tracking.md` 第 2、3 节背后的原始材料。文章写的时候手上只有 6.0.0 的包，
后来拿到 6.3.0（`pico_emulator_20261201_v6.3.0_win.zip`，构建于 2026-12-02），其中一个结论要改：
**6.0 是 TFLite/XNNPACK 跑 `hand_landmarker.task`；6.3 在同一套 MediaPipe 图里换成了 ONNX Runtime + DirectML，
模型也换成了两个 `.onnx`。**

## 先确定它跑在哪

`libopenmr-backend.so` 是 AArch64 的 ELF，Windows 不会也不能加载它。这个模拟器的 guest 本身是
**x86_64**（`SystemImage.Abi=x86_64`、`ro.product.cpu.abi=x86_64`），arm64 的库靠 guest 内的
Intel Houdini（`ro.dalvik.vm.native.bridge=libhoudini.so`）逐条翻译执行。跨出 Windows 边界的
只有一条 goldfish pipe，名字 `qnn-rpc-onnx`，宿主侧由 `qsn.exe` 的 `QnnRpcOnnxPipe` 接住，
用 `lib64/onnx/directml/onnxruntime.dll` 跑模型。

所以分工是：**推理在宿主 GPU 上跑，图与几何（含 `solvePnP`）在 guest 里跑。**
取证见 `binary/host-guest-bridge.txt`。

## 结论，按证据强度分三级

### A 级：二进制自己说的（可逐条 grep）

| 事实 | 出处 |
|---|---|
| `libhand_landmarker.dll` 导入 `onnxruntime.dll` | `binary/imports.txt` |
| 导出表仍是 30 个 `Mp*`、13 个 `TfLite*`、158 个 glog 符号——**mp 任务 API 一个没动** | `binary/exports.txt` |
| 新增节点类 `InferenceCalculatorOnnxDirectml` / `…Impl`，注册名 `OnnxDirectml` | `binary/strings-onnx.txt` |
| 委托名 `mediapipe_onnx_directml`，即可用 `BaseOptions.Delegate` 选中该后端 | `binary/strings-onnx.txt` |
| 给 `HandDetectorGraphOptions` 与 `HandLandmarksDetectorGraphOptions` 各加了 `onnx_model_path` | `src/graph_options.patch` |
| 全库只有 **1 个**非上游源文件：`mediapipe/calculators/tensor/inference_calculator_onnx_directml.cc` | `binary/mediapipe-sources.txt` |
| 其余 **205 个** MediaPipe 路径与 `google-ai-edge/mediapipe` 上游逐字对应 | 同上 |
| 宿主侧 `qsn.exe` 有 `qnn-rpc-onnx: failed to preload handtracking DML runtime` | `binary/host-apps.txt` |
| `emulator.exe` 只认识特性开关 `hw.handtracking.enable` | 同上 |

也就是说：**PICO 没有重写算法，只换掉了推理后端**——MediaPipe 的 palm 检测 + 关键点两阶段图照用，
把 TFLite 的 `InferenceCalculator` 换成一个用 ONNX Runtime DirectML 执行、接口不变的节点。

### B 级：模型结构（可独立解析验证）

| 文件 | 结构 | 对应上游 |
|---|---|---|
| `hand_detector.onnx` | 输入 `1×192×192×3`；输出 `1×2016×18` + `1×2016×1`；`tf2onnx 1.17.0`；opset 17 | `palm_detection_full`（2016 anchors） |
| `hand_landmarks_detector.onnx` | 输入 `1×224×224×3`；输出 `63` + `1` + `1` + `63` | `hand_landmark_full`（屏幕 21×3、手性、存在、世界 21×3） |
| `hand_landmarker.task` | 7,819,105 B，`sha256 fbc2a300…` | **与 Meta 发的、Google 上游 `float16/1` 逐字节相同** |
| `hand_depth_runtime.conf` | 2,865 B | **与 6.0 逐字节相同**（`sha256 41949aa5…`） |

`models/models.txt` 有全部哈希；`models/onnx-*.txt` 是解析结果。

两点值得单独说：

1. **同一个 `.task` 还在包里。** 说明 `onnx_model_path` 是"另给一条路"，不给就退回 TFLite——这解释了为什么
   `Mp*` 导出和 `.task` 都没被删。
2. **`hand_depth_runtime.conf` 在 6.0 和 6.3 之间一个字节都没变。** 深度那套 `abs_fix` / `edge_trend` / hybrid
   仲裁的参数没被动过，换的只是关键点推理的执行方式。这反过来支持文章 4.2 节的读法：深度策略是独立于模型后端的。

### C 级：推断（明确标出来）

- 21 → 26 关节的重定向、PnP 之外的几何修正，**不在 Windows 侧**。`system.img` 已经拆开
  （GPT → super → ext4 `product` → `OpenMR.apk`），几何路的算子也定位到了
  `OperatorSolvePnP`（`EOperatorType 13`）；见 `binary/guest-solvepnp.txt`。
- 但"26 关节由谁组装"仍是未验证项：算子图能读出来，建图的那段代码（dex + `OperatorFactory`
  的调用方）还没看。文章第 9 节保留原判断。

## 与 Meta 的差别，改一行

| | Meta XR Simulator | PICO Emulator 6.3 |
|---|---|---|
| 关键点模型 | `hand_landmarker.task`（TFLite，MediaPipe Tasks） | 同一个 `.task` **加上** `hand_detector.onnx` + `hand_landmarks_detector.onnx` |
| 推理执行 | TFLite / XNNPACK，CPU | ONNX Runtime，**DirectML**（`qsn.exe` 里还有 CUDA EP 的探测与失败回退） |
| 图结构 | MediaPipe `HandLandmarkerGraph` | 同一张图，仅 inference 节点替换 |
| 深度的来源 | 自己拟合 21 个点 | 自己标定掌宽 + 差分/绝对双路（配置与 6.0 相同） |

一句话的更新：**模型是同一批，图是同一张，执行器不是同一个。** 差异不在"用什么算法找手"，
而在"用什么把模型跑起来"，以及模型之后那层几何处理。

## 目录

```
pico/
  conf/hand_depth_runtime.conf          运行时全部参数（原文，2865 B）
  models/models.txt                     五个文件的哈希与上游对照
  models/onnx-hand_detector.txt         解析出的图结构
  models/onnx-hand_landmarks_detector.txt
  binary/exports.txt                    PE 导出表，按 Mp*/TfLite*/glog 分组
  binary/imports.txt                    PE 导入表（onnxruntime.dll 在这里）
  binary/mediapipe-sources.txt          206 个 __FILE__ 路径，1 个非上游
  binary/strings-onnx.txt               ONNX / DirectML 相关字符串与错误消息
  binary/host-apps.txt                  emulator.exe / qsn.exe / nimble_bridge.exe
  binary/host-guest-bridge.txt          执行栈：x86_64 guest + Houdini + qnn-rpc-onnx pipe
  binary/guest-solvepnp.txt             guest 侧 solvePnP 调用点取证（原 guest-epnp.txt）
  src/inference_calculator_onnx_directml.h   重建的接口（不是反编译产物）
  src/graph_options.patch                    两处 proto 改动
```

## 复现

不需要下 3 GB。整个证据层只用到包内 5 个文件（约 23 MB 解压后）：

```
python tools/fetch_pico.py --list                       # 列出手部追踪相关条目
python tools/fetch_pico.py handtracking/hand_detector.onnx
python tools/pico_dump.py --root .pico-raw/v6.3         # 重新生成 pico/ 下所有文本
python tools/pico_onnxinfo.py <model.onnx>              # 单独看一个模型的结构
```

`fetch_pico.py` 用 HTTP Range 读 ZIP64 中央目录，只取需要的那几个条目。

## 边界

- `src/inference_calculator_onnx_directml.h` 的类型名、错误字符串、端口契约来自二进制；**函数体是重建的**，
  文件头写明了每条声明的出处（`[sym]` / `[str]` / `[file]` / `[call]`）。
- proto 字段号没恢复出来，patch 里写的是 `<unrecovered>`。
- 没有反汇编。要拿到真正的控制流，需要 IDA/Ghidra 打开这个 10.6 MB 的 DLL，定位
  `InferenceCalculatorOnnxDirectmlImpl::Process`。
