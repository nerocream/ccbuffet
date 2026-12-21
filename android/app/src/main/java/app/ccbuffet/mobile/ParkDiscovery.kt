package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

// Follows Hentai-Park Android's scope selector, site shortcuts and independent feed previews.
@Composable internal fun ParkDiscovery(vm: Workbench, model: ParkModel) {
    var settings by remember { mutableStateOf(false) }
    var updates by remember { mutableStateOf(false) }
    var notices by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    val focus = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    val search = remember { FocusRequester() }
    val submit = { focus.clearFocus(); model.submit(vm) }
    val selected = model.scope
    val sites = model.enabled
    val home = model.query.isEmpty()
    val select: (Site?) -> Unit = { site ->
        menu = false
        model.scope = site
        if (home) {
            search.requestFocus()
            keyboard?.show()
        } else focus.clearFocus()
    }
    LaunchedEffect(sites, model.siteRevision, model.query, selected) { model.discover() }
    Column(Modifier.fillMaxSize()) {
        ParkHeader("发现") {
            if (!home) {
                ParkIcon(if (model.list) "grid" else "list", if (model.list) "切换为网格" else "切换为列表") { model.toggleList() }
            }
            ParkIcon("settings", "站点管理") { focus.clearFocus(); settings = true }
            ParkIcon("info", "组件与许可") { focus.clearFocus(); notices = true }
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).heightIn(min = 52.dp)
            .background(colors.surfaceVariant, CircleShape).padding(start = 4.dp, end = 2.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Box {
                Row(Modifier.clip(CircleShape).clickable { menu = true }.heightIn(min = 48.dp)
                    .semantics { contentDescription = "搜索范围" }.padding(horizontal = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(selected?.title ?: "全部", style = MaterialTheme.typography.labelLarge,
                        fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.widthIn(max = 85.dp))
                    Glyph("down", 15, muted)
                }
                DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                    for (site in listOf<Site?>(null) + sites) {
                        DropdownMenuItem(onClick = { select(site) }, leadingIcon = {
                            if (site == null) Glyph("globe", 23, muted) else ParkMark(site, 25)
                        }, text = {
                            Text(site?.title ?: "全部站点", color = if (site == selected) accent else colors.onSurface)
                        }, modifier = Modifier.semantics { this.selected = selected == site })
                    }
                }
            }
            VerticalDivider(Modifier.height(18.dp), color = muted.copy(.38f))
            BasicTextField(model.input, { model.input = it.take(8192) }, singleLine = true,
                cursorBrush = SolidColor(accent), textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { submit() }),
                modifier = Modifier.weight(1f).focusRequester(search).semantics { contentDescription = "搜索漫画" }
                    .padding(start = 12.dp, top = 12.dp, bottom = 12.dp),
                decorationBox = { field ->
                    Box {
                        if (model.input.isEmpty()) Text(if (selected == null) "关键词、编号或作品链接" else "搜本站或输入编号",
                            maxLines = 1, color = muted, overflow = TextOverflow.Ellipsis)
                        field()
                    }
                })
            if (model.input.isNotEmpty() || !home) ParkIcon("x", "清空搜索", color = muted) { focus.clearFocus(); model.reset() }
            ParkIcon("search", "提交搜索", color = accent, click = submit)
        }
        Spacer(Modifier.height(4.dp))
        if (model.input.isNotBlank()) {
            val refs = if (!model.input.contains("://"))
                (selected?.let { listOf(it) } ?: sites).mapNotNull { site ->
                    ParkLinks.parse(model.input, site)?.takeIf { it.site == site }
                } else listOfNotNull(ParkLinks.parse(model.input))
            if (refs.isNotEmpty()) LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically, contentPadding = PaddingValues(horizontal = 16.dp)) {
                item { ParkHint("直达作品") }
                items(refs) { ref -> AssistChip(label = { Text(ref.label) }, onClick = { focus.clearFocus(); model.open(vm, ref) }) }
            }
        }
        if (sites.isEmpty()) {
            ParkEmpty("globe", "尚未启用站点", "在站点管理中选择要浏览和搜索的站点。") {
                TextButton(onClick = { settings = true }) { Text("站点管理") }
            }
            ExternalShare(vm)
        } else if (home) {
            DiscoveryHome(vm, model, select) { site -> focus.clearFocus(); model.enter(site) }
        } else {
            val tabs = listOf<Site?>(null) + sites
            ParkTabs(tabs.map { it?.title ?: "全部" }, tabs.indexOf(selected)) { select(tabs[it]) }
            if (selected == null && sites.size > 1) AggregateResults(vm, model)
            else {
                val site = selected ?: sites.first()
                val state = model.sections[site] ?: ParkSection(busy = true)
                key(site, model.searchRevision) {
                    SiteResults(vm, model, site, state, model.position(selected),
                        refresh = { focus.clearFocus(); model.load(site, refresh = true) },
                        allowAuto = !menu && !settings && !updates && !notices && model.accountSite == null) {
                        model.load(site, more = true)
                    }
                }
            }
        }
    }
    if (settings) ParkSiteSettings(vm, model, { settings = false; updates = true }) { settings = false }
    if (updates) ParkUpdates(vm, model) { updates = false }
    if (notices) ParkNotices { notices = false }
}

