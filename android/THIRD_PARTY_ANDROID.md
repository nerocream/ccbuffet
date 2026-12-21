# Android 组件说明

ccbuffet Android 与 Windows 共用漫画检测、文字识别、修复权重及三套中文字体。模型来源和许可索引见应用内的 THIRD_PARTY.md，文件中的 Qt、DirectML、PyInstaller 和 Windows 目录说明仅适用于电脑版。个人使用的安装包没有附带任何接口密钥。

- Android 界面使用 Kotlin、Jetpack Compose、AndroidX 和 Kotlin Coroutines。相关 Apache 2.0 许可随附。
- [Chaquopy 17.2](https://github.com/chaquo/chaquopy) 嵌入 CPython 3.13。项目[许可说明](https://chaquo.com/chaquopy/license/)。随包携带 Python 许可和各 Python 库提供的许可。
- [ONNX Runtime Android 1.24.3](https://github.com/microsoft/onnxruntime/tree/v1.24.3) 使用 CPU 运行模型。文件为同一组权重经转换、分块压缩后生成的 ORT 格式。安卓修订版移除了 Comic Text Detector 中未使用的第三输出分支，保留文字框、擦字掩码及独立行检测模型。Manga OCR 的图像投影拆分为 `image_memory.ort`，词表由同一份解码器权重转置后复用。变换脚本见 `tools/android_graphs.py` 与 `tools/android_assets.py`。
- OpenCV 4.13 的 core、imgproc、photo、imgcodecs 及 Python 绑定由 Android NDK 构建。JPEG 2000 使用 OpenJPEG。Android 系统提供 PDF、HEIF 和 AVIF 解码能力。
- [QPDF 12.4.3](https://github.com/qpdf/qpdf/releases/tag/v12.4.3) 在隔离进程内替换整本 PDF 中的选定页。随附 Apache 2.0 许可及公告，源码校验值见 android/pdf/sources.json。
- [Flet 二进制包](https://flet.dev/docs/reference/binary-packages-android-ios/)提供 Android 版 NumPy、Pillow 和相关底层库。组件清单与文件校验值见开发目录 android/native/sources.json。Pillow 和 OpenCV 均在本机处理图像。
- 文字渲染经 pybind11 调用 HarfBuzz 和 FreeType。字体为 Noto Sans SC、Noto Serif SC 和霞鹜文楷，附原始 OFL 许可。

源代码和许可归各作者所有。若计划公开分发，请先核实各模型、字体和依赖的授权范围。
