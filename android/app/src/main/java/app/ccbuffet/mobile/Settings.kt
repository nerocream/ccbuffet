package app.ccbuffet.mobile

import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import kotlinx.coroutines.*
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@Composable fun SettingsScreen(vm: Workbench) {
    val lib = vm.lib
    val opts = lib.opts
    val engine = when (opts.getString("engine")) { "hybrid" -> "Google + AI"; "gas" -> "Google"; else -> "AI" }
    val source = when (opts.getString("source")) { "ja" -> "日语"; "en" -> "英语"; else -> "自动识别" }
    val target = if (opts.getString("target") == "zh-CN") "简体中文" else "繁体中文"
    val current = lib.pref
    var readerSettings by remember { mutableStateOf(false) }
    if (readerSettings) ReaderSettingsDialog { readerSettings = false }
    fun edit(screen: Screen) {
        if (vm.loading) return
        vm.open(screen, opts.copyJson())
    }
    Column(Modifier.fillMaxSize()) {
        Header("设置")
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 30.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item {
                Panel(onClick = { edit(Screen.MODELS) }) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Box(Modifier.size(42.dp).background(colors.primaryContainer, rounded), contentAlignment = Alignment.Center) {
                            Glyph("key", 22, accent)
                        }
                        Column(Modifier.weight(1f)) {
                            Title("翻译接口", size = 17)
                            SmallText(current.optString("name") + " · " + current.optString("model").ifBlank { "待选模型" }, lines = 1)
                        }
                        if (current.optBoolean("has_key")) Tag("已设置")
                        else Tag("待配置", colors.tertiary)
                        Glyph("right", 18, muted)
                    }
                    HorizontalDivider(color = colors.outlineVariant)
                    SmallText(lib.imageNotice + "翻译接口只接收台词和启用的上下文。")
                }
            }
            item {
                Panel(pad = 5) {
                    Column {
                        Line("globe", "翻译与上下文", "$engine  ·  $source → $target") { edit(Screen.TRANSLATION) }
                        Line("font", "识别、排版与导出", "${opts.getString("font")}字体 · ${opts.getString("format")} · " +
                            if (lib.isLight) "浅色主题" else "深色主题") { edit(Screen.LAYOUT) }
                        Line("book", "漫画阅读器", "阅读方式、预加载与屏幕常亮") { readerSettings = true }
                        Line("stats", "用量与任务记录", "查看预估费用、缓存命中和最近耗时") {
                            vm.call("metrics") { vm.open(Screen.USAGE, it) }
                        }
                    }
                }
            }
            item {
                Heading("本地数据")
            }
            item {
                Panel(pad = 5) {
                    Column {
                        Line("folder", "存储管理", "查看和导出删除记录后保留的图片") {
                            if (!vm.loading) vm.open(Screen.STORAGE)
                        }
                        Line("checklist", "校验本地资源", "8 个模型文件、3 套字体及 5 个配套文件") {
                            if (vm.busy) vm.toast = "资源校验需要单独运行，请在当前任务结束后开始"
                            else vm.ask("校验本地资源？", "离线展开并逐个校验内置文件。首次运行会增加应用占用空间，后续可直接复用。", "开始校验") { vm.begin("verify") }
                        }
                        Line("download", "应用更新", vm.updates.summary) { vm.updates.open = true }
                        Line("info", "使用说明与许可", "ccbuffet  ${BuildConfig.VERSION_NAME} · Android") { vm.open(Screen.ABOUT) }
                    }
                }
            }
        }
    }
}

@Composable private fun Fact(label: String, value: String) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        SmallText(label, Modifier.weight(1f))
        Text(value, fontSize = 14.sp, fontWeight = FontWeight.Medium)
    }
}

private fun money(n: Double) = String.format(Locale.ROOT, "US$ %.5f", n)
private fun seconds(n: Double) = String.format(Locale.ROOT, "%.2f 秒", n)

