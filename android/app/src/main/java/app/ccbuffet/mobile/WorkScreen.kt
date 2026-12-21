package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*

@Composable private fun Welcome(vm: Workbench, pick: Pickers) {
    Column(Modifier.fillMaxSize()) {
        ParkHeader("ccbuffet") {
            ParkIcon("info", "使用说明") { vm.open(Screen.ABOUT) }
        }
        val works = vm.lib.comics
        LazyColumn(Modifier.weight(1f).fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally,
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item {
                Column(Modifier.widthIn(max = 560.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (works.isNotEmpty()) ComicShelfPreview(vm)
                    else ParkHeading("从哪里开始？")
                    Column(Modifier.fillMaxWidth().background(colors.surfaceContainer, tile).padding(4.dp)) {
                        Line("globe", "浏览漫画站点", "逛站点、搜索作品或直接阅读") { vm.home(Screen.DISCOVER) }
                        HorizontalDivider(Modifier.padding(start = 66.dp), color = colors.outlineVariant, thickness = .5.dp)
                        Line("inbox", "查看待汉化", "打开分享的作品、链接和文件") { vm.home(Screen.INBOX) }
                    }
                    Spacer(Modifier.height(4.dp))
                    ParkHeading("本地导入")
                    Column(Modifier.fillMaxWidth().background(colors.surfaceContainer, tile).padding(4.dp)) {
                        Line("folder", "导入文件夹", "按文件名顺序导入整部漫画") {
                            if (!vm.busy) { vm.importSid = 0; vm.importRun = false; pick.folder() }
                            else vm.toast = "请等待当前任务完成"
                        }
                        HorizontalDivider(Modifier.padding(start = 66.dp), color = colors.outlineVariant, thickness = .5.dp)
                        Line("gallery", "选择图片或 PDF") {
                            if (!vm.busy) { vm.importSid = 0; vm.importRun = false; pick.images() }
                            else vm.toast = "请等待当前任务完成"
                        }
                    }
                    ParkHint(if (works.isEmpty()) "导入后可在工作台查看原图、汉化和校对。"
                        else "从这里导入会新建空间。要追加章节，请进入作品后点右上角的加号。", lines = 3)
                }
            }
        }
    }
}

@Composable fun WorkScreen(vm: Workbench, pick: Pickers) {
    val lib = vm.lib
    val page = vm.page
    if (vm.onShelf) {
        Welcome(vm, pick)
        return
    }
    if (vm.fullScreen && page != null) {
        Box(Modifier.fillMaxSize().background(colors.surfaceContainerLowest)) {
            Reader(vm, page, Modifier.fillMaxSize())
            Row(Modifier.align(Alignment.TopEnd).padding(12.dp).background(Color.Black.copy(.72f), CircleShape)) {
                Tool("x", "退出全屏", color = Color.White) { vm.fullScreen = false }
            }
            Row(Modifier.align(Alignment.BottomCenter).padding(12.dp).background(colors.surface.copy(.94f), tile),
                verticalAlignment = Alignment.CenterVertically) { Pager(vm, page) }
        }
        return
    }
    BoxWithConstraints(Modifier.fillMaxSize()) {
        if (page != null && maxWidth >= 610.dp && maxWidth > maxHeight) {
            val side = (maxWidth * .40f).coerceIn(314.dp, 420.dp)
            Row(Modifier.fillMaxSize()) {
                WorkPreview(vm, page, Modifier.weight(1f).fillMaxHeight())
                VerticalDivider(color = colors.outlineVariant)
                Column(Modifier.width(side).fillMaxHeight().verticalScroll(rememberScrollState())
                    .padding(vertical = 4.dp), verticalArrangement = Arrangement.Center) {
                    WorkHeader(vm, page)
                    HorizontalDivider(Modifier.padding(horizontal = 14.dp), color = colors.outlineVariant)
                    WorkFooter(vm, page)
                }
            }
        } else {
            Column(Modifier.fillMaxSize()) {
                WorkHeader(vm, page)
                if (page == null) {
                    Column(Modifier.weight(1f).fillMaxWidth().padding(20.dp), verticalArrangement = Arrangement.Center,
                        horizontalAlignment = Alignment.CenterHorizontally) {
                        Glyph("search", 32, muted)
                        Spacer(Modifier.height(16.dp))
                        Title("没有符合条件的页面", size = 17)
                        TextButton({ vm.resetFilter() }) { Text("清除筛选") }
                    }
                    Action("打开页面列表", Modifier.fillMaxWidth().padding(16.dp), "list") { vm.open(Screen.QUEUE) }
                } else {
                    WorkPreview(vm, page, Modifier.weight(1f).fillMaxWidth())
                    WorkFooter(vm, page)
                }
            }
        }
    }
}

@Composable private fun WorkHeader(vm: Workbench, page: Page?) {
    val lib = vm.lib
    Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(start = 4.dp, end = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        ParkIcon("back", if (vm.fromComicShelf) "返回我的漫画" else "返回工作台首页") { vm.shelf() }
        Row(Modifier.weight(1f).clip(rounded).clickable { vm.overlay = "pack" }
            .padding(horizontal = 10.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f, fill = false)) {
                Title(lib.name, size = 17)
                val pack = lib.packs.find { it.getInt("id") == vm.pid }
                val note = if (pack == null) "全部图片包" else "第 ${pack.getInt("seq")} 包"
                val scope = if (vm.visible.size < vm.book.size) "筛选 ${vm.visible.size} 页" else "${vm.visible.size} 页"
                SmallText("$note · $scope" + if (vm.selection.isNotEmpty()) " · 选中 ${vm.range.size}" else "", lines = 1)
            }
            Spacer(Modifier.width(6.dp))
            Glyph("down", 16, muted)
        }
        Tool("plus", "导入图片包", !vm.busy) { vm.addImages() }
        Tool("share", "导出成品", !vm.busy) { vm.overlay = "export" }
    }
    Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 6.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Segments(listOf("原图", "汉化", "对照"), if (page?.ready == true) vm.previewMode else 0,
            Modifier.weight(1f), enabled = { it == 0 || page?.ready == true }) { vm.previewMode = it }
        Spacer(Modifier.width(5.dp))
        Tool("edit", "校对当前页", page != null && !vm.busy) { page?.let { vm.proof(it) } }
        Tool("more", "更多页面操作", page != null && !vm.busy) { vm.overlay = "page" }
    }
}

