package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import org.json.JSONArray
import org.json.JSONObject

@Composable fun SpaceScreen(vm: Workbench) {
    val lib = vm.lib
    var archived by rememberSaveable { mutableStateOf(false) }
    val spaces = if (archived) lib.archived else lib.spaces
    Column(Modifier.fillMaxSize()) {
        Header("漫画空间") {
            if (lib.spaces.isNotEmpty()) Tool("checklist", "跨空间批量处理", !vm.busy) { vm.open(Screen.BATCH) }
            Tool("plus", "新建空间", !vm.busy) { vm.addImages(0) }
        }
        Segments(listOf("使用中  ${lib.spaces.size}", "已归档  ${lib.archived.size}"), if (archived) 1 else 0,
            Modifier.fillMaxWidth().padding(horizontal = 16.dp)) { archived = it == 1 }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (spaces.isEmpty()) item {
                Column(Modifier.fillMaxWidth().padding(vertical = 64.dp), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    Glyph(if (archived) "archive" else "library", 38, muted)
                    Title(if (archived) "暂无归档" else "新建漫画空间", size = 19)
                    if (!archived) {
                        SmallText("每部漫画可有多个图片包，共享人物设定和术语。")
                        Action("导入图片包", icon = "plus", main = true, enabled = !vm.busy) { vm.addImages(0) }
                    }
                }
            }
            items(spaces, key = { it.getInt("id") }) { space ->
                val id = space.getInt("id")
                val total = space.getInt("total")
                val count = space.getInt("done")
                val active = id == lib.sid && !archived
                fun enter() {
                    if (archived) {
                        vm.call("archive", json("sid" to id, "archived" to false)) {
                            archived = false
                            vm.refresh(id, true) { vm.toast = "空间已恢复" }
                        }
                    } else vm.switch(id)
                }
                Panel(onClick = { if (!vm.loading && (!archived || !vm.running)) enter() }) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Box(Modifier.size(43.dp).background(if (active) colors.primaryContainer else colors.surfaceVariant, rounded),
                            contentAlignment = Alignment.Center) { Glyph(if (archived) "archive" else "book", 23, if (active) accent else muted) }
                        Column(Modifier.weight(1f)) {
                            Title(space.getString("name"), size = 16, lines = 2)
                            SmallText("${space.getInt("packs")} 个图片包 · $total 页")
                        }
                        if (archived) TextButton({ enter() }, enabled = !vm.busy) { Text("恢复") }
                        else Tool("more", "管理空间 " + space.getString("name"), !vm.busy) { vm.importSid = id; vm.overlay = "space" }
                    }
                    if (total > 0) {
                        LinearProgressIndicator(progress = { count.toFloat() / total }, modifier = Modifier.fillMaxWidth(),
                            trackColor = colors.outlineVariant, drawStopIndicator = {})
                    }
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        SmallText("已有成品 $count / $total", Modifier.weight(1f))
                        if (active) Tag("当前空间")
                        if (!archived && total > 0) TextButton(onClick = { vm.readLocal(id) }, enabled = !vm.loading) {
                            Text(if (count > 0) "阅读汉化版" else "阅读原图")
                        }
                    }
                    if (active && lib.packs.size > 1) {
                        HorizontalDivider(color = colors.outlineVariant)
                        lib.packs.forEach { pack ->
                            Row(Modifier.fillMaxWidth().clip(small).clickable(enabled = !vm.loading) {
                                vm.switch(id, pack.getInt("id"))
                            }.padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                                Glyph("folder", 18, muted)
                                SmallText(pack.getString("name"), Modifier.weight(1f).padding(horizontal = 10.dp),
                                    color = colors.onSurface, lines = 1)
                                SmallText("${pack.getInt("total")} 页")
                            }
                        }
                    }
                }
            }
            if (spaces.isNotEmpty() && !archived) item {
                Action("新建空间", Modifier.fillMaxWidth(), "plus", enabled = !vm.busy) { vm.addImages(0) }
            }
        }
    }
}