// Keep the clipboard projection independent of the billing log. Only strings
// defined here and numeric measurements can reach it, including for old records.
internal class TaskTiming(report: JSONObject) {
    private val counts = report.optJSONObject("pages")?.let { pages ->
        pages.keys().asSequence().mapNotNull { pages.optJSONObject(it)?.optString("result") }
            .groupingBy { it }.eachCount()
    }.orEmpty()
    val processed = listOf("done", "review", "ocr").sumOf { counts[it] ?: 0 }
    val skipped = counts["skip"] ?: 0
    val failed = counts["error"] ?: 0
    val pages = "${processed} 页 · 跳过 $skipped · 失败 $failed"
    val status = when {
        !report.optBoolean("complete") -> "已中断"
        failed > 0 -> "已结束，有失败页"
        else -> "正常结束"
    }
    val stages = buildList {
        val values = report.optJSONObject("stage_seconds") ?: return@buildList
        for ((key, title) in listOf("read" to "读取", "ocr" to "识别", "classify" to "页面判断",
            "vision" to "视觉复核", "translate" to "翻译", "repair" to "擦字", "compose" to "排版", "export" to "导出")) {
            if (values.has(key)) add(title to seconds(values.optDouble(key, 0.0)))
        }
        if (report.has("ocr_translate_seconds") && values.has("ocr") && values.has("translate"))
            add("识别与翻译同时运行" to seconds(report.optDouble("ocr_translate_seconds", 0.0)))
    }
    val summary = buildString {
        appendLine("ccbuffet ${BuildConfig.VERSION_CODE} · $status")
        appendLine("处理 $pages")
        appendLine("总耗时 ${seconds(report.optDouble("wall_seconds", 0.0))}")
        if (!report.isNull("first_output_seconds"))
            appendLine("首张成品 ${seconds(report.optDouble("first_output_seconds", 0.0))}")
        stages.forEach { (name, value) -> appendLine("$name $value") }
        appendLine("HTTP ${report.optInt("requests")} 次 · ${seconds(report.optDouble("http_seconds", 0.0))}")
        appendLine("等待额度 ${seconds(report.optDouble("wait_seconds", 0.0))}")
        appendLine("复核与精简 ${seconds(report.optDouble("review_http_seconds", 0.0))}")
        append("缓存命中 ${report.optInt("cache_hits")} 条 · 补发缺项 ${report.optInt("partial_retries")} 条")
    }
}

