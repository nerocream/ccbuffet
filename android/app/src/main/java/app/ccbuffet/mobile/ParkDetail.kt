package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.SecureFlagPolicy
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.withContext

@Composable internal fun ParkDetail(vm: Workbench, model: ParkModel, ref: ParkRef) {
    val book = model.book
    val refresh = { model.read(ref, refresh = true) }
    Column(Modifier.fillMaxSize()) {
        ParkHeader(ref.site.title, { model.returnFromDetail(vm) }) {
            if (ref.site == Site.PI || ref.site == Site.EH)
                ParkIcon("key", "站点账号", !vm.busy) { model.account(ref.site) }
            ParkIcon("refresh", "重新加载", !model.detailRefreshing && (book != null || model.detailError.isNotEmpty()), click = refresh)
        }
        if (book == null) {
            if (model.detailError.isEmpty() && !model.detailRefreshing) LinearProgressIndicator(Modifier.fillMaxWidth())
            else SiteRefreshList(Modifier.weight(1f).fillMaxWidth(), model.chapterList, model.detailRefreshing, refresh) {
                if (model.detailError.isNotEmpty()) item {
                    ParkEmpty("globe", "暂时无法打开作品", model.detailError) {
                        Button(onClick = refresh) { Text("重试") }
                        TextButton(onClick = { model.save(vm, ParkEntry(ref.key, ref.label, "work", ref)) },
                            enabled = !vm.busy) { Text("仅保留链接") }
                    }
                }
            }
            return@Column
        }
        val local = remember(vm.library, ref) {
            vm.lib.raw.array("parkOrigins").objects().filter { it.optString("work") == ref.key && it.optInt("archived") == 0 }
        }
        val context = LocalContext.current
        val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
        LaunchedEffect(book, lifecycle, vm.running, local) {
            if (lifecycle != Lifecycle.State.RESUMED || vm.running) return@LaunchedEffect
            val options = ReaderOptions.load(context, ref.key)
            if (!options.prime || options.preload == 0) return@LaunchedEffect
            val first = model.resumeChapter(book) ?: book.chapters.firstOrNull() ?: return@LaunchedEffect
            if (local.any { it.optString("identity") == ref.chapterKey(first.id) }) return@LaunchedEffect
            try {
                delay(300)
                model.previewPage(book, first, options)
                awaitCancellation()
            } finally { model.stopPreview() }
        }
        val choice = model.selected
        val item = book.entry(book.chapters.map { it.id }.filter { it in choice })
        SiteRefreshList(Modifier.weight(1f).fillMaxWidth(), model.chapterList, model.detailRefreshing, refresh,
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 6.dp)) {
            if (model.detailError.isNotEmpty()) item { RefreshFailure(model.detailError, refresh) }
            item {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    ParkCover(book, Modifier.width(112.dp), fit = true)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        SelectionContainer { ParkHeading(book.title) }
                        if (book.subtitle.isNotBlank()) ParkHint(book.subtitle, lines = 4)
                        ParkHint(book.ref.label)
                        TextButton(onClick = { model.save(vm, item) }, enabled = !vm.busy,
                            contentPadding = PaddingValues(horizontal = 4.dp)) {
                            Glyph("inbox", 18, accent)
                            Spacer(Modifier.width(6.dp))
                            Text("存入待汉化")
                        }
                    }
                }
                if (book.chapters.isNotEmpty()) {
                    val last = model.resumeChapter(book)
                    Spacer(Modifier.height(12.dp))
                    Button(onClick = { model.chapter = last ?: book.chapters.first() }, modifier = Modifier.fillMaxWidth()) {
                        Glyph("book", 19)
                        Spacer(Modifier.width(8.dp))
                        Text(if (last == null) "开始阅读" else "继续阅读 · 第 ${model.readPage(book, last) + 1} 页")
                    }
                }
                if (local.isNotEmpty()) {
                    val first = local.firstOrNull { it.optInt("ready") > 0 } ?: local.first()
                    OutlinedButton(onClick = { vm.readLocal(first.getInt("sid"), first.getInt("pid")) },
                        enabled = !vm.loading, modifier = Modifier.fillMaxWidth()) {
                        Text(if (first.optInt("ready") > 0) "阅读汉化版" else "阅读本地原图")
                    }
                }
                if (book.description.isNotBlank()) {
                    Spacer(Modifier.height(16.dp))
                    SelectionContainer { ParkHint(book.description, lines = 8) }
                }
                Spacer(Modifier.height(18.dp))
                HorizontalDivider(color = colors.outlineVariant)
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp), verticalAlignment = Alignment.CenterVertically) {
                    ParkHeading("章节", Modifier.padding(end = 10.dp))
                    ParkHint("已选 ${choice.size} / ${book.chapters.size}", Modifier.weight(1f))
                    if (book.chapters.size > 1) TextButton(onClick = {
                        model.selected = if (choice.size == book.chapters.size) emptySet()
                            else book.chapters.map { it.id }.toSet()
                    }) { Text(if (choice.size == book.chapters.size) "取消全选" else "全选") }
                }
                if (book.chapters.isEmpty()) ParkHint("原站未提供可导入的章节，可暂存链接后再试。")
            }
            items(book.chapters, key = { it.id }) { chapter ->
                val selected = chapter.id in choice
                val label = if (book.chapters.size == 1 && chapter.title == book.title) "全本" else chapter.title
                Row(Modifier.fillMaxWidth().clip(rounded).clickable { model.chapter = chapter }
                    .padding(end = 12.dp).heightIn(min = 54.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Checkbox(selected, onCheckedChange = {
                        model.selected = if (it) choice + chapter.id else choice - chapter.id
                    }, modifier = Modifier.semantics { contentDescription = "选择导入 · $label" })
                    Text(label, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
                    Glyph("right", 18, muted)
                }
                HorizontalDivider(Modifier.padding(start = 56.dp), thickness = .5.dp, color = colors.outlineVariant)
            }
        }
        HorizontalDivider(color = colors.outlineVariant)
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            ParkHint("点章节阅读，勾选需要导入的章节。")
            ParkImportButtons(vm, model, item, true)
        }
    }
}

