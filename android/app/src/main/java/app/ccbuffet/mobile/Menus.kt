package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

fun Workbench.addImages(sid: Int = lib.sid) {
    if (busy) return
    importSid = sid
    importRun = false
    overlay = "import"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable fun Menus(vm: Workbench, pick: Pickers) {
    val page = vm.page
    val lib = vm.lib
    ModalBottomSheet(
        onDismissRequest = { vm.overlay = "" }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = colors.surface, contentColor = colors.onSurface
    ) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(start = 14.dp, end = 14.dp, bottom = 24.dp)) {
            when (vm.overlay) {
                "fix" -> FixSheet(vm)
                "range", "retranslate", "retryPage" -> RangeSheet(vm)
                "import" -> {
                    val target = lib.spaces.find { it.getInt("id") == vm.importSid }
                    Title("导入图片包", Modifier.padding(horizontal = 12.dp), 21)
                    SmallText("原文件保留在原处，所选图片会复制到应用内。每次导入创建一个独立图片包。",
                        Modifier.padding(12.dp))
                    if (target != null) {
                        Segments(listOf("追加到此空间", "新建空间"), 0, Modifier.padding(8.dp)) {
                            if (it == 1) vm.importSid = 0
                        }
                        SmallText("当前空间 · " + target.getString("name"), Modifier.padding(horizontal = 12.dp), lines = 1)
                    } else if (lib.sid != 0) {
                        Segments(listOf("追加到此空间", "新建空间"), 1, Modifier.padding(8.dp)) {
                            if (it == 0) vm.importSid = lib.sid
                        }
                    }
                    Column(Modifier.padding(12.dp)) {
                        Option("导入后立即汉化", vm.importRun,
                            if (vm.importRun) "导入后立即发送待译文字至 ${lib.engine}，可能产生费用。${lib.imageNotice}" else "关闭时只导入，可先做本地识别。") {
                            vm.importRun = it
                        }
                    }
                    Line("folder", "选择文件夹", if (lib.opts.optBoolean("recursive")) "包含子文件夹，按文件名自然排序" else "只导入这一层的图片") { pick.folder() }
                    Line("gallery", "选择图片或 PDF", "可多选，每本 PDF 单独成包，支持多页 TIFF") { pick.images() }
                    Line("globe", "浏览漫画站点", "进入站点选书，阅读后再决定是否导入") { vm.overlay = ""; vm.home(Screen.DISCOVER) }
                }
                "pack" -> {
                    Title("图片包", Modifier.padding(horizontal = 12.dp), 19)
                    Line("library", "整个空间", "共 ${lib.pages.size} 页", trailing = if (vm.pid == 0) "check" else "") {
                        vm.resetFilter(); vm.pid = 0; vm.choose(vm.page?.id ?: 0); vm.overlay = ""
                    }
                    lib.packs.forEach { pack ->
                        val id = pack.getInt("id")
                        Line("folder", pack.getString("name"), "第 ${pack.getInt("seq")} 包 · ${pack.getInt("total")} 页",
                            trailing = if (vm.pid == id) "check" else "") {
                            vm.resetFilter(); vm.pid = id; vm.choose(vm.page?.id ?: 0); vm.overlay = ""
                        }
                    }
                    if (!vm.busy) Line("plus", "导入图片包", tint = accent) { vm.addImages() }
                }
                "export" -> {
                    val ready = vm.range.filter { it.ready }
                    Title("导出成品", Modifier.padding(horizontal = 12.dp), 19)
                    if (page?.ready == true) {
                        Line("gallery", "保存当前页", page.exportName) { pick.save(SaveTarget(listOf(page.id), false), page.exportName) }
                    }
                    if (ready.isNotEmpty()) {
                        val first = ready.first()
                        if (ready.size == vm.range.size && ready.size < first.pdfPages && ready.all { it.pid == first.pid }) {
                            Line("book", "导出整本 PDF", "替换已选 ${ready.size} 页，其余保留原页，共 ${first.pdfPages} 页") {
                                pick.save(SaveTarget(ready.map { it.id }, false, pdf = true, keepOriginal = true),
                                    first.pack + " · 选页汉化.pdf")
                            }
                        }
                        Line("book", "合成 PDF", if (ready.size == vm.range.size) "按当前列表顺序合成 ${ready.size} 页"
                            else "还有 ${vm.range.size - ready.size} 页没有成品，需完成或调整范围") {
                            if (ready.size == vm.range.size) {
                                pick.save(SaveTarget(ready.map { it.id }, false, pdf = true), lib.name + " · 汉化.pdf")
                            } else {
                                vm.overlay = ""
                                vm.alert = "为避免漏页，请先完成当前范围的全部页面，或到页面列表勾选需要导出的成品。"
                            }
                        }
                        Line("download", "导出为 ZIP", "当前范围有 ${ready.size} 页成品，保留目录结构") {
                            pick.save(SaveTarget(ready.map { it.id }, true), lib.name + " · 汉化.zip")
                        }
                    } else SmallText("还没有可用的成品，请先完成翻译和排版。", Modifier.padding(12.dp))
                }
                "page" -> if (page != null) {
                    Title(page.name, Modifier.padding(horizontal = 12.dp), 19, 2)
                    SmallText(listOf(page.status, page.role, page.raw.optString("why")).filter { it.isNotBlank() }
                        .joinToString(" · "), Modifier.padding(12.dp))
                    if (page.error.isNotBlank()) SmallText(page.error, Modifier.padding(horizontal = 12.dp), colors.error)
                    for (flag in page.flags) SmallText(flag, Modifier.padding(horizontal = 12.dp), colors.tertiary)
                    val modes = listOf("auto", "body", "keep")
                    Segments(listOf("自动判断", "按正文", "保留原页"), modes.indexOf(page.mode), Modifier.padding(8.dp)) { i ->
                        if (page.mode != modes[i]) {
                            vm.overlay = ""
                            vm.ask("更改处理方式？", "本页将重新判断处理步骤，已有译文会保留。需要重新生成当前成品。", "更改") {
                                vm.call("mode", json("id" to page.id, "mode" to modes[i])) { vm.refresh() }
                            }
                        }
                    }
                    Line("edit", "校对台词和文字框") { vm.proof(page) }
                    if (page.hasPrevious) Line("split", "新旧对比", "逐句选回旧译或切换整页版本") { vm.compare(page) }
                    Line("list", "翻译范围", "按页码、区间或上次选择") { vm.overlay = "range" }
                    Line("play", "仅汉化当前页") { vm.request("auto", listOf(page), scoped = true) }
                    if (page.ready) Line("scan", "仅修复待检查文字框", "只检查漏译、行序疑点和未能嵌字的台词") {
                        vm.prepareFix(listOf(page))
                    }
                    Line("font", "用已有译文重排", "本地擦字和排版，不请求翻译接口") { vm.request("render", listOf(page)) }
                    Line("refresh", "重新翻译此页", "沿用文字框，可保留手动译文") { vm.overlay = "retryPage" }
                    Line("scan", "重新识别") { vm.request("rescan", listOf(page)) }
                    PanelDirection(vm, page)
                    if (page.ready) Line("check", if (page.raw.optBoolean("external")) "沿用外部编辑的成品" else "核对成品文件",
                        "校验工作库里的成品，发现改动后可选择沿用") { vm.checkOutput(page) }
                    if (page.ready && !page.raw.optBoolean("external")) Line("edit", "导入外部修订图",
                        "选择同尺寸的修订图，保留当前成品供对比和恢复") { vm.pickRevision(page, pick) }
                    Line("trash", "删除当前页", tint = colors.error) { vm.remove("pages", ids = listOf(page.id)) }
                }
                "space" -> {
                    val space = lib.spaces.firstOrNull { it.getInt("id") == vm.importSid } ?: return@Column
                    val sid = space.getInt("id")
                    Title(space.getString("name"), Modifier.padding(horizontal = 12.dp), 20)
                    Line("plus", "追加图片包") { vm.addImages(sid) }
                    Line("book", "设定、术语与译文记录") {
                        vm.overlay = ""
                        vm.call("memory", json("sid" to sid)) { vm.open(Screen.MEMORY, it) }
                    }
                    if (lib.spaces.size > 1) Line("merge", "合并其他空间到此处") { vm.overlay = "merge" }
                    Line("archive", "归档", "隐藏空间，可从归档列表恢复") {
                        vm.overlay = ""
                        vm.ask("归档此空间？", "图片包、成品和翻译记忆均会保留。", "归档") {
                            vm.call("archive", json("sid" to sid, "archived" to true)) { vm.refresh() }
                        }
                    }
                    Line("refresh", "清理空间缓存") { vm.remove("cache", sid) }
                    Line("trash", "删除整个空间", tint = colors.error) { vm.remove("space", sid) }
                }
                "merge" -> {
                    val target = lib.spaces.firstOrNull { it.getInt("id") == vm.importSid } ?: return@Column
                    Title("选择要合并的空间", Modifier.padding(12.dp), 19)
                    lib.spaces.filter { it.getInt("id") != vm.importSid }.forEach { other ->
                        val sid = vm.importSid
                        val label = other.getString("name")
                        Line("merge", label, "${other.getInt("packs")} 包 · ${other.getInt("total")} 页") {
                            vm.overlay = ""
                            vm.ask("确认合并空间？", "将「$label」并入「${target.getString("name")}」，保留目标空间术语，冲突项写入设定备查。合并后无法自动拆分。", "合并", true) {
                                vm.call("merge", json("sid" to sid, "other" to other.getInt("id"))) {
                                    vm.toast = "已合并，${it.array("conflicts").length()} 项术语冲突"
                                    vm.refresh(sid, true)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