@Composable fun UsageScreen(vm: Workbench) {
    val lib = vm.lib
    val report = vm.param
    val context = LocalContext.current
    var tab by remember { mutableIntStateOf(0) }
    val stats = lib.raw.getJSONObject(if (tab == 0) "usage" else "space_usage")
    Column(Modifier.fillMaxSize()) {
        Header("用量与任务记录", vm::back) {
            TextButton(enabled = !vm.loading, onClick = {
                vm.call("metrics") { latest ->
                    vm.param = latest
                    vm.refresh()
                }
            }) { Text("刷新") }
        }
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (lib.sid != 0) Segments(listOf("本机累计", "当前空间"), tab, Modifier.fillMaxWidth()) { tab = it }
            Panel {
                SmallText(if (tab == 0) "累计估算费用" else lib.name, lines = 2)
                Title(money(stats.optDouble("cost", 0.0)), size = 27)
                Fact("调用次数", stats.optLong("calls").toString())
                Fact("其中视觉复核", "${stats.optLong("vision")} 次")
                Fact("翻译字符", stats.optLong("chars").toString())
                Fact("输入 / 输出 Token", "${stats.optLong("tin")} / ${stats.optLong("tout")}")
                Fact("复用译文", "${stats.optLong("saved")} 条")
                if (stats.optLong("unpriced") > 0) SmallText("另有 ${stats.optLong("unpriced")} 次调用未定价。", color = colors.tertiary)
                SmallText("费用根据配置的单价估算，实际金额以服务商账单为准。")
            }
            Panel {
                Fact("本机 Google 近 24 小时", "${lib.raw.optInt("today")} / ${lib.opts.optInt("gas_limit")}")
                SmallText("包含已预留但未必收到响应的调用。")
            }
            if (report.has("wall_seconds")) {
                val timing = remember(report) { TaskTiming(report) }
                Heading("最近一次处理", timing.status)
                Panel {
                    Fact("已处理", timing.pages)
                    Fact("总耗时", seconds(report.getDouble("wall_seconds")))
                    report.optJSONObject("mobile")?.let { usage ->
                        val first = usage.optString("start")
                        val last = usage.optString("effective")
                        Fact("性能模式", if (first == last) last else "$first → $last")
                        Fact("模型加载 / 复用", "${usage.optInt("model_loads")} / ${usage.optInt("model_hits")} 次")
                        usage.optString("reason").takeIf { it.isNotBlank() }?.let { SmallText(it) }
                    }
                    if (!report.isNull("first_output_seconds"))
                        Fact("首张成品", seconds(report.getDouble("first_output_seconds")))
                    timing.stages.forEach { (title, value) -> Fact(title, value) }
                    HorizontalDivider(color = colors.outlineVariant)
                    Fact("HTTP 请求", "${report.optInt("requests")} 次 · ${seconds(report.optDouble("http_seconds", 0.0))}")
                    Fact("等待请求额度", seconds(report.optDouble("wait_seconds", 0.0)))
                    Fact("其中复核与精简请求", seconds(report.optDouble("review_http_seconds", 0.0)))
                    Fact("缓存命中", "${report.optInt("cache_hits")} 条")
                    Fact("补发缺项 / 恢复译文", "${report.optInt("partial_retries")} / ${report.optInt("restored")} 条")
                    SmallText("不同阶段可能同时进行。请求耗时按次累计，复核与精简已计入 HTTP 请求。")
                    TextButton(onClick = {
                        val copied = runCatching {
                            val clipboard = checkNotNull(context.getSystemService(ClipboardManager::class.java))
                            clipboard.setPrimaryClip(ClipData.newPlainText("ccbuffet 耗时摘要", timing.summary))
                        }.isSuccess
                        vm.toast = if (copied) "已复制耗时摘要，不含作品和账号信息" else "无法写入剪贴板"
                    }) { Text("复制耗时摘要") }
                }
            }
            val attempts = remember(report, tab, lib.sid) {
                report.array("attempts").objects().filter { tab == 0 || it.optInt("sid") == lib.sid }
            }
            if (attempts.isNotEmpty()) {
                Heading("请求记录", "本机最近 200 次及全部待核实请求")
                if (stats.optInt("unknown") > 0) SmallText(
                    if (vm.running) "当前有请求尚未收到回执，任务结束后可刷新核对。"
                    else "有 ${stats.optInt("unknown")} 次请求未确认，可能已计费。请先查阅服务商账单。", color = colors.tertiary)
                SmallText("推理 Token 属于输出的一部分，不另计费用。正文字数包括可见回复中的格式字符。")
                var count by remember(tab) { mutableIntStateOf(10) }
                attempts.take(count).forEach { row -> key(row.getLong("id")) { AttemptRow(vm, row) } }
                if (count < attempts.size) Action("查看更多记录", Modifier.fillMaxWidth()) { count += 10 }
            }
        }
    }
}