@Composable fun BatchScreen(vm: Workbench) {
    val spaces = vm.lib.spaces.filter { it.getInt("total") > 0 }
    var selected by rememberSaveable { mutableStateOf(listOf(vm.lib.sid)) }
    var keepManual by rememberSaveable { mutableStateOf(false) }
    val active = spaces.filter { it.getInt("id") in selected }
    val total = active.sumOf { it.getInt("total") }
    val enabled = total > 0 && !vm.busy
    fun run(action: String) {
        val preserve = action == "translate" && keepManual
        vm.call("batch", json("spaces" to active.map { it.getInt("id") })) { data ->
            val count = data.getJSONArray("ids").length()
            val label = when (action) {
                "translate" -> "批量重译"
                "ocr" -> "批量识别"
                else -> "批量汉化"
            }
            val plan = data.put("action", action).put("keepManual", preserve)
            fun start() = vm.start(Request.Run(plan, label), action)
            if (action == "ocr") start() else {
                val policy = if (action == "translate") {
                    val manual = if (preserve) "保留手动修改过的译文。" else "手动修改过的译文也会重译。"
                    "已完成页也会重新请求翻译，跳过旧译缓存。$manual"
                } else "已完成页会跳过。"
                vm.ask("$label $count 页？", "将按导入顺序处理 ${active.size} 个空间。$policy\n\n" +
                    "本次使用 ${vm.lib.translationProfile}。各空间分别发送文字及启用的上下文，可能产生费用。" +
                        (if (action == "auto") vm.lib.imageNotice else ""), label) { start() }
            }
        }
    }
    Column(Modifier.fillMaxSize()) {
        Header("批量处理", vm::back, "已选 ${active.size} 个空间 · $total 页") {
            TextButton({
                selected = if (active.size == spaces.size) emptyList() else spaces.map { it.getInt("id") }
            }, enabled = !vm.busy && spaces.isNotEmpty()) { Text(if (active.size == spaces.size) "取消全选" else "全选") }
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            item { SmallText("各空间的记忆和术语保持独立。批量汉化跳过已完成页，批量重译会处理全部可译页面。") }
            items(spaces, key = { it.getInt("id") }) { s ->
                val id = s.getInt("id")
                Panel(pad = 12) {
                    Option(s.getString("name"), id in selected, "${s.getInt("packs")} 包 · ${s.getInt("total")} 页",
                        enabled = !vm.busy) {
                        selected = if (it) selected + id else selected - id
                    }
                }
            }
        }
        Column(Modifier.padding(horizontal = 16.dp)) {
            Option("批量重译时保留手动译文", keepManual, enabled = !vm.busy) { keepManual = it }
        }
        Row(Modifier.padding(12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Action("本地识别", Modifier.weight(1f), enabled = enabled) { run("ocr") }
            Action("批量重译", Modifier.weight(1f), enabled = enabled) { run("translate") }
            Action("批量汉化", Modifier.weight(1f), main = true, enabled = enabled) { run("auto") }
        }
    }
}

@Composable fun MemoryScreen(vm: Workbench) {
    val data = vm.param
    val space = data.getJSONObject("space")
    val pairs = data.array("pairs")
    var tab by rememberSaveable { mutableIntStateOf(0) }
    val terms = data.array("terms").objects()
    val sources = data.array("sources")
    val sid = space.getInt("id")
    fun save(jump: JSONObject? = null) {
        vm.call("editMemory", json("sid" to sid, "name" to space.getString("name"),
            "notes" to space.getString("notes"), "terms" to terms)) {
            vm.pop()
            if (jump == null) vm.refresh { vm.toast = "空间记忆已保存" }
            else vm.refresh(sid, reset = true) {
                val source = vm.lib.pages.find { it.id == jump.optInt("page_id") && it.pid == jump.optInt("pid") }
                if (source == null) vm.toast = "已保存。此来源页已移除或尚未导入完整"
                else {
                    vm.pid = source.pid
                    vm.resumeWork()
                    vm.choose(source.id)
                    vm.previewMode = 0
                    vm.toast = "已定位 ${source.name} · 第 ${jump.optInt("position")} 框"
                }
            }
        }
    }
    fun commit(field: String, value: Any) {
        vm.dirty = true
        // Entries are copied independently. Do not re-encode a long source list on each keystroke.
        vm.param = json("space" to space, "terms" to data.array("terms"), "pairs" to pairs,
            "sources" to sources).put(field, value)
    }
    fun replace(i: Int, field: String, value: String) {
        val copy = terms.toMutableList()
        copy[i] = copy[i].copyJson().put(field, value).put("manual", 1)
        commit("terms", JSONArray(copy))
    }
    Column(Modifier.fillMaxSize()) {
        Header("空间记忆", vm::back) {
            TextButton({ save() }, enabled = !vm.busy) { Text("保存") }
        }
        Segments(listOf("设定", "术语", "译名来源", "近期译文"), tab,
            Modifier.fillMaxWidth().padding(horizontal = 16.dp)) { tab = it }
        key(tab) {
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                when (tab) {
                    0 -> {
                        item {
                            Panel {
                                Field(space.getString("name"), "空间名称") { commit("space", space.copyJson().put("name", it)) }
                                Field(space.getString("notes"), "人物关系、口吻和背景设定", lines = 6) {
                                    commit("space", space.copyJson().put("notes", it))
                                }
                                SmallText("设定和术语供此空间内的翻译使用。合并时保留目标空间的译名，冲突记录会写在这里。")
                            }
                        }
                    }
                    1 -> {
                        item {
                            SmallText("共 ${terms.size} 条术语 · 有分歧的自动译名暂停使用。可在「译名来源」中核对。", Modifier.padding(bottom = 8.dp))
                            Action("添加术语", Modifier.fillMaxWidth(), "plus") {
                                val fresh = json("src" to "", "dst" to "", "detail" to "", "manual" to 1)
                                commit("terms", JSONArray(listOf(fresh) + terms))
                            }
                        }
                        itemsIndexed(terms) { i, term ->
                            Panel(pad = 12) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    SmallText(when {
                                        term.optInt("manual") == 1 -> "人工优先"
                                        term.optBoolean("conflict") -> "译名有分歧 · 暂停使用"
                                        else -> "自动提取"
                                    }, Modifier.weight(1f))
                                    Tool("trash", "移除此术语", color = colors.error) {
                                        commit("terms", JSONArray(terms.filterIndexed { j, _ -> i != j }))
                                    }
                                }
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                    Field(term.getString("src"), "原文", Modifier.weight(1f)) { replace(i, "src", it) }
                                    Field(term.getString("dst"), "译名", Modifier.weight(1f)) { replace(i, "dst", it) }
                                }
                                Field(term.optString("detail"), "备注") { replace(i, "detail", it) }
                                var expanded by remember(term.optString("src"), i) { mutableStateOf(false) }
                                TextButton({ expanded = !expanded }) { Text(if (expanded) "收起人物资料" else "人物资料与用语") }
                                if (expanded) {
                                    for ((key, title) in listOf("aliases" to "别名和称呼", "relation" to "人物关系",
                                        "voice" to "说话口吻", "example" to "示例台词")) {
                                        Field(term.optString(key), title, lines = if (key == "example") 2 else 1) {
                                            replace(i, key, it)
                                        }
                                    }
                                }
                            }
                        }
                    }
                    2 -> {
                        item { SmallText(if (sources.length() == 0) "暂无带来源的译名。新提取的译名将在这里记录页码与框号。"
                            else "优先展示译名分歧。采用后点保存，后续翻译优先使用人工确定的译名。") }
                        val indices = terms.mapIndexed { i, term -> term.getString("src") to i }.toMap()
                        items(sources.length()) { j ->
                            val row = sources.getJSONObject(j)
                            val i = indices[row.getString("src")] ?: return@items
                            val term = terms[i]
                            val candidate = row.getString("dst")
                            Panel(pad = 14) {
                                val manual = term.optInt("manual") == 1
                                val conflict = !manual && row.optInt("conflict") == 1
                                SmallText(when { manual -> "人工优先"; conflict -> "译名分歧"; else -> "译名一致" } +
                                    " · 出现 ${row.optInt("hits")} 次", color = if (conflict) colors.tertiary else accent)
                                Text("${row.getString("src")} → $candidate")
                                SmallText("当前词表 · ${term.getString("dst")}")
                                if (!row.isNull("rel")) SmallText("${row.optString("pack_name")} / ${row.optString("rel")} · 第 ${row.optInt("position")} 框")
                                else SmallText("未记录来源页")
                                Row {
                                    TextButton({ replace(i, "dst", candidate) }, enabled = !manual || term.getString("dst") != candidate) {
                                        Text("采用此译名")
                                    }
                                    if (row.optInt("page_id") > 0)
                                        TextButton({ save(row) }, enabled = !vm.busy) { Text("保存并定位原文") }
                                }
                            }
                        }
                    }
                    else -> {
                        item { SmallText(if (pairs.length() == 0) "这里还没有译文。" else "展示最近 60 页中的最多 100 组译文。") }
                        items(pairs.length()) { i ->
                            val row = pairs.getJSONArray(i)
                            Panel(pad = 14) {
                                SmallText(row.getString(0), color = accent)
                                SmallText(row.getString(1))
                                Text(row.getString(2), fontSize = 16.sp, lineHeight = 23.sp)
                            }
                        }
                    }
                }
            }
        }
    }
}