@Composable private fun WorkPreview(vm: Workbench, page: Page, modifier: Modifier) {
    Box(modifier.background(colors.surfaceContainerLowest)) {
        Reader(vm, page, Modifier.fillMaxSize())
        Row(Modifier.align(Alignment.TopEnd).padding(10.dp)
            .background(Color.Black.copy(.76f), rounded), verticalAlignment = Alignment.CenterVertically) {
            val hasEdition = vm.lib.pages.any { it.pid == page.pid && it.ready }
            TextButton(onClick = { vm.readLocal(pack = page.pid, start = page.id) },
                enabled = !vm.loading, contentPadding = PaddingValues(horizontal = 10.dp)) {
                Glyph("book", 17, Color.White)
                Spacer(Modifier.width(6.dp))
                Text(if (hasEdition) "阅读汉化版" else "阅读原图", color = Color.White, fontSize = 13.sp)
            }
            Tool("crop", "全屏预览", color = Color.White) { vm.fullScreen = true }
        }
    }
}

@Composable private fun WorkFooter(vm: Workbench, page: Page) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Tool("list", "页面列表") { vm.open(Screen.QUEUE) }
        Column(Modifier.weight(1f).clip(small).clickable { vm.open(Screen.QUEUE) }.padding(end = 4.dp)) {
            SmallText(page.name, color = colors.onSurface, lines = 1, bold = true)
            SmallText(page.status + when {
                page.error.isNotBlank() -> " · 点更多查看"
                page.ready && page.raw.optString("editionNote").isNotBlank() -> " · " + page.raw.optString("editionNote")
                page.needsReview -> " · 建议校对"
                page.mode == "keep" -> " · 原样保留"
                else -> ""
            }, color = statusColor(page), lines = 1)
        }
        Pager(vm, page)
    }
    if (!vm.running) {
        val range = vm.range
        Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Action("本地识别", Modifier.weight(1f), "scan", enabled = !vm.busy && range.isNotEmpty()) {
                vm.request("ocr", range)
            }
            Action("汉化 ${range.size} 页", Modifier.weight(1.16f), "play", true, !vm.busy && range.isNotEmpty()) {
                vm.request("auto", range)
            }
        }
    }
}


@Composable private fun Pager(vm: Workbench, page: Page) {
    val items = vm.visible
    val i = items.indexOf(page)
    Tool("left", "上一页", i > 0) { items.getOrNull(i - 1)?.let { vm.choose(it.id) } }
    val counter = if (items.size == vm.book.size) "${i + 1} / ${items.size}" else "第 ${vm.pageNumbers[page.id]} 页"
    Text(counter, Modifier.clip(small).clickable { vm.open(Screen.QUEUE) }.padding(vertical = 9.dp),
        fontSize = 14.sp, fontWeight = FontWeight.Medium)
    Tool("right", "下一页", i + 1 < items.size) { items.getOrNull(i + 1)?.let { vm.choose(it.id) } }
}

@Composable fun statusColor(page: Page): Color = when {
    page.error.isNotBlank() -> colors.error
    page.needsReview -> colors.tertiary
    page.ready -> accent
    else -> muted
}

