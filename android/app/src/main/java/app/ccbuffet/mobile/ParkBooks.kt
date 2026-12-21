package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable internal fun savedParkBooks(): Set<String> {
    val context = LocalContext.current
    val inbox = remember { ParkInbox.of(context) }
    val revision by inbox.revision.collectAsStateWithLifecycle()
    val saved by produceState(emptySet<String>(), revision) {
        value = withContext(Dispatchers.IO) { inbox.entries().map { it.key }.toSet() }
    }
    return saved
}

@Composable private fun BookTitle(value: String) {
    Text(value, style = MaterialTheme.typography.titleSmall, fontFamily = FontFamily.Serif,
        fontWeight = FontWeight.SemiBold, minLines = 2, maxLines = 2, overflow = TextOverflow.Ellipsis)
}

@Composable private fun BookMeta(book: ParkBook, saved: Boolean) {
    BookTitle(book.title)
    ParkHint(book.subtitle, lines = 1)
    if (saved) Text("已在待汉化", style = MaterialTheme.typography.labelSmall, color = accent, maxLines = 1)
}

@Composable private fun BookRow(vm: Workbench, model: ParkModel, item: ParkBook, saved: Boolean) {
    Row(Modifier.fillMaxWidth().clip(tile).clickable { model.open(vm, item.ref) },
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        ParkCover(item, Modifier.width(80.dp))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            BookMeta(item, saved)
        }
        if (!saved) ParkIcon("inbox", "存入待汉化", !vm.busy, accent) { model.save(vm, item.entry(emptyList())) }
    }
}

@Composable internal fun BookGridRow(
    books: List<ParkBook>, columns: Int, vm: Workbench, model: ParkModel, saved: Set<String>,
) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        for (item in books) {
            Column(Modifier.weight(1f).clip(RoundedCornerShape(10.dp)).clickable { model.open(vm, item.ref) },
                verticalArrangement = Arrangement.spacedBy(4.dp)) {
                ParkCover(item, Modifier.fillMaxWidth())
                BookMeta(item, item.ref.key in saved)
            }
        }
        repeat(columns - books.size) { Spacer(Modifier.weight(1f)) }
    }
}

internal fun LazyListScope.parkBooks(books: List<ParkBook>, columns: Int, vm: Workbench, model: ParkModel, saved: Set<String>) {
    if (columns == 1) {
        items(books, key = { it.ref.key }, contentType = { "book" }) {
            BookRow(vm, model, it, it.ref.key in saved)
        }
    } else {
        items((books.size + columns - 1) / columns, key = { "grid-" + books[it * columns].ref.key },
            contentType = { "grid" }) { row ->
            val start = row * columns
            BookGridRow(books.subList(start, minOf(start + columns, books.size)), columns, vm, model, saved)
        }
    }
}

@Composable private fun PlaceholderText(modifier: Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(9.dp)) {
        for (width in listOf(.94f, .7f, .44f)) Spacer(Modifier.fillMaxWidth(width).height(11.dp)
            .background(colors.surfaceContainerHigh, CircleShape))
    }
}

@Composable internal fun BookSkeletons(columns: Int, rows: Int = if (columns == 1) 5 else 2) {
    Column(Modifier.fillMaxWidth().semantics { contentDescription = "正在加载作品" },
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        repeat(rows) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically) {
                if (columns == 1) {
                    Spacer(Modifier.width(80.dp).aspectRatio(.715f).background(colors.surfaceContainerHigh, rounded))
                    PlaceholderText(Modifier.weight(1f))
                } else repeat(columns) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Spacer(Modifier.fillMaxWidth().aspectRatio(.715f).background(colors.surfaceContainerHigh, rounded))
                        PlaceholderText(Modifier.fillMaxWidth())
                    }
                }
            }
        }
    }
}

// Adapts Hentai-Park's WorkListPosition.kt to both a single site and grouped search results.
private data class WorkAnchor(val ordinal: Int, val offset: Int)
private class WorkRows(val columns: Int, val sizes: List<Int>, val grouped: Boolean) {
    private val header = if (grouped) 1 else 0
    private fun rows(count: Int) = maxOf(header, (count + columns - 1) / columns)

