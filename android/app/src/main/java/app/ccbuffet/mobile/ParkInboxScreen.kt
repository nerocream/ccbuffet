package app.ccbuffet.mobile

import android.text.format.Formatter
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.*
import java.text.SimpleDateFormat
import java.util.*

@Composable internal fun ParkInboxScreen(vm: Workbench, model: ParkModel) {
    val context = LocalContext.current.applicationContext
    val inbox = remember { ParkInbox.of(context) }
    val revision by inbox.revision.collectAsStateWithLifecycle()
    var records by remember { mutableStateOf<List<ParkEntry>?>(null) }
    var filter by rememberSaveable { mutableIntStateOf(0) }
    var addText by remember { mutableStateOf(false) }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isNotEmpty()) {
            vm.task({ inbox.receive(context, uris, "", JobControl("暂存文件") {}) }) { added ->
                filter = 0
                vm.toast = if (added) "已存入待汉化" else "待汉化中已有这项内容"
            }
        }
    }
    val choose = {
        pick.launch(arrayOf("image/*", "application/pdf", "application/zip", "application/x-zip-compressed",
            "application/x-cbz", "application/vnd.comicbook+zip"))
    }
    LaunchedEffect(revision) {
        try { records = withContext(Dispatchers.IO) { inbox.entries() } }
        catch (e: CancellationException) { throw e }
        catch (_: Exception) { vm.alert = "无法打开待汉化，请检查设备空间" }
    }
    val scroll = rememberLazyListState()
    val newest = records?.firstOrNull()
    LaunchedEffect(newest?.key, newest?.added) {
        if (newest != null) {
            filter = 0
            scroll.scrollToItem(0)
        }
    }
    val origins = remember(vm.library) { vm.lib.raw.array("parkOrigins").objects().groupBy { it.getString("work") } }
    val rows = remember(records, origins, vm.running, vm.loading) {
        records.orEmpty().map { row ->
            val packs = origins[row.key].orEmpty()
            val first = packs.firstOrNull()
            val interrupted = row.state == "准备导入" || row.state.endsWith("正在获取原页")
            when {
                vm.busy -> row
                first != null -> row.copy(sid = first.getInt("sid"), uid = first.getString("uid"),
                    pid = if (packs.size == 1) first.getInt("pid") else 0,
                    state = when {
                        first.getInt("archived") != 0 -> "作品已归档，请先到空间恢复"
                        interrupted -> "进度已保留，可继续导入"
                        row.state.isBlank() || row.state.matches(Regex("""已导入 · \d+ 页""")) ->
                            "已导入 · ${packs.sumOf { it.getInt("total") }} 页"
                        else -> row.state
                    })
                row.sid != 0 -> row.copy(sid = 0, pid = 0, uid = "", state = "工作台中的图片包已移除，可重新导入")
                interrupted -> row.copy(state = "上次任务中断，可继续导入")
                else -> row
            }
        }
    }
    val shown = when (filter) {
        1 -> rows.filter { it.sid == 0 }
        2 -> rows.filter { it.isFile }
        3 -> rows.filter { it.sid != 0 }
        else -> rows
    }
    Column(Modifier.fillMaxSize()) {
        ParkHeader("待汉化") {
            ParkIcon("folder", "暂存本地文件", !vm.busy) { choose() }
            ParkIcon("plus", "添加链接或搜索词", !vm.busy) { addText = true }
        }
        ParkTabs(listOf("全部 ${rows.size}", "待导入", "本地文件", "已导入"), filter) { filter = it }
        if (records == null) LinearProgressIndicator(Modifier.fillMaxWidth())
        else LazyColumn(Modifier.fillMaxSize(), state = scroll, contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (rows.isEmpty()) {
                item {
                    ParkEmpty("inbox", "分享后，在这里继续",
                        "在 Hentai-Park 或其他应用里选择「分享」，再点「存入 ccbuffet 待汉化」。链接和文件只保存在本机，等你决定何时处理。") {
                        Button(onClick = { choose() }, enabled = !vm.busy) {
                            Glyph("folder", 18); Spacer(Modifier.width(8.dp)); Text("选择本地文件")
                        }
                        TextButton(onClick = { addText = true }) { Text("添加作品链接或搜索词") }
                    }
                }
                item {
                    Row(Modifier.fillMaxWidth().background(colors.surfaceContainer, tile).padding(16.dp),
                        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Glyph("info", 20, muted)
                        ParkHint("可一次接收多张图片，或单份 PDF、CBZ、ZIP。分享不会自动下载漫画或调用翻译服务。", lines = 4)
                    }
                }
            } else if (shown.isEmpty()) {
                item { ParkEmpty("inbox", "这里暂时没有内容", "切换到「全部」查看其他条目。") }
            } else {
                items(shown, key = { it.key }) { item -> InboxCard(vm, model, item, inbox) }
            }
        }
    }
    if (addText) {
        var value by remember { mutableStateOf("") }
        AlertDialog(onDismissRequest = { addText = false }, title = { ParkHeading("添加到待汉化") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedTextField(value, { value = it.take(8192) }, label = { Text("作品链接、编号或搜索词") },
                        modifier = Modifier.fillMaxWidth(), minLines = 2, maxLines = 5)
                    ParkHint("只在本机保存，稍后再搜索或读取章节。")
                }
            },
            confirmButton = {
                TextButton(enabled = value.isNotBlank() && !vm.busy, onClick = {
                    try {
                        val entry = ParkLinks.sharedText(value)
                        addText = false
                        filter = 0
                        model.save(vm, entry)
                    } catch (e: UserProblem) { vm.alert = e.reason; addText = false }
                }) { Text("保存") }
            },
            dismissButton = { TextButton(onClick = { addText = false }) { Text("取消") } })
    }
}