@Composable private fun AttemptRow(vm: Workbench, row: JSONObject) {
    val id = row.getLong("id")
    val time = remember(id) {
        SimpleDateFormat("MM-dd HH:mm:ss", Locale.getDefault()).format(Date(row.getLong("stamp") * 1000))
    }
    val task = when (row.optString("task")) {
        "vision" -> "视觉复核"
        "review" -> "台词复核"
        "shorten" -> "精简"
        "suggest" -> "候选译文"
        else -> "翻译"
    }
    val state = when (row.getString("state")) {
        "sending" -> if (vm.running) "等待回执" else "结果未知"
        "unknown" -> "结果未知"
        "verified" -> "已核验"
        "partial" -> "部分成功"
        "rejected" -> "回复无效"
        "unsent" -> "未送达"
        "resolved" -> "已允许重发"
        else -> "HTTP ${row.optInt("status")}"
    }
    var expanded by remember(id) { mutableStateOf(false) }
    fun number(field: String) = if (row.isNull(field)) "未提供" else row.getLong(field).toString()
    Panel {
        Fact("#$id · $task · $time", state)
        val sid = row.optInt("sid")
        val space = (vm.lib.spaces.firstOrNull { it.optInt("id") == sid }
            ?: vm.lib.archived.firstOrNull { it.optInt("id") == sid })?.optString("name") ?: "空间已移除"
        SmallText("$space · ${row.optString("model")}")
        Fact("输入 / 输出 Token", "${number("tin")} / ${number("tout")}")
        Fact("推理 Token / 正文字数", "${number("reasoning")} / ${number("visible")}")
        if (!row.isNull("elapsed"))
            SmallText("请求 ${row.optLong("elapsed")} ms · 等待 ${row.optLong("waiting")} ms")
        val reason = row.optString("finish").ifBlank {
            if (row.optInt("status") !in listOf(0, 200)) "HTTP ${row.optInt("status")}" else "未提供"
        }
        Fact("结束原因", reason)
        Fact("预估费用", if (row.isNull("cost")) "未估算" else money(row.getDouble("cost")))
        val parts = row.array("parts")
        if (parts.length() > 0) {
            TextButton({ expanded = !expanded }) {
                Text(if (expanded) "收起来源" else "查看来源 · ${parts.length()} 框")
            }
            if (expanded) parts.objects().forEach { part ->
                val page = vm.lib.pages.firstOrNull {
                    it.id == part.optInt("page") && it.pid == part.optInt("pid")
                }
                val label = if (page == null) "第 ${part.optInt("packNo")} 包" else "${page.pack} / ${page.name}"
                SmallText("$label · 第 ${part.optInt("number")} 页 · 第 ${part.optInt("position")} 框")
            }
        }
        row.optString("request_id").takeIf { it.isNotBlank() }?.let {
            SelectionContainer { SmallText("服务商请求编号  $it") }
        }
        if (row.getString("state") in listOf("sending", "unknown")) {
            if (vm.running) SmallText("当前任务仍在处理，请在任务结束后核对账单再决定是否重发。")
            TextButton(enabled = !vm.busy, onClick = {
                vm.ask("允许重发 #$id？", "请先核对服务商账单。再次请求可能重复计费。本次只解除拦截，手动继续任务时才会发送。", "允许重发", danger = true) {
                    vm.call("allowRetry", json("attempt" to id)) { updated ->
                        vm.param = updated
                        vm.refresh()
                    }
                }
            }) { Text("已核对，允许重发") }
        }
    }
}

