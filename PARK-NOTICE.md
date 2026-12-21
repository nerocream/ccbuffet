# ccbuffet 组件与许可

本版 ccbuffet 基于安卓迁移工程进行站点适配。它与 Hentai-Park 官方客户端分别安装，项目之间没有官方从属关系。对应源码、许可和构建资料见 [ccbuffet 的 GitHub Releases](https://github.com/nerocream/ccbuffet/releases)。

## Hentai-Park

上游为 [twobirdsfly/Hentai-Park v0.17.2](https://github.com/twobirdsfly/Hentai-Park/tree/9dc14f58b59aaefba697c438058b5c7f803f95a5)。本版复用上游的 Rust 运行时、UniFFI、JavaScript 运行环境及五个漫画插件。2026-12-17 在上游 Android Discovery.kt、ChapterReader.kt 和 ComicLayouts.kt 的基础上适配了栏目、手势、控制栏、分页与滚动阅读。图片优先级、章节预读、同页请求合并和并发限制复用上游运行时，读取本地原图、汉化成品与任务控制由 ccbuffet 对接。保留上游 GNU Affero General Public License v3.0 全文，见同目录的 `LICENSE` 和应用内「组件与许可」。

| 插件 | 内置版本 |
| --- | --- |
| E-Hentai | 0.0.24 |
| 禁漫天堂 | 0.0.17 |
| nhentai | 0.0.14 |
| 绅士漫画 | 0.0.9 |
| 哔咔漫画 | 0.0.16 |

本次适配新增发现页、跨站搜索、选章、分享收件箱、断点下载、去重和本地汉化工作台衔接。适配层按上游 Android 设计重新实现界面。上游仓库中的源码文件未改动。生成应用资源时筛选漫画插件并生成对应清单。安装后用户可在站点管理中手动检查官方插件更新，实际版本以设备为准。

## 源码和依赖

本版 0.4.12 同步 ccbuffet 汉化工程的识别、分镜、排版、局部修复及成品校验模块。中文分词使用设备的 Android ICU，应用不额外分发桌面版分词库。

随安装包提供同版 `-source.zip`。解压后见 `BUILD-PARK.md`、`.upstream/source-manifest.json`、`.upstream/Hentai-Park/`、`.tools/park-kit/assets/notices/` 和 `SOURCE-SHA256.json`。源码包内含本版的适配代码、构建脚本、上游运行时源码、预生成绑定和构建资源。未包含用户的工作库、站点登录状态、服务密钥或签名私钥。

JNA 5.18.1 采用 Apache-2.0 许可。Rust、JavaScript 依赖的版本和许可说明见 `Park-Licenses.txt`。Android 汉化引擎、模型、字体和其他组件的来源及各自授权见 `THIRD_PARTY.md`、`android/THIRD_PARTY_ANDROID.md` 和应用内许可页。各组件仍适用各自的许可。

2026-12-19 的 41206 构建在打包前对 OpenCV 与 Hentai-Park 运行库中的编译目录字符串做等长替换，去掉构建机的账户路径。仅处理只读常量区，保留指令、符号及相对文件信息。处理脚本为 `tools/park_native_paths.py`。

若后续公开发布，请一并提供适用许可、第三方声明、对应版本的源码和构建资料，并单独核实字体、模型及所用译文资源的分发条件。使用者应当只处理有权使用的资源。站点内容不包含在源码或安装包中。
