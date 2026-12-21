package app.ccbuffet.mobile

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/** The same parser as on desktop, with preview and no network access. */
@Composable fun RangeSheet(vm: Workbench) {
    val queue = vm.book
    val visible = vm.visible
    val current = listOfNotNull(vm.page?.id)
    val selected = vm.selection.toList()
    val shown = remember(visible) { visible.map { it.id } }
    val previous = remember(shown, vm.lib.lastRange) { shown.filter { it in vm.lib.lastRange } }
    var entry by rememberSaveable(stateSaver = TextFieldValue.Saver) { mutableStateOf(TextFieldValue()) }
    var initialized by rememberSaveable { mutableStateOf(false) }
    var fill by remember { mutableStateOf<List<Int>?>(when {
        initialized -> null
        vm.overlay == "retryPage" -> current
        else -> selected.ifEmpty { current }
    }) }
    var method by rememberSaveable { mutableIntStateOf(if (vm.overlay == "range") 0 else 1) }
    var keepManual by rememberSaveable { mutableStateOf(false) }
    var chosen by remember { mutableStateOf(emptyList<Page>()) }
    var error by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }

    fun clearPreview() {
        chosen = emptyList()
        error = ""
        note = ""
    }
    LaunchedEffect(entry.text, fill, queue, shown) {
        val preset = fill
        val spec = entry.text
        if (preset == null) delay(120)
        try {
            val result = withContext(Dispatchers.IO) {
                val input = json("queue" to queue.map { it.id }, "visible" to shown)
                if (preset == null) input.put("spec", spec)
                else input.put("fill", org.json.JSONArray(preset))
                Core.call("range", input)
            }
            if (preset != null) {
                val value = result.getString("spec")
                entry = TextFieldValue(value, TextRange(0, value.length))
                initialized = true
                fill = null
            }
            val ids = result.getJSONArray("ids")
            val actual = List(ids.length()) { ids.getInt(it) }.toSet()
            chosen = visible.filter { it.id in actual }
            error = result.optString("error")
            val hidden = result.optInt("hidden")
            note = "已选 ${chosen.size} 页，含 ${chosen.count { it.ready }} 页已有成品" +
                if (hidden > 0) "。已排除筛选隐藏的 $hidden 页" else ""
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            clearPreview()
            error = e.userMessage()
        }
    }
    Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Title("翻译范围", Modifier.weight(1f), 21)
            SmallText("队列共 ${queue.size} 页")
        }
        SmallText("用列表里的页码填写，例如 1-5, 8, 12-16。筛选后页码不变，重复页只处理一次。")
        OutlinedTextField(entry, {
            if (it.text != entry.text) {
                if (it.text.length > maxOf(32767, queue.size * (queue.size.toString().length + 3))) return@OutlinedTextField
                initialized = true
                fill = null
                clearPreview()
            }
            entry = it
        }, Modifier.fillMaxWidth(), label = { Text("需要汉化的页码") }, maxLines = 3, shape = rounded,
            isError = error.isNotEmpty(),
            trailingIcon = { if (entry.text.isNotEmpty()) Tool("x", "清空页码") {
                initialized = true
                fill = null
                entry = TextFieldValue()
                clearPreview()
            } })
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            for ((label, ids) in listOf("当前页" to current, "已勾选" to selected,
                (if (shown.size < queue.size) "筛选结果" else "全部页") to shown, "上次范围" to previous)) {
                TextButton({ clearPreview(); fill = ids }, enabled = ids.isNotEmpty(),
                    contentPadding = PaddingValues(horizontal = 8.dp)) { Text(label) }
            }
        }
        SmallText(error.ifBlank { note.ifBlank { "正在核对页码…" } }, color = if (error.isEmpty()) accent else colors.error)
        HorizontalDivider(color = colors.outlineVariant)
        Segments(listOf("继续汉化", "重新翻译", "重新识别", "局部修复"), method, Modifier.fillMaxWidth()) { method = it }
        when (method) {
            1 -> {
                SmallText(vm.lib.translationProfile, color = accent, bold = true)
                SmallText("已汉化页也会重译。沿用文字框，跳过旧译缓存，重新请求翻译接口。完成后可在「新旧对比」查看上一版。")
                Option("保留手动修改过的译文", keepManual) { keepManual = it }
            }
            3 -> SmallText("仅修复待检查文字框。先统计本地疑点，确认后再处理。保留已完成的其他台词和人工校对。")
            2 -> SmallText("重新识别并汉化会替换所选页的识别框、校对和译文，可能再次计费。", color = colors.tertiary)
            else -> SmallText("按队列顺序处理。已完成页会跳过，其余页面从已有进度继续。")
        }
        if (chosen.any { it.pdfPages > 0 }) {
            SmallText(if (vm.lib.opts.optBoolean("pdf_auto", true))
                "整本 PDF 中未选页使用原书页面，已有单页成品和校对保留。"
            else "已关闭自动合成 PDF。处理后可从导出菜单保存整本。")
        }
        val enabled = chosen.isNotEmpty() && !vm.busy && error.isEmpty() && fill == null
        fun applySelection() {
            vm.selection.clear()
            vm.selection.addAll(chosen.map { it.id })
            vm.overlay = ""
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Action("仅勾选", Modifier.weight(1f), enabled = enabled) { applySelection() }
            val verb = when (method) { 1 -> "重译"; 3 -> "检查"; else -> "汉化" }
            Action("$verb ${chosen.size} 页", Modifier.weight(1.15f), main = true, enabled = enabled) {
                applySelection()
                if (method == 3) vm.prepareFix(chosen)
                else vm.request(listOf("auto", "translate", "rebuild")[method], chosen, scoped = true, keepManual = keepManual)
            }
        }
    }
}
