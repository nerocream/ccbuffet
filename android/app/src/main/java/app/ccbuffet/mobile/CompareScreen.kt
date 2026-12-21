package app.ccbuffet.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject

/** The screen only returns block IDs. The store rechecks identities and both editions on commit. */
@Composable fun CompareScreen(vm: Workbench) {
    val data = vm.param
    val page = vm.lib.pages.find { it.id == data.optInt("id") } ?: return
    val lines = remember(data) { data.array("lines").objects() }
    val changed = remember(lines) { lines.count { it.getBoolean("changed") } }
    val images = data.getBoolean("images")
    val canRestore = data.getBoolean("canRestore")
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var onlyChanges by rememberSaveable { mutableStateOf(changed > 0) }
    var selected by rememberSaveable { mutableStateOf<List<String>>(emptyList()) }
    val shown = remember(lines, onlyChanges) { lines.filter { !onlyChanges || it.getBoolean("changed") } }

    val options: @Composable ColumnScope.() -> Unit = {
        Header("新旧对比", vm::back, page.name) { Tag("$changed 处变化") }
        Column(Modifier.fillMaxWidth().padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Segments(listOf("逐句对比", "成品对比"), tab, Modifier.fillMaxWidth(),
                enabled = { it == 0 || images }) { tab = it }
            SmallText("上一版　" + data.getString("old"), lines = 2)
            SmallText("当前版　" + data.getString("new"), color = accent, lines = 2)
            if (tab == 0) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    SmallText(if (images) "勾选要采用的旧译" else "成品不全，仍可对照台词", Modifier.weight(1f))
                    TextButton({ onlyChanges = !onlyChanges }, enabled = changed > 0) {
                        Text(if (onlyChanges) "显示全部" else "只看变化")
                    }
                }
            } else {
                SmallText("左侧为上一版，右侧为当前版。拖动分界线对照，双击缩放。")
            }
            if (!canRestore) SmallText("处理方式已变，请先恢复原处理方式再切换整页。", color = colors.tertiary)
        }
    }
    val content: @Composable (Modifier) -> Unit = { modifier ->
        if (tab == 1) {
            Reader(vm, page, modifier.background(colors.surfaceContainerLowest), edition = data.getString("revision"))
        } else {
            LazyColumn(modifier, verticalArrangement = Arrangement.spacedBy(10.dp),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp)) {
                if (shown.isEmpty()) item { SmallText("两版均没有可显示的台词。") }
                items(shown) { line ->
                    val key = line.getString("key")
                    val checked = key in selected
                    val toggle = {
                        selected = if (checked) selected - key else selected + key
                    }
                    CompareLine(line, checked, if (key.isNotEmpty()) toggle else null)
                }
            }
        }
    }
    val actions: @Composable () -> Unit = {
        Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Action("切回上一版", Modifier.weight(1f), enabled = canRestore && !vm.busy) {
                vm.chooseEdition(data, null)
            }
            if (tab == 0) Action(if (selected.isEmpty()) "采用旧译" else "采用 ${selected.size} 句",
                Modifier.weight(1.1f), main = true, enabled = selected.isNotEmpty() && !vm.busy) {
                vm.chooseEdition(data, selected.toList())
            }
        }
    }
    BoxWithConstraints(Modifier.fillMaxSize()) {
        if (maxWidth >= 660.dp && maxWidth > maxHeight) {
            val side = (maxWidth * .42f).coerceIn(326.dp, 420.dp)
            Row(Modifier.fillMaxSize()) {
                Column(Modifier.width(side).fillMaxHeight()) {
                    Column(Modifier.weight(1f).verticalScroll(rememberScrollState()), content = options)
                    actions()
                }
                VerticalDivider(color = colors.outlineVariant)
                content(Modifier.weight(1f).fillMaxHeight())
            }
        } else Column(Modifier.fillMaxSize()) {
            options()
            content(Modifier.weight(1f).fillMaxWidth())
            actions()
        }
    }
}

@Composable private fun CompareLine(line: JSONObject, checked: Boolean, toggle: (() -> Unit)?) {
    val changed = line.getBoolean("changed")
    Panel(pad = 14, onClick = toggle) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(line.getString("src").ifBlank { "无原文" }, Modifier.weight(1f), fontSize = 15.sp, lineHeight = 22.sp)
            if (toggle != null) {
                SmallText("用旧译", color = if (checked) accent else muted)
                Checkbox(checked, null)
            } else Tag(if (changed) "仅对照" else "未变化", muted)
        }
        HorizontalDivider(color = colors.outlineVariant)
        for ((key, label) in listOf("old" to "上一版", "new" to "当前版")) {
            val active = changed && (key == "old") == checked
            val tint = if (active) accent else muted
            Row(horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.Top) {
                SmallText(label, color = tint)
                Text(line.getString(key), Modifier.weight(1f), color = if (active) tint else colors.onSurface,
                    fontSize = 15.sp, lineHeight = 22.sp)
            }
        }
    }
}
