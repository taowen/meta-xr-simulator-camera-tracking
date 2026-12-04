# NOTICE

## 这是什么

本仓库是对 **Meta XR Simulator v207.1 for Windows** 中随附的 `webcam_tracking_server.exe` 的独立技术分析。它不隶属于 Meta，也未获 Meta 授权或认可。分析对象是用户在自己机器上安装的软件副本。

## 不包含什么

- **不含** `webcam_tracking_server.exe`、`SIMULATOR.dll` 或任何其他 Meta 二进制文件。
- **不含** `hand_landmarker.task` / `face_landmarker.task` 模型文件。

`tools/extract.py` 只是从**你本地的安装目录**读取你自己的副本，解包到 `build/`（已 gitignore）。要复现，你必须自己持有该授权副本。

## `src/` 里有什么

`src/` 是 `server` 包的**机器反编译结果**，由 [tools/decompile.py](tools/decompile.py) 从解包出的字节码生成（流程与已知缺陷见 [src/README.md](src/README.md)）。它不是 Meta 的原始源码，也不保证语义等价：15 个模块里 5 个能通过 Python 语法解析，其余在推导式、`with`、`try` 嵌套等处有明确标注的残缺。

保留它的理由是**可核查性**：文中每条结论都要能落回具体代码，而读函数体比读指令表更直接。同样内容的指令级证据在 `evidence/`，两者可以互相校验。

如果这种尺度不合适，见文末的移除请求。

## 包含什么，以及为什么

`evidence/` 下是**函数级的字节码节选**，仅覆盖文中每条结论所需的那些行，用途是评论与说明（commentary / criticism）——一个可核查的断言必须能追溯到证据，否则它只是猜测。`article/` 里的 Python 片段是**根据字节码转写的等价形态**，不是 Meta 的原文：变量名、排版、注释均为转写产物。

`evidence/inventory/pyz-modules.txt` 是模块名清单，`evidence/strings/` 是字符串常量，属事实性元数据。

这些节选**不能**用来重建可用实现：`dis` 输出已被线性化，缺少源码结构，也没有任何模块能从中拼装出来。

## `pico/` 里有什么

PICO Emulator 一侧**没有可反编译的字节码**：`libhand_landmarker.dll` 是静态链接的 MSVC 原生库。因此 `pico/` 里是三类东西：

1. **二进制自述的事实**——PE 导入导出表、`__FILE__` 路径清单、日志与断言字符串。这是"这个 DLL 由哪些源文件编译而成、它自己承认什么前提条件"的直接记录，属事实性元数据。
2. **模型结构**——两个 ONNX 文件的输入输出形状与算子分布，由仓库自带的解析器从文件头读出，不涉及权重内容。
3. **重建的接口**（`pico/src/`）——类型名取自导出符号，前置条件取自字符串，**函数体是重建的而非反编译的**，文件头逐条标注了出处。它不是 PICO 的源码，也不能编译出行为等价的实现。

仓库不含 PICO 分发的任何二进制或模型文件；`tools/fetch_pico.py` 只从公开 CDN 按需读取，落在 `.pico-raw/`（已 gitignore）。

## 归属

- `webcam_tracking_server.exe`、`SIMULATOR.dll`、`.task` 模型及其中的代码与文本，版权归 **Meta Platforms, Inc.** 所有。
- PICO Emulator 分发的 `libhand_landmarker.dll`、`hand_detector.onnx`、`hand_landmarks_detector.onnx`、`hand_depth_runtime.conf` 版权归 **PICO（字节跳动）** 所有；本仓库只记录哈希与结构，不分发文件。
- MediaPipe 模型来自 Google，见 [MediaPipe Models](https://developers.google.com/mediapipe/solutions) 的许可条款；本仓库只比对哈希，不分发文件。
- `tools/` 下的脚本是本仓库作者的原创代码，按 [MIT](LICENSE) 授权。
- 解包使用的 [pyinstxtractor](https://github.com/extremecoders-re/pyinstxtractor) 不在本仓库内，运行时按固定 commit 下载，遵循其自身许可。

## 许可边界

`LICENSE` 中的 MIT 授权**仅适用于 `tools/` 与本仓库作者的原创文字**。`evidence/` 中源自 Meta 二进制的节选不在 MIT 覆盖范围内，其使用受限于上述评论/说明用途。

## 移除请求

如果你是权利持有人并认为某段节选超出了合理引用范围，请在该仓库开 issue 注明文件与行，我会移除或改写对应内容。
