# 第三方组件与模型

此目录是个人使用的 Windows 工作台。以下模型由本机 ONNX Runtime 读取，不运行模型仓库内的 Python 代码。模型文件和字典的精确下载地址、版本、尺寸和哈希记录在源码 ink/assets.json 中。模型许可和第三方组件许可彼此独立，重新分发前需单独核实。

| 用途 | 项目、权重来源 |
| --- | --- |
| 图片解码 | Pillow 内置解码器及 pillow-heif。HEIF 组件和随附库的许可保留于 `licenses/pillow_heif`。 |
| PDF 解码 | [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) 5.15.2 与 PDFium。打包时将随附许可一并放入 `licenses/pypdfium2`。 |
| 漫画文字检测、蒙版 | [Comic Text Detector](https://github.com/dmMaze/comic-text-detector) · [ONNX 权重镜像](https://huggingface.co/dreMaz/mit_models/blob/main/comictextdetector.pt.onnx) |
| 英文、日英混排与漏检补充 | [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) · [英文](https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx) · [多语言](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec_onnx) · [检测](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det_onnx) |
| 日文漫画 | [Manga OCR](https://github.com/kha-white/manga-ocr) · [ONNX 转换](https://huggingface.co/mayocream/manga-ocr-onnx) |
| 背景修复 | [LaMa](https://github.com/advimman/lama) · [Carve/LaMa-ONNX](https://huggingface.co/Carve/LaMa-ONNX) |
| 字体 | [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc) · [Noto Serif SC](https://github.com/google/fonts/tree/main/ofl/notoserifsc) · [霞鹜文楷](https://github.com/lxgw/LxgwWenKai) |

同目录 fonts 下是完整的字体 OFL 许可。黑体和宋体分别使用 Noto Sans SC 与 Noto Serif SC 可变字体。

精简版内置了这些模型的压缩副本。Manga OCR 的大型浮点权重以 6 位精度分块存储，其余模型以 8 位精度分块存储。解码器的转置词嵌入复用同一份常量，运行时在内存中还原浮点推理图。字体保留原始文件内容。图像处理使用 [OpenCV 4.13.0](https://github.com/opencv/opencv/tree/4.13.0) 的 core、imgproc、photo 和 Python 绑定。精简版在启动时把动态库及插件展开至系统临时目录。对应构建方法见开发工程的 DEVELOPMENT.md。说明、脚本和许可可在设置的本地模型页导出。

程序通过 PyInstaller 打包 CPython，使用 [Qt for Python](https://doc.qt.io/qtforpython-6/) 的 PySide6 及 shiboken6，Qt 动态库和插件位于 _internal 下，可由相同 ABI 的兼容版本替换。Qt 及 Qt for Python 对应版本源代码可在 [Qt 官方源码仓库](https://code.qt.io/) 和 [Qt 归档](https://download.qt.io/archive/qt/) 获取。其他组件包含 ONNX Runtime DirectML、OpenCV、NumPy、Pillow、FreeType、HarfBuzz、httpx、PyYAML 等。licenses 目录保存开发环境中可取得的许可、通知以及 GPL、LGPL、Apache 许可文本，含部分仅构建和测试使用的工具。
