# 参与 ccbuffet 开发

这里维护 Android 版的源码。手机上的使用方法见 [README](README.md)，开发环境和 APK 构建见[构建指南](BUILD-PARK.md)。

## 报告问题

在 [Issues](https://github.com/nerocream/ccbuffet/issues) 写明版本码、Android 版本、复现步骤和实际结果。速度问题可附「设置 → 用量与任务记录 → 复制耗时摘要」。排版问题可以用自行绘制的空白气泡和示例文字说明。请勿上传密钥、账号凭据、私人作品、完整工作库或包含这些内容的日志。

## 修改代码

1. 从最新的 `main` 建立分支。用 ZIP 下载的开发者也可以先在本地阅读、编译和测试。
2. 按功能选择位置。Android 界面在 [Kotlin 源码目录](android/app/src/main/java/app/ccbuffet/mobile/)，任务与文件接口在 [Python 适配层](android/app/src/main/python/)，汉化逻辑在 [ink](ink/)。新增共享模块时请一并检查 [shared-modules.txt](android/shared-modules.txt)。
3. 在仓库根目录执行公开测试。只使用 Python 3.11 及以上版本的标准库。

```powershell
python -B -m unittest discover -s tests -v
python -B -m tools.android_core
```

4. 涉及 Android 界面、打包或运行时的更改，请按[构建指南](BUILD-PARK.md)验证相关功能。涉及汉化速度的修改，建议同时记录识别和排版质量、总耗时及测试条件，尽量使用相同输入对比。
5. 提交前查看 `git diff --cached`。在拉取请求中说明问题、修改及验证结果。无需上传 APK、测试设备目录或个人签名文件。

## 依赖和发行

- [Hentai-Park 快照](.upstream/Hentai-Park/)保留上游的源码和许可。[来源清单](.upstream/source-manifest.json)固定提交和各文件摘要。升级上游时应同步核对绑定、插件和声明。
- [构建依赖清单](tools/android-kit.lock.json)只指向固定版本的发布附件。更新构建依赖时请核实归档和具体文件的摘要，在干净目录试跑恢复和构建。
- `.tools/`、`.android-signing/`、工作库和私有测试数据留在本地。程序更新、增量包和适用许可由维护者在 [Releases](https://github.com/nerocream/ccbuffet/releases) 分发。提交源码不会向手机推送更新。
