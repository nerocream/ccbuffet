package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject

/** Indices on the canvas follow the visible items, while edits always retain the complete page. */
internal class ProofOrder(blocks: List<JSONObject>, showKept: Boolean, cursor: Int) {
    private val active = blocks.indices.filterNot {
        blocks[it].optBoolean("skip") && blocks[it].optString("ocr_issue").isBlank()
    }
    val skipped = blocks.size - active.size
    val indices = if (showKept || active.isEmpty()) blocks.indices.toList() else active
    val index = indices.firstOrNull { it >= cursor } ?: indices.lastOrNull() ?: 0
    val position = indices.indexOf(index)
    val items = indices.map { blocks[it] }
}

@Composable fun ProofScreen(vm: Workbench) {
    val data = vm.param
    val page = vm.lib.pages.find { it.id == data.optInt("id") } ?: return
    val blocks = remember(data) { data.array("blocks").objects() }
    val size = data.getJSONArray("size")
    var cursor by rememberSaveable { mutableIntStateOf(0) }
    var showKept by rememberSaveable { mutableStateOf(false) }
    val order = remember(blocks, cursor, showKept) { ProofOrder(blocks, showKept, cursor) }
    val index = order.index
    val position = order.position
    var tool by rememberSaveable { mutableIntStateOf(0) }
    var details by rememberSaveable { mutableStateOf(false) }
    val item = blocks.getOrNull(index)
    val form = rememberScrollState()
    LaunchedEffect(index, tool) { form.scrollTo(0) }
    fun setBlocks(replacement: List<JSONObject>, target: Int = index) {
        vm.param = json("id" to page.id, "revision" to data.getString("revision"), "size" to size, "blocks" to replacement)
        cursor = target.coerceIn(0, replacement.lastIndex.coerceAtLeast(0))
        vm.dirty = true
    }
    fun update(field: String, value: Any) {
        if (item == null) return
        val edited = item.copyJson().put(field, value)
        setBlocks(blocks.toMutableList().also { it[index] = edited })
    }
    fun move(delta: Int) {
        val next = order.indices.getOrNull(position + delta) ?: return
        val list = blocks.toMutableList()
        list[index] = blocks[next]
        list[next] = blocks[index]
        setBlocks(list, next)
    }
    data.optJSONObject("offer")?.let { offer ->
        val target = offer.getInt("index")
        val current = blocks[target]
        val candidate = offer.getString("text")
        val same = candidate == current.getString("dst")
        fun dismiss() { vm.param = data.copyJson().apply { remove("offer") } }
        AlertDialog(
            onDismissRequest = ::dismiss,
            title = { Text(if (same) "与当前译文相同" else "单句重译") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                    SmallText(offer.getString("model"), color = accent)
                    SmallText("原文")
                    Text(current.getString("src"))
                    SmallText("当前译文")
                    Text(current.getString("dst").ifBlank { "未翻译" })
                    if (!same) {
                        SmallText("新译文")
                        Text(candidate, color = accent)
                        SmallText("采用后会填入校对框，保存后才会修改当前页。")
                    }
                }
            },
            dismissButton = { if (!same) TextButton(::dismiss) { Text("保留原译") } },
            confirmButton = {
                if (same) TextButton(::dismiss) { Text("知道了") }
                else TextButton({
                    val edited = current.copyJson().put("dst", candidate).put("candidate", candidate)
                    setBlocks(blocks.toMutableList().also { it[target] = edited }, target)
                }) { Text("采用新译") }
            }
        )
    }
    val marks = Markings(size.getInt(0), size.getInt(1), order.items, position, tool, { cursor = order.indices[it] }) { rect ->
        if (tool == 1) {
            val entry = json("box" to rect, "manual_box" to true, "vertical" to (rect[3] - rect[1] > rect[2] - rect[0]),
                "skip" to false, "src" to "", "dst" to "", "font_px" to 0, "angle" to 0)
            setBlocks(blocks + entry, blocks.size)
        } else if (tool == 2 && item != null) {
            val edited = item.copyJson().put("box", JSONArray(rect)).put("manual_box", true).put("poly", JSONArray())
            setBlocks(blocks.toMutableList().also { it[index] = edited })
        }
        tool = 0
    }

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val available = maxHeight
        val compact = available < 510.dp
        val wide = maxWidth >= 660.dp && maxWidth > available
        val art: @Composable (Modifier) -> Unit = { modifier ->
            Column(modifier) {
                Reader(vm, page, Modifier.weight(1f).fillMaxWidth().background(colors.surfaceContainerLowest), marks)
                Segments(listOf("选台词", "新增框", "重画此框"), tool, Modifier.fillMaxWidth()
                    .padding(horizontal = 14.dp, vertical = 8.dp), enabled = { it != 2 || item != null }) {
                    tool = it
                }
            }
        }
        val headerActions: @Composable () -> Unit = {
            if (order.skipped > 0 && order.skipped < blocks.size) {
                TextButton({
                    cursor = index
                    showKept = !showKept
                    tool = 0
                }) { Text(if (showKept) "隐藏保留项" else "保留项 ${order.skipped}") }
            }
            TextButton({ vm.saveProof(data, "") }, enabled = !vm.busy) { Text("仅保存") }
        }
        val editor: @Composable ColumnScope.() -> Unit = {
            if (!compact) {
                Header("校对台词", vm::back, "原图 · " + page.name) { headerActions() }
            } else {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Tool("back", "返回") { vm.back() }
                    Title("校对台词", Modifier.weight(1f), 16)
                    headerActions()
                }
            }
            if (!wide && available > 415.dp) {
                art(Modifier.fillMaxWidth().height((available * .38f).coerceAtMost(480.dp) + 60.dp))
            }
            Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(form).padding(horizontal = 16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)) {
                if (tool != 0) SmallText("在原图上拖出矩形框，覆盖完整文字。双指仍可缩放。", color = accent)
                if (item == null) {
                    Title("尚无台词", size = 18)
                    SmallText("点「新增框」，在原图的台词处拖动。输入原文或译文即可保存。")
                } else {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Tool("left", "上一句", position > 0) { cursor = order.indices[position - 1] }
                        Title("${position + 1} / ${order.items.size}", size = 15)
                        Tool("right", "下一句", position < order.items.lastIndex) { cursor = order.indices[position + 1] }
                        Row(Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.End) {
                            TextButton({ vm.suggest(data, index) },
                                enabled = !vm.busy && !item.optBoolean("skip") && item.optString("src").isNotBlank(),
                                contentPadding = PaddingValues(horizontal = 7.dp)) { Text("重译此句") }
                            TextButton({ details = !details },
                                contentPadding = PaddingValues(horizontal = 7.dp)) { Text(if (details) "收起" else "排版选项") }
                        }
                        Tool("trash", "删除台词", color = colors.error) {
                            vm.ask("删除第 ${position + 1} 句？", "保存校对后生效。此处的原文不会被擦除。", "删除", true) {
                                setBlocks(blocks.filterIndexed { i, _ -> i != index })
                                tool = 0
                            }
                        }
                    }
                    val choice = item.optString("ocr_method") == "置信度择优"
                    val issues = buildList {
                        if (choice) add("多次识别结果不同，已采用置信度最高的完整读数，请核对")
                        add(item.optString("embed_notice").ifBlank { item.optString("render_error") })
                        for (field in listOf("ocr_issue", "ocr_remote_error", "alignment_flag", "reason")) {
                            add(item.optString(field))
                        }
                    }.filter { it.isNotBlank() }.distinct()
                    val candidates = (item.array("ocr_candidates").strings() + item.array("ocr_suggestions").strings())
                        .distinct().filter { it.isNotBlank() }
                    if (item.has("panel")) SmallText("分镜 ${item.optInt("panel")} · 格内第 ${item.optInt("in_panel")} 句")
                    if (candidates.isNotEmpty() && (details || choice || item.optString("ocr_issue").isNotBlank())) {
                        var show by remember(index) { mutableStateOf(false) }
                        TextButton({ show = !show }) {
                            Text(if (show) "收起候选原文" else "候选原文 · ${candidates.size}")
                        }
                        if (show) {
                            SmallText("双指放大原图核对。选择候选后会解除保留，保存前仍可修改。")
                            candidates.forEach { src ->
                                Panel(pad = 12, onClick = {
                                    val updated = item.copyJson().put("src", src).put("skip", false)
                                        .put("ocr_issue", "").put("reason", "")
                                    setBlocks(blocks.toMutableList().also { it[index] = updated })
                                    show = false
                                }) {
                                    SmallText(if (src in item.array("ocr_suggestions").strings()) "视觉复核建议" else "识别候选", color = accent)
                                    Text(src)
                                }
                            }
                        }
                    }
                    if (issues.isNotEmpty()) SmallText(issues.joinToString(" · "), color = colors.tertiary)
                    if (details) {
                        Panel(pad = 12) {
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                Field(item.optString("font_px", "0"), "字号 · 0 自动", Modifier.weight(1f), numeric = true) { update("font_px", it) }
                                Field(item.optString("angle", "0"), "角度 ±90°", Modifier.weight(1f)) { update("angle", it) }
                            }
                            Field(item.optString("color"), "字色 · 留空自动", placeholder = "#153440") { update("color", it) }
                            if (item.optBoolean("manual_box"))
                                Option("整框擦除", item.optBoolean("full_erase"), "覆盖整个手绘框，可能同时擦除图案。") { update("full_erase", it) }
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                SmallText("阅读顺序", Modifier.weight(1f))
                                Tool("up", "台词前移", position > 0) { move(-1) }
                                Tool("down", "台词后移", position < order.items.lastIndex) { move(1) }
                            }
                        }
                    }
                    key(index) {
                        Field(item.optString("src"), "原文", lines = 2) { update("src", it) }
                        Field(item.optString("dst"), "译文", lines = 2, placeholder = "输入中文或选择补译空白") { update("dst", it) }
                    }
                    Segments(listOf("横排", "竖排", "保留原文"),
                        when { item.optBoolean("skip") -> 2; item.optBoolean("vertical") -> 1; else -> 0 },
                        Modifier.fillMaxWidth()) { selected ->
                        val edited = item.copyJson().put("skip", selected == 2)
                        if (selected < 2) edited.put("vertical", selected == 1) else showKept = true
                        setBlocks(blocks.toMutableList().also { it[index] = edited })
                    }
                    if (order.items.size > 1) {
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            items(order.items.size) { i ->
                                val entry = order.items[i]
                                val tone = if (i == position) accent else if (!entry.optBoolean("skip") && entry.optString("dst").isBlank())
                                    colors.tertiary else muted
                                Box(Modifier.size(39.dp).clip(small).background(tone.copy(.13f)).clickable { cursor = order.indices[i] },
                                    contentAlignment = Alignment.Center) { Text((i + 1).toString(), color = tone, fontSize = 14.sp) }
                            }
                        }
                    }
                    Spacer(Modifier.height(4.dp))
                }
            }
            Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Action("补译空白", Modifier.weight(1f), enabled = !vm.busy) { vm.saveProof(data, "fill") }
                Action("保存并重排", Modifier.weight(1.3f), "check", main = true, enabled = !vm.busy) { vm.saveProof(data, "render") }
            }
        }
        if (wide) {
            val panelWidth = (maxWidth * .44f).coerceIn(335.dp, 488.dp)
            Row(Modifier.fillMaxSize()) {
                art(Modifier.weight(1f).fillMaxHeight())
                VerticalDivider(color = colors.outlineVariant)
                Column(Modifier.width(panelWidth).fillMaxHeight(), content = editor)
            }
        } else {
            Column(Modifier.fillMaxSize(), content = editor)
        }
    }
}
