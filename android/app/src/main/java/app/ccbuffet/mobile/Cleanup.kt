package app.ccbuffet.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import java.util.Locale

@Composable fun RemoveScreen(vm: Workbench) {
    val plan = vm.param
    val scope = plan.getString("scope")
    val cache = scope == "cache"
    val title = when (scope) {
        "space" -> "删除整个空间"
        "pack" -> "删除整个图片包"
        "pages" -> "删除所选页面"
        else -> "清理空间缓存"
    }
    val pages = remember(plan) { plan.array("pages").strings() }
    val note = when (scope) {
        "space" -> "所有图片包、校对、设定、术语及翻译记忆将被删除。要暂时隐藏，可改用归档。"
        "pack" -> "删除这个图片包的全部页面及其校对和图像缓存，包括筛选隐藏的页。保留空间及共享记忆。"
        "pages" -> "删除下列页面及其校对和图像缓存。空图片包会自动移除，保留空间及共享记忆。"
        else -> "清理所有图片包的文字蒙版和无字底图，下次重排时重新擦字。保留识别框、译文与成品。"
    }
    var more by remember { mutableStateOf(false) }
    val count = plan.getInt(if (cache) "translations" else "outputs")
    val opt = if (cache) "同时清理翻译缓存" else "同时删除可核实的应用内成品"
    fun run() {
        val payload = plan.copyJson().put(if (cache) "clear_translations" else "delete_outputs", more)
        vm.call("remove", payload) {
            val msg = it.getString("message")
            vm.pop()
            vm.resetFilter()
            vm.refresh { vm.toast = msg }
        }
    }
    Column(Modifier.fillMaxSize()) {
        Header(title, vm::back)
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            item {
                Panel {
                    Title(plan.getString("name"), size = 18, lines = 2)
                    SmallText("${plan.getInt("packs")} 包 · ${pages.size} 页", color = accent)
                    SmallText(note, color = colors.onSurface)
                    if (count > 0) Option(opt, more, if (cache) "共 $count 条，下次可能重新计费。" else "最多 $count 个，包含历史重排版本。") {
                        more = it
                    }
                    SmallText(if (cache) "历史用量记录会保留。" else "原文件和已导出到手机的文件不会修改。无关联的应用内副本可在「设置 · 存储管理」中导出或清理。")
                }
            }
            if (pages.isNotEmpty()) item { Heading("涉及页面", "共 ${pages.size} 页") }
            items(pages) { SmallText(it, Modifier.padding(vertical = 3.dp)) }
        }
        Action(title, Modifier.fillMaxWidth().padding(16.dp), if (cache) "refresh" else "trash", main = cache,
            danger = !cache, enabled = !vm.busy) {
            vm.ask("确认$title？", "「${plan.getString("name")}」 · ${pages.size} 页。" +
                if (more) "\n$opt。此操作无法撤销。" else "\n此操作无法撤销。", "确认" + if (cache) "清理" else "删除", true) { run() }
        }
    }
}

fun megabytes(bytes: Long): String = String.format(Locale.ROOT, "%.2f MiB", bytes / 1048576.0)

@Composable fun StorageScreen(vm: Workbench, pick: Pickers) {
    var current by remember { mutableIntStateOf(0) }
    var info by remember { mutableStateOf<JSONObject?>(null) }
    fun load(i: Int) {
        current = i
        info = null
        val area = if (i == 0) "imports" else "results"
        vm.call("loose", json("area" to area)) { info = it }
    }
    LaunchedEffect(vm.running) {
        while (vm.loading) kotlinx.coroutines.delay(30)
        load(current)
    }
    Column(Modifier.fillMaxSize()) {
        Header("存储管理", vm::back) {
            Tool("refresh", "重新检查", !vm.loading) { load(current) }
        }
        Segments(listOf("无关联原图副本", "无关联成品"), current,
            Modifier.padding(horizontal = 16.dp), enabled = { !vm.loading }) { load(it) }
        if (vm.running) ParkHint("处理期间只读，临时文件可能还在变化。任务结束后会自动更新列表。")
        val names = remember(info) { info?.array("names")?.strings().orEmpty() }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item {
                Panel {
                    Title(if (info == null) "正在检查" else "${names.size} 个文件 · ${megabytes(info!!.getLong("bytes"))}", size = 17)
                    SmallText("只列出删除工程记录后留下的应用内图片。仍在使用或已归档的页面、多页 TIFF 仍在引用的原图、手机相册和外部导出文件均不受影响。")
                    if (names.isNotEmpty()) {
                        Action("先导出 ZIP", Modifier.fillMaxWidth(), "download", enabled = !vm.busy) {
                            pick.save(SaveTarget(emptyList(), true, info), if (current == 0) "保留的原图副本.zip" else "保留的汉化成品.zip")
                        }
                    }
                }
            }
            items(names) {
                SmallText(if (current == 0) "${it.take(8)} · ${it.substringAfter('/')}" else it)
            }
        }
        if (names.isNotEmpty()) Action("清理以上 ${names.size} 个文件", Modifier.fillMaxWidth().padding(16.dp),
            "trash", danger = true, enabled = !vm.busy) {
            val plan = info ?: return@Action
            vm.ask("永久清理应用内文件？", "删除本列表中的 ${names.size} 个文件。未导出的文件无法恢复。", "确认清理", true) {
                vm.call("prune", plan) {
                    vm.toast = it.getString("message")
                    load(current)
                }
            }
        }
    }
}
