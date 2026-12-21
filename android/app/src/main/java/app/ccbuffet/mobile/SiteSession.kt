package app.ccbuffet.mobile

import android.content.Context
import androidx.compose.runtime.*
import kotlinx.coroutines.*

/** A page number can advance even when a plug-in's filters remove an entire page. */
internal class PageTrail {
    private val cursors = mutableSetOf<String>()
    private var gaps = 0

    fun append(previous: ParkResults?, next: ParkResults): ParkSection {
        if (previous == null) {
            cursors.clear()
            gaps = 0
        }
        val merged = if (previous == null) next.books
            else (previous.books + next.books).distinctBy { it.ref.key }
        val more = next.more && (next.cursor == null || cursors.add(next.cursor))
        if (merged.size > (previous?.books?.size ?: 0)) gaps = 0 else gaps++
        // Stop automatic chaining. The next manual page may resume the stream.
        val paused = more && gaps >= 4
        if (paused) gaps = 0
        return ParkSection(next.copy(books = merged, more = more), autoPaused = paused)
    }
}

/** One scroll position, filter draft result, cursor chain and request per channel. */
internal class SitePage(val key: String = "", val word: String = "") {
    var section by mutableStateOf(ParkSection())
    var filters by mutableStateOf(SiteFilters())
    var position by mutableStateOf(ResultPosition())
    val scroll get() = position.scroll
    val trail = PageTrail()
    var job: Job? = null
}

// Adapts Hentai-Park Android Discovery.kt. The source plug-in owns the manifest.
internal class SiteBrowser(private val app: Context, val site: Site, private val scope: CoroutineScope) {
    var catalog by mutableStateOf<SiteCatalog?>(null)
        private set
    var landing by mutableStateOf(SitePage())
        private set
    private val other = linkedMapOf<String,SitePage>()
    private var behind = landing
    var searchPage by mutableStateOf<SitePage?>(null)
        private set
    var active by mutableStateOf(landing)
        private set
    var expanded by mutableStateOf(false)
    var input by mutableStateOf("")
    val query get() = active.word
    val channel get() = if (active === landing) catalog?.initial.orEmpty() else active.key
    val feed get() = catalog?.feeds?.find { it.key == channel }
    val spec get() = if (query.isEmpty()) feed?.spec else catalog?.search
    val section get() = active.section
    val scroll get() = active.scroll

    fun stop() {
        landing.job?.cancel()
        other.values.forEach { it.job?.cancel() }
        searchPage?.job?.cancel()
    }

    fun reload() {
        stop()
        catalog = null
        other.clear()
        searchPage = null
        input = ""
        landing = SitePage()
        behind = landing
        active = landing
        request()
    }

    fun choose(key: String) {
        val data = catalog ?: return
        if (data.feeds.none { it.key == key }) return
        input = ""
        active = if (key == data.initial) landing else {
            val page = other.remove(key) ?: SitePage(key)
            other[key] = page
            if (other.size > 8) other.remove(other.keys.first())?.job?.cancel()
            page
        }
        behind = active
        if (section.page == null && section.error.isEmpty()) request()
    }

    fun search(word: String) {
        if (word.isBlank()) return
        if (active.word.isEmpty()) behind = active
        input = word
        val prior = searchPage
        if (prior?.word == word) {
            if (active === prior) request(refresh = true)
            else active = prior
            return
        }
        prior?.job?.cancel()
        active = SitePage(word = word)
        searchPage = active
        request()
    }

    fun back(): Boolean {
        if (input.isEmpty() && query.isEmpty()) return false
        input = ""
        if (query.isNotEmpty()) {
            searchPage?.job?.cancel()
            searchPage = null
            active = behind
        }
        return true
    }

    fun applyFilters(filters: SiteFilters) {
        val tab = active
        if (filters == tab.filters) return
        tab.job?.cancel()
        tab.filters = filters
        tab.section = ParkSection()
        tab.position = ResultPosition()
        request()
    }

    fun refreshPreview() = request(refresh = true, tab = landing)

    fun request(more: Boolean = false, refresh: Boolean = false, tab: SitePage = active) {
        if (tab.section.busy || more && tab.section.page?.more != true) return
        val old = tab.section.page.takeIf { more || refresh }
        val previous = old.takeIf { more }
        val number = (previous?.page ?: 0) + 1
        val filters = tab.filters
        tab.section = ParkSection(old, busy = true, refreshing = refresh)
        tab.job = scope.launch {
            try {
                if (tab === landing && catalog == null) {
                    val data = parkCall(app) { service, r -> service.catalog(site, r) }
                    ensureActive()
                    catalog = data
                }
                val id = if (tab === landing) checkNotNull(catalog).initial else tab.key
                val fresh = parkCall(app) { service, r ->
                    if (tab.word.isNotEmpty()) service.search(site, tab.word, number, previous?.cursor, r, filters)
                    else service.feed(site, id, filters.options, number, previous?.cursor, r, filters.common)
                }
                ensureActive()
                tab.section = tab.trail.append(previous, fresh)
                if (refresh) {
                    tab.position = ResultPosition()
                }
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                if (isActive) tab.section = ParkSection(old, error = e.parkMessage(), retryMore = more)
            }
        }
    }
}
