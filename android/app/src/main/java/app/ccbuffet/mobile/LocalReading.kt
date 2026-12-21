package app.ccbuffet.mobile

import android.content.Context
import androidx.compose.runtime.*
import androidx.core.content.edit

/** Reuse one reader for a source chapter and a translated or original local pack. */
internal class ReadingPart(
    val key: String, val title: String, val subtitle: String, val index: Int, val chapters: Int,
    val initial: Int, val load: suspend () -> ReaderPages, val save: (Int) -> Unit,
    val turn: (Int) -> Unit, val back: () -> Unit, val remote: OnlinePart? = null,
)

internal class OnlinePart(val model: ParkModel, val book: ParkBook, val chapter: ParkChapter)

internal class LocalReading(
    private val source: Library,
    pack: Int?,
    start: Int?,
    context: Context,
) {
    private val prefs = context.getSharedPreferences("local-reader", 0)
    private val parts = source.packs
    private val lastKey = "last-${source.sid}"
    private val chapters = source.pages.groupBy { it.pid }
    val fromWorkPage = start != null
    private val selected = parts.indexOfFirst { it.getInt("id") == pack }
    private val last = prefs.getString(lastKey, null)
    private var index by mutableIntStateOf(when {
        selected >= 0 -> selected
        parts.any { it.getString("uid") == last } -> parts.indexOfFirst { it.getString("uid") == last }
        else -> parts.indexOfFirst { part -> chapters[part.getInt("id")].orEmpty().any { it.ready } }.coerceAtLeast(0)
    })
    private var firstPage = start
    var currentId: Int? = null
        private set
    val currentPack get() = parts[index].getInt("id")

    @Composable fun part(back: () -> Unit): ReadingPart = remember(this, index) {
        val pack = parts[index]
        val uid = pack.getString("uid")
        val pid = pack.getInt("id")
        val pages = chapters[pid].orEmpty()
        val id = firstPage ?: prefs.getInt("page-$uid", -1)
        val page = pages.indexOfFirst { it.id == id }.coerceAtLeast(0)
        ReadingPart("local-$uid", source.name, pack.getString("name"), index, parts.size, page,
            load = { ReaderPages.local(source.sid, pid, uid) },
            save = { at ->
                pages.getOrNull(at)?.let { item ->
                    firstPage = null
                    currentId = item.id
                    prefs.edit { putString(lastKey, uid); putInt("page-$uid", item.id) }
                }
            }, turn = { firstPage = null; currentId = null; index = it }, back = back)
    }
}

@Composable internal fun LocalChapterReader(vm: Workbench, reading: LocalReading) {
    val part = reading.part(vm::back)
    ComicReader(vm, part)
}