    fun rowOf(ordinal: Int): Int? {
        var remaining = ordinal
        var first = header
        for (count in sizes) {
            if (remaining < count) return first + remaining / columns
            remaining -= count
            first += rows(count) + 2 * header
        }
        return null
    }

    fun ordinalOf(row: Int): Int? {
        var before = 0
        var first = header
        for (count in sizes) {
            if (row < first) return null
            if (count > 0 && row < first + rows(count)) return before + (row - first) * columns
            first += rows(count) + 2 * header
            before += count
        }
        return null
    }

    fun firstBook(layout: LazyListLayoutInfo): WorkAnchor? {
        var partial: WorkAnchor? = null
        for (item in layout.visibleItemsInfo) {
            val ordinal = ordinalOf(item.index) ?: continue
            val end = item.offset + item.size
            if (item.offset >= layout.viewportEndOffset || end <= layout.viewportStartOffset) continue
            val anchor = WorkAnchor(ordinal, item.offset)
            if (item.offset >= layout.viewportStartOffset && end <= layout.viewportEndOffset) return anchor
            if (partial == null) partial = anchor
        }
        return partial
    }
}

internal class ResultPosition {
    val scroll = LazyListState()
    private var columns = 0
    private var last: WorkAnchor? = null

    fun adapt(count: Int, groups: List<Int>, grouped: Boolean) {
        val old = columns
        columns = count
        if (old == 0 || old == count) return
        if (scroll.firstVisibleItemIndex == 0 && scroll.firstVisibleItemScrollOffset == 0) {
            last = null
            return
        }
        val layout = scroll.layoutInfo
        val from = WorkRows(old, groups, grouped)
        // After list -> grid, the work can be in the middle of a row. Keep that
        // exact work when switching back unless the user scrolled in between.
        val anchor = last?.takeIf { prior ->
            val row = from.rowOf(prior.ordinal)
            layout.visibleItemsInfo.any { it.index == row && it.offset == prior.offset }
        } ?: from.firstBook(layout) ?: from.ordinalOf(scroll.firstVisibleItemIndex)?.let { WorkAnchor(it, 0) }
        last = anchor
        if (anchor != null) WorkRows(count, groups, grouped).rowOf(anchor.ordinal)?.let { row ->
            scroll.requestScrollToItem(row, -anchor.offset)
        }
    }
}

@Composable internal fun BoxScope.BookProgress(
    position: ResultPosition, columns: Int, counts: List<Int>, grouped: Boolean = false,
) {
    val scroll = position.scroll
    val scope = rememberCoroutineScope()
    SideEffect { position.adapt(columns, counts, grouped) }
    val total = counts.sum()
    if (total == 0) return
    val current by remember(scroll, columns, counts, grouped) {
        val rows = WorkRows(columns, counts, grouped)
        derivedStateOf {
            if (scroll.firstVisibleItemIndex == 0) null
            else rows.firstBook(scroll.layoutInfo)?.ordinal?.plus(1)
        }
    }
    val ordinal = current ?: return
    val moving = scroll.isScrollInProgress
    var expanded by remember(scroll, columns) { mutableStateOf(true) }
    LaunchedEffect(scroll, moving) {
        if (!moving) delay(1600)
        expanded = moving
    }
    Surface(onClick = { scope.launch { scroll.scrollToItem(0) } }, shape = CircleShape, shadowElevation = 2.dp,
        color = colors.surfaceContainerHigh.copy(alpha = .95f), contentColor = colors.onSurface,
        modifier = Modifier.align(Alignment.BottomEnd).padding(end = 14.dp, bottom = 12.dp)
            .semantics { contentDescription = "回到顶部"; stateDescription = "已加载 $total 部，当前第 ${ordinal} 部" }) {
        Row(Modifier.heightIn(min = 48.dp).padding(horizontal = 14.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (expanded) Text("$ordinal / $total", style = MaterialTheme.typography.labelLarge, maxLines = 1)
            Glyph("toTop", 20, accent)
        }
    }
}
