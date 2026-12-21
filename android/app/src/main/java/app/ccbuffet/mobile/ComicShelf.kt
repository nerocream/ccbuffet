package app.ccbuffet.mobile

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import org.json.JSONObject

// Bound the number of full-size source images in flight, even during a fast scroll.
// Each library snapshot owns its thumbnails. Removing a pack or reordering the
// library cannot reuse a cover from a different snapshot with the same integer id.
private val coverQueue = Dispatchers.IO.limitedParallelism(1)

internal class LocalCovers {
    private val images = object : LruCache<Int, Bitmap>(6 * 1024 * 1024) {
        override fun sizeOf(key: Int, value: Bitmap) = value.allocationByteCount
    }

    fun cached(id: Int): Bitmap? = images.get(id)

    suspend fun load(id: Int): Bitmap? = withContext(coverQueue) {
        cached(id)?.let { return@withContext it }
        ensureActive()
        val bytes = Core.bookCover(id)
        ensureActive()
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.also { images.put(id, it) }
    }
}

internal class ComicShelfState {
    var query by mutableStateOf("")
    var filter by mutableIntStateOf(0)
    val position = LazyGridState()
}

@Composable private fun LocalBookCover(covers: LocalCovers, id: Int, title: String, done: Int, total: Int) {
    val cover by key(covers, id) {
        produceState(covers.cached(id)) {
            if (value == null) try {
                value = covers.load(id)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // A removed or damaged first page must not block opening the other pages.
                value = null
            }
        }
    }
    val frame = RoundedCornerShape(10.dp)
    Box(Modifier.fillMaxWidth().aspectRatio(.715f).clip(frame).background(colors.surfaceContainerHigh)
        .border(.5.dp, colors.outlineVariant, frame), contentAlignment = Alignment.Center) {
        val bitmap = cover
        if (bitmap == null) Glyph("book", 28, muted)
        else Image(bitmap.asImageBitmap(), "$title 封面", Modifier.fillMaxSize(),
            contentScale = ContentScale.Crop, alignment = Alignment.TopCenter)
        Text(if (done == 0) "$total 页" else "$done / $total 页",
            color = Color.White, style = MaterialTheme.typography.labelSmall, maxLines = 1,
            overflow = TextOverflow.Ellipsis, modifier = Modifier.align(Alignment.BottomEnd).padding(6.dp)
                .background(Color.Black.copy(.72f), RoundedCornerShape(6.dp))
                .padding(horizontal = 6.dp, vertical = 2.dp))
    }
}

@Composable private fun ShelfBook(vm: Workbench, item: JSONObject, modifier: Modifier) {
    val id = item.getInt("id")
    val name = item.getString("name")
    val ready = item.optInt("done")
    val current = id == vm.lib.sid
    Column(modifier) {
        Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
            .semantics { contentDescription = if (current) "继续处理" else "打开工作台 · $name" }
            .clickable(enabled = !vm.loading) { if (current) vm.resumeWork() else vm.switch(id) },
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            LocalBookCover(vm.lib.covers, id, name, ready, item.getInt("total"))
            Text(name, style = MaterialTheme.typography.titleSmall, fontFamily = FontFamily.Serif,
                fontWeight = FontWeight.SemiBold, minLines = 2, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        Row(Modifier.fillMaxWidth().clip(small).clickable(enabled = !vm.loading) { vm.readLocal(id) }
            .heightIn(min = 44.dp), horizontalArrangement = Arrangement.spacedBy(5.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Glyph("book", 16, accent)
            Text(if (ready > 0) "阅读汉化版" else "阅读原图", color = accent,
                style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable internal fun ComicShelfPreview(vm: Workbench) {
    val works = vm.lib.comics
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            val enter = {
                // A fresh "view all" has no stale filter. Back from a reader or
                // the workbench uses the existing state instead of this entry.
                vm.comicShelf.run {
                    query = ""
                    filter = 0
                    position.requestScrollToItem(0)
                }
                vm.open(Screen.MY_COMICS)
            }
            Row(Modifier.weight(1f).clip(small).clickable(onClick = enter).heightIn(min = 48.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ParkHeading("我的漫画")
                ParkHint("${works.size} 本", lines = 1)
            }
            TextButton(onClick = enter, contentPadding = PaddingValues(horizontal = 4.dp)) {
                Text("查看全部")
                Glyph("right", 16, accent)
            }
        }
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val columns = ((maxWidth.value + 32f) / 120f).toInt().coerceIn(2, 4)
            val books = vm.lib.comicPreview.take(columns)
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                for (item in books) key(item.getInt("id")) { ShelfBook(vm, item, Modifier.weight(1f)) }
                repeat(columns - books.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

@Composable internal fun MyComicsScreen(vm: Workbench) {
    val shelf = vm.comicShelf
    val focus = LocalFocusManager.current
    val works = vm.lib.comics
    val results = remember(works, shelf.query, shelf.filter) {
        val query = shelf.query.trim()
        works.filter { book ->
            val done = book.optInt("done")
            val total = book.getInt("total")
            book.getString("name").contains(query, ignoreCase = true) && when (shelf.filter) {
                1 -> done == 0
                2 -> done in 1 until total
                3 -> done == total
                else -> true
            }
        }
    }
    fun change(query: String, filter: Int) {
        if (shelf.query != query || shelf.filter != filter) {
            shelf.position.requestScrollToItem(0)
            shelf.query = query
            shelf.filter = filter
        }
    }
    Column(Modifier.fillMaxSize().imePadding()) {
        ParkHeader("我的漫画", back = { vm.back() }) {
            ParkHint("共 ${results.size} 本", Modifier.padding(end = 10.dp), lines = 1)
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).heightIn(min = 52.dp)
            .background(colors.surfaceVariant, CircleShape).padding(start = 16.dp, end = 2.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Glyph("search", 20, muted)
            BasicTextField(shelf.query, { change(it.take(256), shelf.filter) }, singleLine = true,
                cursorBrush = SolidColor(accent), textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { focus.clearFocus() }),
                modifier = Modifier.weight(1f).semantics { contentDescription = "搜索我的漫画" }.padding(12.dp),
                decorationBox = { field ->
                    Box {
                        if (shelf.query.isEmpty()) Text("搜索漫画名称", maxLines = 1, color = muted)
                        field()
                    }
                })
            if (shelf.query.isNotEmpty()) ParkIcon("x", "清空搜索") { change("", shelf.filter) }
        }
        ParkTabs(listOf("全部", "未汉化", "部分汉化", "已完成"), shelf.filter) {
            focus.clearFocus()
            change(shelf.query, it)
        }
        if (results.isEmpty()) {
            Column(Modifier.weight(1f).fillMaxWidth().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp, Alignment.CenterVertically)) {
                Glyph("book", 34, muted)
                ParkHeading(if (works.isEmpty()) "还没有漫画" else "没有符合条件的漫画")
                if (works.isNotEmpty()) TextButton({ change("", 0); focus.clearFocus() }) { Text("显示全部漫画") }
            }
        } else BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
            val columns = (maxWidth.value / 120f).toInt().coerceIn(2, 7)
            LazyVerticalGrid(GridCells.Fixed(columns), state = shelf.position,
                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
                contentPadding = PaddingValues(16.dp)) {
                items(results, key = { it.getInt("id") }) { ShelfBook(vm, it, Modifier.fillMaxWidth()) }
            }
        }
    }
}