@Composable fun QueueScreen(vm: Workbench) {
    val pages = vm.visible
    val range = vm.range
    val controls: @Composable () -> Unit = {
        Header("页面列表", vm::back, "显示 ${pages.size} 页" + if (vm.selection.isNotEmpty()) " · 已选 ${range.size} 页" else "") {
            Tool("folder", "切换图片包") { vm.overlay = "pack" }
            Tool("share", "导出成品", !vm.busy) { vm.overlay = "export" }
        }
        Column(Modifier.padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedTextField(vm.search, { vm.search = it; vm.selection.clear() }, Modifier.fillMaxWidth(), singleLine = true,
                placeholder = { Text("搜索文件名或图片包", color = muted) },
                leadingIcon = { Glyph("search", 20, muted) },
                trailingIcon = { if (vm.search.isNotEmpty()) Tool("x", "清空搜索") { vm.search = ""; vm.selection.clear() } },
                shape = rounded)
            Segments(listOf("全部", "未完成", "待检查", "有成品"), vm.filter, Modifier.fillMaxWidth()) {
                vm.filter = it; vm.selection.clear()
            }
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            TextButton({
                if (vm.selection.size == pages.size) vm.selection.clear()
                else { vm.selection.clear(); vm.selection.addAll(pages.map { it.id }) }
            }, enabled = pages.isNotEmpty()) { Text(if (vm.selection.size == pages.size && pages.isNotEmpty()) "取消全选" else "全选") }
            Row(Modifier.weight(1f).horizontalScroll(rememberScrollState())) {
                for ((menu, label) in listOf("range" to "翻译范围", "retranslate" to "重新翻译")) {
                    TextButton({ vm.overlay = menu }, enabled = !vm.busy && pages.isNotEmpty(),
                        contentPadding = PaddingValues(horizontal = 7.dp)) { Text(label) }
                }
            }
            if (vm.selection.isNotEmpty()) {
                if (vm.selection.size < pages.size) TextButton({ vm.selection.clear() }) { Text("清空", color = muted) }
                Tool("trash", "删除选中页面", !vm.busy, colors.error) { vm.remove("pages", ids = vm.selection.toList()) }
            } else if (vm.pid != 0 && !vm.busy) {
                TextButton({ vm.remove("pack", pack = vm.pid) }) { Text("删除整包", color = colors.error) }
            }
        }
    }
    val actions: @Composable () -> Unit = {
        if (!vm.running && range.isNotEmpty()) {
            Row(Modifier.fillMaxWidth().padding(14.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Action("识别 ${range.size} 页", Modifier.weight(1f), enabled = !vm.busy) { vm.request("ocr", range) }
                Action("汉化 ${range.size} 页", Modifier.weight(1f), main = true, enabled = !vm.busy) { vm.request("auto", range) }
            }
        }
    }
    val list: @Composable (Modifier) -> Unit = { modifier ->
        val state = rememberLazyListState(initialFirstVisibleItemIndex = pages.indexOfFirst { it.id == vm.pageId }.coerceAtLeast(0))
        LazyColumn(modifier, state = state, contentPadding = PaddingValues(horizontal = 14.dp, vertical = 2.dp),
            verticalArrangement = Arrangement.spacedBy(7.dp)) {
            if (pages.isEmpty()) item { SmallText("没有符合条件的页，试试清除筛选。", Modifier.padding(12.dp)) }
            items(pages, key = { it.id }) { page ->
                val selected = page.id in vm.checked
                Row(Modifier.fillMaxWidth().clip(rounded)
                    .background(if (vm.page?.id == page.id) colors.primaryContainer else colors.surface)
                    .clickable { vm.choose(page.id); vm.pop() }.padding(end = 12.dp, top = 7.dp, bottom = 7.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Checkbox(selected, {
                        if (it) vm.selection.add(page.id) else vm.selection.remove(page.id)
                    })
                    Column(Modifier.weight(1f)) {
                        Text(page.name, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        SmallText("第 ${vm.pageNumbers[page.id]} 页 · " + (page.error.ifBlank { page.flags.firstOrNull() ?: page.pack }), lines = 2)
                    }
                    Tag(page.status, statusColor(page))
                }
            }
        }
    }
    BoxWithConstraints(Modifier.fillMaxSize()) {
        if (maxWidth >= 660.dp && maxWidth > maxHeight) {
            val side = (maxWidth * .42f).coerceIn(326.dp, 420.dp)
            Row(Modifier.fillMaxSize()) {
                Column(Modifier.width(side).fillMaxHeight().verticalScroll(rememberScrollState())) {
                    controls()
                    actions()
                }
                VerticalDivider(color = colors.outlineVariant)
                list(Modifier.weight(1f).fillMaxHeight().padding(vertical = 8.dp))
            }
        } else {
            Column(Modifier.fillMaxSize()) {
                controls()
                list(Modifier.weight(1f))
                actions()
            }
        }
    }
}