@Composable private fun ColumnScope.DiscoveryHome(
    vm: Workbench, model: ParkModel, select: (Site) -> Unit, enter: (Site) -> Unit,
) {
    val sites = model.enabled
    val saved = savedParkBooks()
    val refreshing = sites.any { model.previews[it]?.landing?.section?.refreshing == true }
    BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
        val columns = (maxWidth.value / 120f).toInt().coerceIn(2, 7)
        val gap = if (maxWidth < 390.dp) 6.dp else 8.dp
        val width = ((maxWidth - 32.dp - gap * (sites.size - 1)) / sites.size)
            .coerceIn(58.dp, 92.dp).coerceAtLeast(58.dp * LocalDensity.current.fontScale)
        SiteRefreshList(Modifier.fillMaxSize(), model.homeScroll, refreshing,
            onRefresh = { sites.forEach { model.previews[it]?.refreshPreview() } },
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp)) {
            item(key = "shortcuts") {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        ParkHeading("漫画站点", Modifier.weight(1f))
                        ParkHint("点击进入站点")
                    }
                    LazyRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(gap)) {
                        items(sites, key = { it.key }) { site ->
                            Column(Modifier.clip(tile).background(colors.surfaceContainer).clickable { enter(site) }
                                .width(width).padding(horizontal = 3.dp, vertical = 11.dp),
                                horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                ParkMark(site, 36)
                                Text(site.title, style = MaterialTheme.typography.labelMedium, maxLines = 1,
                                    overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
                            }
                        }
                    }
                }
            }
            for (site in sites) {
                item(key = site.key) {
                    SitePreview(vm, model, site, columns, saved, { select(site) }, { enter(site) })
                }
            }
            item { ExternalShare(vm) }
        }
    }
}

@Composable private fun SitePreview(
    vm: Workbench, model: ParkModel, site: Site, columns: Int, saved: Set<String>, search: () -> Unit, enter: () -> Unit,
) {
    val portal = model.previews[site]
    val state = portal?.landing?.section
    val books = state?.page?.books.orEmpty()
    val label = portal?.catalog?.let { data -> data.feeds.firstOrNull { it.key == data.initial }?.label }
    val canExpand = books.size > columns
    val expanded = canExpand && portal?.expanded == true
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Row(Modifier.weight(1f).clip(small).heightIn(min = 48.dp).clickable {
                if (canExpand && portal != null) portal.expanded = !expanded else enter()
            }.semantics {
                if (canExpand) contentDescription = if (expanded) "收起预览" else "展开预览"
            }, horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                ParkMark(site, 28)
                ParkHeading(site.title, Modifier.weight(1f, fill = false))
                if (!label.isNullOrBlank()) ParkHint(label, Modifier.widthIn(max = 52.dp), lines = 1)
                if (canExpand) Box(Modifier.rotate(if (expanded) 180f else 0f)) { Glyph("down", 16, muted) }
            }
            TextButton(onClick = search, contentPadding = PaddingValues(horizontal = 8.dp),
                modifier = Modifier.semantics { contentDescription = "搜索" + site.title }) {
                Text("搜本站", color = muted)
            }
            TextButton(onClick = enter, contentPadding = PaddingValues(horizontal = 6.dp),
                modifier = Modifier.semantics { contentDescription = "进入" + site.title }) {
                Text("进入")
                Glyph("right", 16, accent)
            }
        }
        when {
            state == null || state.busy && state.page == null -> BookSkeletons(columns, 1)
            books.isNotEmpty() -> key(portal.landing.scroll) {
                for (row in books.take(if (expanded) columns * 3 else columns).chunked(columns)) {
                    BookGridRow(row, columns, vm, model, saved)
                }
            }
            state.error.isEmpty() -> ParkHint("暂无作品，可进入站点查看其他栏目")
        }
        if (state != null && state.error.isNotEmpty()) {
            Row(Modifier.fillMaxWidth().background(colors.surfaceContainer, rounded).padding(start = 12.dp),
                verticalAlignment = Alignment.CenterVertically) {
                ParkHint(state.error, Modifier.weight(1f), lines = 3)
                if (site == Site.EH || site == Site.PI) TextButton(onClick = { model.account(site) }) { Text("账号") }
                TextButton(onClick = {
                    portal.request(more = state.retryMore, refresh = !state.retryMore, tab = portal.landing)
                }) { Text("重试") }
            }
        }
    }
}