@Composable private fun InboxCard(vm: Workbench, model: ParkModel, item: ParkEntry, inbox: ParkInbox) {
    val context = LocalContext.current
    val time = remember(item.added) { SimpleDateFormat("MM.dd HH:mm", Locale.getDefault()).format(Date(item.added)) }
    val glyph = when (item.kind) {
        "pdf" -> "book"
        "cbz" -> "archive"
        "images" -> "gallery"
        else -> "search"
    }
    val ready = item.isFile || item.selected.isNotEmpty()
    Column(Modifier.fillMaxWidth().background(colors.surfaceContainer, tile).padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            if (item.ref != null) ParkMark(item.ref.site)
            else Box(Modifier.size(42.dp).background(colors.secondaryContainer, RoundedCornerShape(12.dp)),
                contentAlignment = Alignment.Center) { Glyph(glyph, 22, colors.onSecondaryContainer) }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                ParkHeading(item.title)
                val size = if (item.size > 0) " · " + Formatter.formatShortFileSize(context, item.size) else ""
                ParkHint(item.summary + size + "  ·  " + time)
            }
            ParkIcon("trash", "移除 ${item.title}", !vm.busy, muted) {
                vm.ask("从待汉化移除？", "将移除「${item.title}」和暂存文件，包括未完成章节的下载进度与已译页面。工作台里已导入的内容会保留。",
                    "移除", true) {
                    vm.task({ inbox.remove(item) }) { vm.toast = "已从待汉化移除" }
                }
            }
        }
        if (item.state.isNotBlank()) {
            Text(item.state, color = if (item.sid != 0) accent else muted, style = MaterialTheme.typography.bodySmall)
        }
        if (item.ref != null || item.sid != 0) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (item.ref != null) TextButton(onClick = { model.open(vm, item.ref) }, enabled = !vm.busy) {
                    Text(if (item.selected.isEmpty()) "查看作品与章节" else "调整章节")
                }
                if (item.sid != 0) TextButton(onClick = { model.reopen(vm, item) }, enabled = !vm.busy) {
                    Text("打开工作台")
                }
            }
        }
        if (item.sid != 0) {
            val saved = remember(vm.library, item.key) {
                vm.lib.raw.array("parkOrigins").objects().firstOrNull { row ->
                    row.optString("work") == item.key && row.optInt("archived") == 0 && row.optInt("ready") > 0
                }
            }
            if (saved != null) OutlinedButton(onClick = { vm.readLocal(saved.getInt("sid"), saved.getInt("pid")) },
                enabled = !vm.loading, modifier = Modifier.fillMaxWidth()) { Text("阅读汉化版") }
        }
        if (item.kind == "text") {
            Button(onClick = { model.reset(); model.submit(vm, item.title) }, enabled = !vm.busy) {
                Glyph("search", 18); Spacer(Modifier.width(8.dp)); Text("搜索作品")
            }
        }
        if (ready) ParkImportButtons(vm, model, item, false)
    }
}

@Composable internal fun ParkImportButtons(vm: Workbench, model: ParkModel, item: ParkEntry, saveFirst: Boolean) {
    val enabled = !vm.busy && (item.isFile || item.selected.isNotEmpty())
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        OutlinedButton(onClick = { model.start(vm, item, false, saveFirst) }, modifier = Modifier.weight(1f),
            colors = ButtonDefaults.outlinedButtonColors(contentColor = colors.onSurface),
            enabled = enabled, contentPadding = PaddingValues(10.dp)) {
            Text(if (item.sid == 0) "仅导入" else "继续导入")
        }
        Button(onClick = { model.start(vm, item, true, saveFirst) }, modifier = Modifier.weight(1.35f),
            enabled = enabled, contentPadding = PaddingValues(10.dp)) {
            Text(if (item.sid == 0) "导入并汉化" else "继续汉化", fontWeight = FontWeight.SemiBold)
        }
    }
}
