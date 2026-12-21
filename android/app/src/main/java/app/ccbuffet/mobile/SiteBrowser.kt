package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable internal fun SiteScreen(vm: Workbench, model: ParkModel, browser: SiteBrowser) {
    val site = browser.site
    val tab = browser.active
    val focus = LocalFocusManager.current
    var filters by remember(tab) { mutableStateOf(false) }
    val refresh = { focus.clearFocus(); browser.request(refresh = true) }
    val submit = {
        focus.clearFocus()
        val word = browser.input.trim()
        val ref = ParkLinks.parse(word, site)
        when {
            word.isBlank() -> browser.back()
            ref != null -> model.open(vm, ref)
            word.contains("://") || word.length > 200 -> vm.toast = "请输入可识别的作品链接或 200 字以内的搜索词"
            else -> browser.search(word)
        }
        Unit
    }
    Column(Modifier.fillMaxSize()) {
        ParkHeader(site.title, { if (!browser.back()) model.leaveSite() }) {
            if (site == Site.EH || site == Site.PI) ParkIcon("key", "站点账号", !vm.busy) { model.account(site) }
            ParkIcon(if (model.list) "grid" else "list", if (model.list) "切换为网格" else "切换为列表") { model.toggleList() }
            ParkIcon("refresh", "刷新栏目", !tab.section.busy, click = refresh)
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).heightIn(min = 48.dp)
            .background(colors.surfaceVariant, CircleShape).padding(start = 16.dp, end = 2.dp),
            verticalAlignment = Alignment.CenterVertically) {
            BasicTextField(browser.input, { browser.input = it.take(8192) }, singleLine = true,
                cursorBrush = SolidColor(accent), textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { submit() }),
                modifier = Modifier.weight(1f).semantics { contentDescription = "站内搜索" }.padding(vertical = 10.dp),
                decorationBox = { field ->
                    Box {
                        if (browser.input.isEmpty()) Text("搜索本站作品或输入编号", color = muted, maxLines = 1,
                            overflow = TextOverflow.Ellipsis)
                        field()
                    }
                })
            if (browser.input.isNotEmpty() || browser.query.isNotEmpty())
                ParkIcon("x", "清空搜索", color = muted) { focus.clearFocus(); browser.back() }
            ParkIcon("search", "提交搜索", color = accent, click = submit)
        }
        Spacer(Modifier.height(4.dp))
        val spec = browser.spec
        val data = browser.catalog
        val search = browser.searchPage
        if (data != null) {
            Row(Modifier.fillMaxWidth().padding(end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                val labels = data.feeds.map { it.label } + if (search != null) listOf("搜索结果") else emptyList()
                val selected = if (browser.query.isNotEmpty()) data.feeds.size
                    else data.feeds.indexOfFirst { it.key == browser.channel }
                Box(Modifier.weight(1f)) {
                    ParkTabs(labels, selected, divider = false) { index ->
                        focus.clearFocus()
                        if (index < data.feeds.size) browser.choose(data.feeds[index].key)
                        else search?.let { browser.search(it.word) }
                    }
                }
                if (spec?.available == true) {
                    val count = tab.filters.count
                    TextButton(onClick = { focus.clearFocus(); filters = true }, contentPadding = PaddingValues(8.dp)) {
                        Glyph("tune", 17, accent)
                        Spacer(Modifier.width(5.dp))
                        Text(if (count == 0) "筛选" else "筛选 · $count", maxLines = 1)
                    }
                    if (count > 0) ParkIcon("x", "清除筛选", color = muted) { browser.applyFilters(SiteFilters()) }
                }
            }
            HorizontalDivider(color = colors.outlineVariant, thickness = .5.dp)
        }
        if (browser.query.isNotEmpty()) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                ParkHint("搜索结果 · ${browser.query}", Modifier.weight(1f), 1)
                TextButton(onClick = { focus.clearFocus(); browser.back() }) { Text("返回栏目") }
            }
        }
        if (filters && spec != null) {
            SiteFilterSheet(browser.feed?.label ?: "搜索结果", spec, tab.filters, { filters = false }) {
                filters = false
                browser.applyFilters(it)
            }
        }
        key(tab) {
            SiteResults(vm, model, site, tab.section, tab.position, refresh,
                allowAuto = !filters && model.accountSite == null) { browser.request(more = true) }
        }
    }
}

/** Both a channel and an individual search have one independent end of list. */
@Composable internal fun ColumnScope.SiteResults(
    vm: Workbench, model: ParkModel, site: Site, state: ParkSection, position: ResultPosition,
    refresh: () -> Unit, allowAuto: Boolean, more: () -> Unit,
) {
    val saved = savedParkBooks()
    val page = state.page
    if (page != null && state.error.isNotEmpty() && !state.retryMore) {
        Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) { RefreshFailure(state.error, refresh) }
    }
    val automatic = allowAuto && page?.more == true && !state.busy && state.error.isEmpty() && !state.autoPaused
    BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
        val columns = if (model.list) 1 else (maxWidth.value / 120f).toInt().coerceIn(2, 7)
        SiteRefreshList(Modifier.fillMaxSize(), position.scroll, state.refreshing, refresh,
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 64.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
            autoPage = if (automatic) page?.page else null, loadNext = more) {
            if (page != null) parkBooks(page.books, columns, vm, model, saved)
            when {
                state.refreshing -> Unit
                state.busy && page == null -> item { BookSkeletons(columns) }
                state.busy -> item {
                    Row(Modifier.fillMaxWidth().height(48.dp), horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                        Spacer(Modifier.width(8.dp))
                        ParkHint("正在加载下一页")
                    }
                }
                state.error.isNotEmpty() && (page == null || state.retryMore) -> item {
                    if (page == null) ParkEmpty("globe", "暂时无法加载", state.error) {
                        Row {
                            if (site == Site.EH || site == Site.PI) TextButton(onClick = { model.account(site) }) { Text("站点账号") }
                            Button(onClick = refresh) { Text("重试") }
                        }
                    } else Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        ParkHint("下一页加载失败。${state.error}", Modifier.weight(1f), 3)
                        TextButton(onClick = more) { Text("重试") }
                    }
                }
                page?.more == true -> item(key = "load-more") {
                    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                        if (state.autoPaused) ParkHint("连续多页没有新作品，已暂停自动加载")
                        TextButton(onClick = more, modifier = Modifier.fillMaxWidth()) { Text("加载更多") }
                    }
                }
                page == null || page.books.isEmpty() -> item {
                    ParkEmpty("book", "暂无作品", "可切换栏目或调整搜索条件") {
                        TextButton(onClick = refresh) { Text("刷新") }
                    }
                }
                else -> item { ParkHint("已显示 ${page.books.size} 部作品") }
            }
        }
        BookProgress(position, columns, listOf(page?.books?.size ?: 0))
    }
}