@Composable private fun ExternalShare(vm: Workbench) {
    val context = LocalContext.current
    val external = remember(context) { context.packageManager.getLaunchIntentForPackage("com.hentaipark.hentai_park") }
    Row(Modifier.fillMaxWidth().clip(tile).clickable {
        if (external == null) vm.home(Screen.INBOX)
        else try { context.startActivity(external) } catch (_: Exception) { vm.toast = "无法打开 Hentai-Park" }
    }.padding(vertical = 12.dp, horizontal = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
        Glyph("share", 22, accent)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(if (external != null) "打开 Hentai-Park" else "从其他应用分享", style = MaterialTheme.typography.titleSmall)
            ParkHint("分享作品链接或文件到「待汉化」，之后再处理。", lines = 3)
        }
        Glyph("right", 18, muted)
    }
}

@Composable private fun ColumnScope.AggregateResults(vm: Workbench, model: ParkModel) {
    val saved = savedParkBooks()
    val position = model.position(null)
    val sites = model.enabled
    val refreshing = sites.any { model.sections[it]?.refreshing == true }
    val focus = LocalFocusManager.current
    BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
        val columns = if (model.list) 1 else (maxWidth.value / 120f).toInt().coerceIn(2, 7)
        SiteRefreshList(Modifier.fillMaxSize(), position.scroll, refreshing, {
            focus.clearFocus()
            sites.forEach { model.load(it, refresh = true) }
        }, contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 64.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            for (site in sites) {
                val section = model.sections[site] ?: ParkSection(busy = true)
                val page = section.page
                item(key = site.key) {
                    Row(Modifier.fillMaxWidth().heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        ParkMark(site, 26)
                        Text(site.title, Modifier.weight(1f).clickable { model.enter(site) },
                            style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                        if (section.busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                        else if (page != null) ParkHint(if (page.total > 0) "共 ${page.total} 部" else "已载入 ${page.books.size} 部")
                    }
                }
                when {
                    page == null && section.busy -> item { BookSkeletons(columns, 1) }
                    page == null -> item { ParkHint("暂时无法加载") }
                    page.books.isEmpty() -> item { ParkHint("没有匹配的作品") }
                    else -> parkBooks(page.books, columns, vm, model, saved)
                }
                // Don't keep extending a top group at the expense of all the other sources.
                item(key = "end-" + site.key) {
                    if (section.error.isNotBlank()) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            ParkHint(section.error, Modifier.weight(1f), lines = 4)
                            if (site == Site.EH || site == Site.PI) TextButton(onClick = { model.account(site) }) { Text("账号") }
                            TextButton(onClick = { model.load(site, more = section.retryMore, refresh = !section.retryMore) }) { Text("重试") }
                        }
                    } else if (page?.more == true) {
                        TextButton(modifier = Modifier.fillMaxWidth(), enabled = !section.busy,
                            onClick = { model.load(site, more = true) }) { Text(if (section.busy) "正在加载" else "加载更多 · ${site.title}") }
                    } else HorizontalDivider(color = colors.outlineVariant, thickness = .5.dp)
                }
            }
        }
        BookProgress(position, columns, sites.map { model.sections[it]?.page?.books?.size ?: 0 }, grouped = true)
    }
}
