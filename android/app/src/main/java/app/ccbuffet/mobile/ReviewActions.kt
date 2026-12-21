package app.ccbuffet.mobile

import android.app.Application
import android.content.ContentResolver
import android.net.Uri
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.json.JSONObject

/** This direction applies to the printed panels inside a page, independently of reader gestures. */
internal fun Library.packKey(page: Page): JSONObject {
    val pack = packs.first { it.getInt("id") == page.pid }
    return json("sid" to sid, "pid" to page.pid, "uid" to pack.getString("uid"), "id" to page.id)
}

@Composable internal fun PanelDirection(vm: Workbench, page: Page) {
    val pack = vm.lib.packs.firstOrNull { it.getInt("id") == page.pid } ?: return
    val directions = listOf("auto", "ltr", "rtl")
    val index = directions.indexOf(pack.optString("reading", "auto"))
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Title("分镜阅读方向", size = 16)
        SmallText("仅作用于本图片包的识别和重译。保留手动排序，不改变阅读器翻页方式。")
        Segments(listOf("自动", "从左到右", "从右到左"), index, Modifier.fillMaxWidth()) { i ->
            if (i != index && !vm.busy) {
                val payload = vm.lib.packKey(page).put("direction", directions[i])
                vm.call("reading", payload) {
                    vm.refresh { vm.toast = "分镜方向已保存，下一次识别或重译时生效" }
                }
            }
        }
    }
}

internal fun Workbench.prepareFix(pages: List<Page>) {
    if (pages.isEmpty() || busy) return
    overlay = ""
    val target = lib.sid
    call("fixPlan", json("ids" to pages.map { it.id }, "sid" to target)) {
        if (lib.sid == target && !onShelf && screen in setOf(Screen.WORK, Screen.QUEUE)) {
            fixPlan = it
            overlay = "fix"
        }
    }
}

@Composable internal fun FixSheet(vm: Workbench) {
    val plan = vm.fixPlan ?: return
    val read = plan.getInt("read")
    val layout = plan.getInt("layout")
    val order = plan.getInt("order")
    val onlyOrder = plan.array("ordinary").length() == 0
    var checkOrder by rememberSaveable(plan.getString("revision")) { mutableStateOf(onlyOrder) }
    val targets = plan.array(if (checkOrder) "withOrder" else "ordinary")
    val selected = remember(targets) { List(targets.length()) { targets.getInt(it) }.toSet() }
    val paid = read > 0 || checkOrder
    Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Title(if (onlyOrder) "复核行序并重译" else "仅修复待检查文字框", size = 20, lines = 2)
        SmallText("本次涉及 ${targets.length()} 页 · 已跳过 ${plan.array("ids").length() - targets.length()} 页",
            color = accent, bold = true)
        if (read > 0) SmallText("$read 个文字框需要在本机复读。只补译能确认的台词。")
        if (layout > 0) SmallText("$layout 个文字框已有译文，将使用原译文重新排版。")
        if (order > 0 && onlyOrder) SmallText("这 $order 个已译框可能存在行序问题。仅在确认错行后重译对应台词。")
        else if (order > 0) Option("同时复核 $order 个已译框的行序", checkOrder,
            "仅本次生效。确认错行后会重译对应台词，可能产生费用。") { checkOrder = it }
        if (paid) SmallText("使用 ${plan.getString("profile")}，可能发送待译文字、术语及启用的上下文并产生费用。", color = colors.tertiary)
        else SmallText("仅在本机排版，无需调用翻译接口。", color = accent)
        SmallText("不上传图片。保留人工校对、艺术字和其他区域的画面。修复结果另存为 PNG，可从「新旧对比」恢复。")
        if (vm.lib.opts.optBoolean("pdf_auto", true) && vm.lib.pages.any { it.pdfPages > 0 &&
                it.id in selected })
            SmallText("自动合成 PDF 时，未选择的页面沿用原书。")
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Action("取消", Modifier.weight(1f)) { vm.overlay = "" }
            Action(if (onlyOrder) "复核并重译" else "确认修复", Modifier.weight(1.4f), main = true,
                enabled = !vm.busy && targets.length() > 0) {
                val request = json("action" to "fix", "ids" to plan.getJSONArray("ids"), "sid" to plan.getInt("sid"),
                    "revision" to plan.getString("revision"), "checkOrder" to checkOrder)
                vm.start(Request.Run(request, "局部修复"), "fix")
                vm.fixPlan = null
            }
        }
    }
}

internal fun Workbench.checkOutput(page: Page) {
    val key = lib.packKey(page)
    overlay = ""
    call("outputState", key) { state ->
        if (!state.optBoolean("modified") && !state.optBoolean("legacy") && !page.raw.optBoolean("external")) {
            toast = "成品与已保存的版本一致"
        } else {
            ask("沿用当前成品？", "将核对「${page.name}」的尺寸并记录当前图片的校验值，允许用于导出及合成 PDF。原图和校对保持不变。若想根据旧译文另存，请取消并选择重排。", "确认沿用") {
                call("approveOutput", key.put("revision", state.getString("revision"))) {
                    refresh { toast = "已核验并沿用成品" }
                }
            }
        }
    }
}

internal fun Workbench.pickRevision(p: Page, pick: Pickers) {
    val key = lib.packKey(p)
    overlay = ""
    call("outputState", key) { state ->
        if (state.optBoolean("modified")) {
            alert = "当前成品已改变。请先在页面菜单中核对成品文件。"
            return@call
        }
        key.put("revision", state.getString("revision"))
        key.put("pageName", p.name).put("packName", p.pack)
        pick.revision(key.toString())
    }
}

internal fun Workbench.confirmRevision(target: String, uri: Uri) {
    if (uri.scheme != ContentResolver.SCHEME_CONTENT) {
        alert = "请从系统文件选择器选择修订图"
        return
    }
    val key = JSONObject(target)
    val id = key.getInt("id")
    val label = "${key.remove("packName")} / ${key.remove("pageName")}"
    ask("沿用修订图？",
        "将所选图片作为「$label」的新成品。请确认页码和尺寸一致。\n\n当前成品会成为上一版，可在「新旧对比」中切回。只保留最近两版的对比记录。原图、台词和外部文件保持不变，不发送翻译请求。",
        "确认沿用") {
        task({ Documents.importRevision(getApplication<Application>(), uri, key) }) {
            refresh {
                if (page?.id == id && page?.ready == true) previewMode = 1
                toast = "已沿用修订图，可在「新旧对比」中切回"
            }
        }
    }
}
