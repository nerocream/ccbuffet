# 从源码构建 ccbuffet Android

想直接使用手机应用，请下载 [Releases 里的 APK](https://github.com/nerocream/ccbuffet/releases/latest)。下文适用于克隆仓库或通过 **Code → Download ZIP** 下载的开发者。所有命令都在解压后的仓库根目录运行，这里应能看到 `android/`、`ink/`、`tools/` 和 `.upstream/`。

## 准备环境

当前构建流程使用 Windows 64 位、PowerShell 7、CPython 3.13、Android Studio 自带的 JBR 或兼容 JDK、Android SDK Platform 36 和 Build-Tools 36.0.0。仓库带 Gradle 9.1.0 Wrapper。建议使用较短的工作路径。

如果 Android SDK 或 Java 位于自定义目录，请设置 `ANDROID_HOME` 和 `JAVA_HOME`。构建脚本会自动尝试 Windows 常用安装位置。以下示例使用默认的 `python.exe`，请先核对它是 3.13。

```powershell
python --version
$env:CC_BUILD_PYTHON = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
python -B -m unittest discover -s tests -v
```

如果有多个 Python 版本，可以把 `CC_BUILD_PYTHON` 直接设为 3.13 解释器的完整路径。仅运行公开测试和准备构建资料需要 Python 3.11 或更高版本。常规编译无需安装桌面开发依赖 `requirements.txt`。

## 构建可以安装的调试版

```powershell
pwsh -NoProfile -File .\tools\build_park.ps1 -Python $env:CC_BUILD_PYTHON -DebugApk -UpdateIndex ''
```

- 首次构建会下载[依赖清单](tools/android-kit.lock.json)指定的 [41209 配套源码包](https://github.com/nerocream/ccbuffet/releases/download/v0.4.12-41209/ccbuffet-41209-source.zip)（约 265 MB），校验后只取 `.tools/` 下的 119 项依赖。你在工作树中修改的源码会保留。Gradle 和 Maven 依赖也可能需要联网。
- 产物为 `android/app/build/outputs/apk/debug/app-debug.apk`，使用本地调试签名，应用 ID 为 `app.ccbuffet.park.debug`。可与正式版共存，数据各自独立。上面的命令关闭了该调试包预设的正式更新地址。
- 默认面向 ARM64 设备。使用 x86_64 模拟器时可追加 `-Abi x86_64`。公开仓库不含内部测试应用和测试数据。

## 本地依赖与离线构建

仓库固定了上游源码和依赖版本。预编译的 Rust 运行库、生成的 Kotlin 绑定、Android 原生库、Python wheels、字体和模型按需恢复。可以先单独运行准备脚本。

```powershell
python -B -m tools.prepare_android
python -B -m tools.prepare_android --check
```

若已经下载了对应的配套源码包，将命令中的路径换成自己的文件即可。请在仓库目录运行，保留自己的工作树。

```powershell
python -B -m tools.prepare_android --archive .\ccbuffet-41209-source.zip
```

脚本先检查整包大小和 SHA-256，再逐项核对文件摘要。已校验的文件会复用，遇到本地修改会停止并提示路径。请先将需要保留的修改备份或移到别处。用 `--check` 只核对现有文件，不写入也不联网。

Gradle 缓存就绪后可加 `-Offline`。构建脚本将 Gradle 用户目录设为 `.tools/android/gradle-home/`。如果本机已经安装 Gradle 9.1.0，可以通过 `-Gradle` 传入 `gradle.bat` 的完整路径，跳过 Wrapper 的首次下载。

## 校验未签名的正式构建

```powershell
pwsh -NoProfile -File .\tools\build_park.ps1 -Python $env:CC_BUILD_PYTHON -BuildNumber 9
```

这条命令运行 Android Lint、编译和 APK 内容校验，输出 `android/app/build/outputs/apk/release/app-release-unsigned.apk`。该文件未经签名，手机测试请使用上面的调试版。应用版本从 [ink/__init__.py](ink/__init__.py) 读取，0.4.12 的第 9 次构建对应版本码 41209。

正式更新受已有签名证书约束。仓库只保留公开证书指纹。维护者使用独立保存的签名资料，发布流程见[更新发布说明](更新发布.md)。贡献代码无需正式签名，不能把调试包当成覆盖更新包发布。

## 构建问题排查

| 现象 | 检查方法 |
| --- | --- |
| 提示找不到 Python 3.13 | 检查 `$env:CC_BUILD_PYTHON`，运行 `& $env:CC_BUILD_PYTHON --version`。 |
| 自动下载慢或中断 | 手动下载清单指定的 `-source.zip`，通过 `--archive` 准备依赖。主分支 ZIP 和旧标签自动生成的压缩包都不能代替配套资源。 |
| Gradle 无法解析依赖 | 核对 SDK Platform 36 和 Build-Tools 36.0.0，首次构建请允许访问 Gradle、Google Maven 与 Maven Central。 |
| 提示上游文件已改变 | 对照 [source-manifest.json](.upstream/source-manifest.json) 确认版本与文件字节。保留本地修改后再从相同提交获取缺少的文件。 |
| 下载了旧版发布源码包，构建末尾提示缺少 `httpx` | 推荐使用当前仓库的构建脚本，并通过 `--archive` 指向原配套包。旧版构建工具会提前加载签名相关依赖。 |

## 代码位置

| 位置 | 作用 |
| --- | --- |
| `android/app/src/main/java/app/ccbuffet/mobile/Park*.kt` | Compose 发现页、站点管理、分享接收、SQLite 暂存、章节导入及下载恢复 |
| ParkDiscovery.kt、ParkModel.kt | 搜索范围、站点预览、站点开关、聚合查询和详情 |
| SiteBrowser.kt、SiteSession.kt、SiteFilters.kt、ParkSources.kt | 插件清单、栏目与搜索条件分离、结果与游标、续页保护 |
| ParkBooks.kt、SiteRefresh.kt | 封面、列表定位、加载占位、下拉刷新和页尾续载 |
| ChapterReader.kt、ReaderPages.kt、ReaderPreferences.kt | 共用在线与本地阅读界面，接入上游原生图片池、可取消预读、裁边及全局阅读偏好 |
| LocalReading.kt、WorkScreen.kt、Spaces.kt | 按图片包打开本地原图与成品，保存阅读位置，回到选书首页 |
| ParkModel.kt、ParkDetail.kt | 按作品和章节复用原生句柄，可选首图预载，保留导入与翻译确认 |
| Design.kt、ParkUI.kt、MainActivity.kt | 全应用共享的明暗主题、标题、导航和分组控件 |
| `android/app/src/main/python/park_bridge.py` | 文件检查、压缩包导入、来源与空间索引 |
| `ParkTransfer.kt`、`park_stream.py` | 有界下载通知队列、逐页入库、未完成章节恢复与整章发布 |
| `ink/mobile_runtime.py`、`ink/inference.py`（Android） | 自动调度与短时模型复用 |
| `ink/translate.py`、`ink/receipts.py` | 按条目校验结果、按需补发和用量回执 |
| `ink/store.py`、`ccbridge.py`、`MediaJobService.kt` | 复用原版图片包事务、移动端汉化任务、进度和中止 |
| `.upstream/Hentai-Park/` | 固定提交的上游运行时、工作区、五个漫画插件和相关构建文件 |
| `.tools/park-kit/` | Kotlin 绑定、两个架构的 Rust 动态库、脚本及声明 |
| `.tools/android/kit/` | 安卓迁移工程的模型、原生依赖、字体、Python 包 |
| `tools/park_*.py`、`tools/park-js/` | 上游校验、资源生成、原生构建、许可和交付工具 |

## 可选的运行时重建

一般修改界面、分享或汉化逻辑时可直接使用预生成资源。需要从 Rust 和 JavaScript 源码重建运行时时，安装 Visual Studio C++ 构建工具、Node.js 和 npm、Rust 及 Android NDK。当前环境使用 Rust 1.100.1、NDK 28.2.13676358 和 libclang 18.1.1。设置 `LIBCLANG_PATH` 为含 `libclang.dll` 的目录，`ANDROID_NDK_HOME` 为 NDK 根目录。`TEMP` 和 `TMP` 需要指向可写的纯 ASCII 路径，脚本在临时目录编译以兼容 Windows 上的中文项目路径。

```powershell
rustup target add aarch64-linux-android x86_64-linux-android
cargo fetch --locked --manifest-path .upstream/Hentai-Park/Cargo.toml
pwsh -NoProfile -File .\tools\build_park.ps1 -RebuildPark
```

打包的源码子集由 `.upstream/source-manifest.json` 校验。若使用完整上游 Git 工作副本，请检出 `9dc14f58b59aaefba697c438058b5c7f803f95a5` 并保持跟踪文件不变。`tools/park_assets.py` 依据 `tools/park-js/package-lock.json` 和 `Cargo.lock` 生成脚本与声明。`tools/park_native.py` 使用上游 `tools/build_android_core.py` 生成动态库和 Kotlin 绑定。`-Offline` 与 `-RebuildPark` 同时使用时需要备好 npm 和 Cargo 缓存。

原版模型、字体和安卓基础库以构建输入形式提供。如需重新生成这些输入，`tools/android_assets.py`、`android_native.py`、`android_pdf_native.py` 等脚本还需要原版工程的模型、字体原始文件和相应工具链。第三方来源见 `THIRD_PARTY.md` 与 `android/THIRD_PARTY_ANDROID.md`。

Android 推理与 PDF 桥接分别位于 [android/native](android/native/) 和 [android/pdf](android/pdf/)。修改 C++ 代码后还需重建对应的原生依赖，可参考 [android_native.py](tools/android_native.py) 和 [android_pdf_native.py](tools/android_pdf_native.py)。常规界面和共享逻辑修改可以沿用已校验的预编译文件。