@Composable internal fun ParkSiteSettings(vm: Workbench, model: ParkModel, updates: () -> Unit, dismiss: () -> Unit) {
    AlertDialog(onDismissRequest = dismiss, title = { ParkHeading("站点管理") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                ParkHint("进入发现页会自动请求所有已开启站点的预览。搜索词只发给所选站点。账号与 Hentai-Park 相互独立。", lines = 5)
                Spacer(Modifier.height(12.dp))
                for (site in Site.entries) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        ParkMark(site, 28)
                        Text(site.title, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                        if (site == Site.EH || site == Site.PI)
                            ParkIcon("key", "${site.title} 登录") { dismiss(); model.account(site) }
                        Switch(site in model.enabled, onCheckedChange = { model.include(site, it) })
                    }
                }
                HorizontalDivider(color = colors.outlineVariant)
                TextButton(onClick = updates, enabled = !vm.busy) {
                    Glyph("refresh", 17, accent)
                    Spacer(Modifier.width(8.dp))
                    Text("官方插件更新")
                }
                ParkHint("Hentai-Park 核心 v$PARK_CORE_VERSION")
            }
        }, confirmButton = { TextButton(onClick = dismiss) { Text("完成") } })
}

@Composable internal fun ParkAccountDialog(model: ParkModel, site: Site) {
    val values = remember(site) { mutableStateMapOf<String, String>() }
    val login = model.login
    val dismiss = { values.clear(); model.closeLogin() }
    AlertDialog(onDismissRequest = dismiss, title = { ParkHeading(site.title + " · 站点账号") },
        properties = DialogProperties(securePolicy = SecureFlagPolicy.SecureOn),
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (model.loginBusy) LinearProgressIndicator(Modifier.fillMaxWidth())
                if (model.loginError.isNotEmpty()) Text(model.loginError, color = colors.error)
                if (login?.configured == true) Text("已配置 " + login.name)
                else if (login != null) {
                    ParkHint("仅向原站提交登录信息，会话由站点组件保存在本机。请使用你自己的账号。", lines = 4)
                    for (f in login.fields) {
                        OutlinedTextField(values[f.key].orEmpty(), { values[f.key] = it.take(8192) },
                            modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !model.loginBusy,
                            label = { Text(f.label + if (f.optional) "（可选）" else "") },
                            keyboardOptions = KeyboardOptions(keyboardType = if (f.secret) KeyboardType.Password else KeyboardType.Text),
                            visualTransformation = if (f.secret) PasswordVisualTransformation() else VisualTransformation.None)
                    }
                }
            }
        },
        confirmButton = {
            when {
                login == null -> TextButton(onClick = { model.updateLogin() }, enabled = !model.loginBusy) { Text("重试") }
                login.configured -> TextButton(onClick = { model.updateLogin(emptyMap()) }, enabled = !model.loginBusy) { Text("退出登录") }
                else -> TextButton(onClick = {
                    val submitted = values.toMap()
                    values.clear()
                    model.updateLogin(submitted)
                }, enabled = !model.loginBusy && login.fields.isNotEmpty() &&
                    login.fields.all { it.optional || !values[it.key].isNullOrBlank() }) { Text("登录") }
            }
        },
        dismissButton = { TextButton(onClick = dismiss) { Text("关闭") } })
}

@Composable internal fun ParkNotices(dismiss: () -> Unit) {
    val context = LocalContext.current.applicationContext
    var tab by remember { mutableIntStateOf(0) }
    val text by produceState(emptyList<String>(), tab) {
        val name = listOf("Park-组件说明.txt", "Hentai-Park-AGPL-3.0.txt", "Park-Licenses.txt")[tab]
        value = withContext(Dispatchers.IO) {
            context.assets.open("notices/" + name).bufferedReader().use {
                it.readText().replace("\r\n", "\n").split("\n\n").flatMap { section -> section.chunked(1400) }
            }
        }
    }
    AlertDialog(onDismissRequest = dismiss, title = { ParkHeading("组件与许可") },
        text = {
            Column {
                ParkTabs(listOf("说明", "AGPL v3", "依赖"), tab) { tab = it }
                key(tab) {
                    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 390.dp),
                        contentPadding = PaddingValues(top = 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        items(text) { paragraph -> SelectionContainer { Text(paragraph, style = MaterialTheme.typography.bodySmall) } }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = dismiss) { Text("关闭") } })
}