@Composable fun AboutScreen(vm: Workbench) {
    val context = LocalContext.current
    if (vm.screen == Screen.NOTICE) {
        val file = vm.param.getString("file")
        val body by produceState("", file) {
            value = withContext(Dispatchers.IO) {
                context.assets.open("notices/" + file).bufferedReader().use { it.readText() }
            }
        }
        Column(Modifier.fillMaxSize()) {
            Header(if (file == "AppsScript.gs") "Google Apps Script" else file, vm::back)
            SelectionContainer(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
                Text(body, fontSize = 13.sp, lineHeight = 19.sp, fontFamily = if (file.endsWith(".gs")) FontFamily.Monospace else FontFamily.Default)
            }
        }
        return
    }
    val files = remember { context.assets.list("notices").orEmpty().sorted() }
    var show by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize()) {
        Header("使用说明与许可", vm::back)
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Logo(48)
                    Column {
                        Title("ccbuffet", size = 23)
                        SmallText("Android  ·  ${BuildConfig.VERSION_NAME}  (${BuildConfig.VERSION_CODE})")
                    }
                }
            }
            item {
                Panel {
                    Title("发现和待汉化", size = 17)
                    SmallText("在「发现」点站点进入栏目，也可以按关键词、编号或作品链接搜索。右上角可管理站点和登录。")
                    SmallText("在 Hentai-Park 或文件管理器选择「分享 → 存入 ccbuffet 待汉化」。可以暂存一条链接、多张图片、一份 PDF 或一个 CBZ。")
                    SmallText("点作品标题进入详情。点章节阅读，勾选章节导入。阅读时点画面中间显示或收起控制栏，可切换翻页方向、上下滚动，或选择导入本章和整部。")
                    SmallText("「设置 → 漫画阅读器」可调整阅读方式、预加载页数、并发上限和音量键。阅读方式跨作品保留，进度按章节记录。预加载会消耗流量，设为 0 可关闭。")
                    SmallText("链接只记录来源，点「查看作品与章节」才读取目录。选章后可以先保存、仅导入工作台，或确认后开始汉化。移除待汉化条目会保留工作台已有内容。")
                    SmallText("站点访问受网络和账号权限影响。仅处理获授权的内容。使用联网识别或翻译前，请核对服务商、处理范围和费用。")
                }
            }
            item {
                Panel {
                    Title("从第一张图开始", size = 17)
                    SmallText("1   从工作台首页导入文件夹、图片或 PDF。点「我的漫画」可按书名或进度查找。点封面继续处理，点下方的阅读按钮直接看漫画。要追加章节，请打开原作品，点右上角的加号。")
                    SmallText("2   点「本地识别」即可离线提取台词。点铅笔校对，选中台词或拖动新增文字框。手填译文后可保存并重排。")
                    SmallText("3   在设置中配置翻译接口。点「页面列表 → 翻译范围」输入页码，例如 1-5, 8。筛选隐藏的页不会处理。默认从已有进度继续。")
                    SmallText("4   点「阅读汉化版」打开漫画阅读器。可在原图和成品间切换，未完成页显示原图。工作台的对照模式可拖动分界线查看细节。")
                    SmallText("5   点右上角导出单页、合成 PDF 或打包 ZIP。选中一本 PDF 的部分成品时，还可导出保留其余原页的整本。卸载应用会清除本地工作库与密钥，请提前导出。")
                }
            }
            item {
                Panel {
                    Title("处理中的设置", size = 17)
                    SmallText("处理期间可以阅读其他作品、查看或修改设置。主题和阅读设置保存后生效。识别、翻译、排版和预算变动用于下一次任务，当前任务会沿用启动时的配置。")
                }
            }
            item {
                Panel {
                    Title("局部修复和新旧对比", size = 17)
                    SmallText("从当页菜单选「仅修复待检查文字框」，多页请在「翻译范围」选「局部修复」。先在本机检查，仅补译能确认的台词。修复结果另存为 PNG。")
                    SmallText("修过导出的图片后，在原页选「导入外部修订图」。选择同尺寸的单帧 PNG、JPEG 或 WebP，核对作品和页名后确认。原图和台词不变，可切回上一版。")
                    SmallText("改变分镜顺序可在当页菜单设置图片包的「分镜阅读方向」。调整字号和断行可直接用原译文重排，无需重译。")
                    SmallText("选「页面列表 → 重新翻译」，核对页码、模型和推理强度。可保留手动修改过的译文。重译会跳过旧译缓存，可能再次计费。")
                    SmallText("只修一句时，点铅笔选中台词，再点「重译此句」。查看候选后可保留原译，或采用、编辑后再保存。")
                    SmallText("点当前页的「⋯ → 新旧对比」，可逐句选回旧译或切回上一版。两版成品齐全时可拖动分界线对照。恢复和本地重排不请求翻译接口。")
                }
            }
            item {
                Panel {
                    Title("数据与兼容性", size = 17)
                    SmallText("默认智能识别在手机上复核。高精度识别需要单独授权，自动汉化时可能向指定模型发送含周边画面的局部图并计费。保存为智能或快速模式可停止后续任务发送图片。")
                    SmallText("工作库保存在应用私有目录。密钥通过 Android Keystore 加密并绑定接口地址。两端各自保留工作库和凭据。")
                    SmallText("内置本地 CPU 模型，首次使用按需展开。单页上限 2400 万像素，超长图片可先切分。动画处理首帧，HEIC 和 AVIF 取决于系统解码能力。")
                    SmallText("长时间处理受系统后台时限和省电策略影响。中断前正在发送的请求可能已计费，重试前请检查用量。")
                }
            }
            item {
                Panel(pad = 4) {
                    Column {
                        Line("globe", "查看 Apps Script 源码") { vm.open(Screen.NOTICE, json("file" to "AppsScript.gs")) }
                        Line("book", "第三方许可", trailing = if (show) "up" else "down") { show = !show }
                    }
                }
            }
            if (show) items(files.filter { !it.endsWith(".gs") }) { file ->
                Line("info", file) { vm.open(Screen.NOTICE, json("file" to file)) }
            }
        }
    }
}
