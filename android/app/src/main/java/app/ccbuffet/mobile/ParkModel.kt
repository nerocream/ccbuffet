package app.ccbuffet.mobile

import android.app.Application
import androidx.compose.foundation.lazy.LazyListState
import androidx.core.content.edit
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit

internal data class ParkSection(
    val page: ParkResults? = null, val busy: Boolean = false, val error: String = "",
    val refreshing: Boolean = false, val retryMore: Boolean = false, val autoPaused: Boolean = false,
)
internal class ParkModel(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("park-ui", 0)
    private val slots = Semaphore(3)
    private val searches = mutableMapOf<Site, Job>()
    private val trails = mutableMapOf<Site, PageTrail>()
    val previews = mutableStateMapOf<Site, SiteBrowser>()
    var siteRevision by mutableIntStateOf(0)
        private set
    var homeScroll by mutableStateOf(LazyListState())
        private set
    private val positions = mutableStateMapOf<Site?, ResultPosition>()
    var searchRevision by mutableIntStateOf(0)
        private set
    fun position(site: Site?) = positions.getOrPut(site) { ResultPosition() }
    private var detailJob: Job? = null
    private var accountJob: Job? = null
    private val context get() = getApplication<Application>()
    var browser by mutableStateOf<SiteBrowser?>(null)
        private set
    var chapter by mutableStateOf<ParkChapter?>(null)
    var chapterList = LazyListState()

    private fun portal(site: Site) = previews.getOrPut(site) {
        SiteBrowser(context, site, viewModelScope).also { it.reload() }
    }

    fun discover() {
        // Start every enabled source here, independently of which cards LazyColumn composes.
        if (query.isEmpty()) enabled.forEach { portal(it) }
        else for (site in visible) if (site !in sections) load(site)
    }

    fun invalidateSites() {
        reset()
        previews.values.forEach { it.stop() }
        previews.clear()
        homeScroll = LazyListState()
        siteRevision++
    }

    fun enter(site: Site) {
        if (site in enabled) browser = portal(site)
    }

    fun leaveSite() {
        browser = null
    }

    fun resumeChapter(work: ParkBook): ParkChapter? {
        val last = prefs.getString("last-" + work.ref.key, null) ?: return null
        return work.chapters.firstOrNull { work.ref.chapterKey(it.id) == last }
    }

    fun readPage(work: ParkBook, part: ParkChapter): Int =
        prefs.getInt("page-" + work.ref.chapterKey(part.id), 0).coerceAtLeast(0)

    fun rememberPage(work: ParkBook, part: ParkChapter, page: Int) {
        val key = work.ref.chapterKey(part.id)
        prefs.edit {
            putString("last-" + work.ref.key, key)
            putInt("page-" + key, page)
        }
    }

    var input by mutableStateOf("")
    var query by mutableStateOf("")
        private set
    var scope by mutableStateOf<Site?>(null)
    var list by mutableStateOf(prefs.getBoolean("list", false))
        private set
    var enabled by mutableStateOf(Site.entries.filter { prefs.getBoolean(it.key, true) })
        private set
    val visible get() = if (query.isEmpty()) enabled else scope?.let { listOf(it) } ?: enabled
    val sections = mutableStateMapOf<Site, ParkSection>()
    var target by mutableStateOf<ParkRef?>(null)
        private set
    var book by mutableStateOf<ParkBook?>(null)
        private set
    var detailRefreshing by mutableStateOf(false)
        private set
    var detailError by mutableStateOf("")
        private set
    var selected by mutableStateOf(setOf<String>())
    var accountSite by mutableStateOf<Site?>(null)
        private set
    var login by mutableStateOf<ParkLogin?>(null)
        private set
    var loginBusy by mutableStateOf(false)
        private set
    var loginError by mutableStateOf("")
        private set
    var fromInbox = false
        private set

    fun toggleList() {
        list = !list
        prefs.edit { putBoolean("list", list) }
    }

    fun include(site: Site, checked: Boolean) {
        prefs.edit { putBoolean(site.key, checked) }
        enabled = Site.entries.filter { prefs.getBoolean(it.key, true) }
        // A rapid off/on pair may be coalesced into one Compose frame. Rebuild
        // the cancelled preview even when LaunchedEffect sees the original keys.
        if (checked) {
            if (query.isEmpty()) portal(site)
            else if (site in visible && site !in sections) load(site)
        } else {
            if (browser?.site == site) leaveSite()
            previews.remove(site)?.stop()
            searches.remove(site)?.cancel()
            trails.remove(site)
            positions.remove(site)
            sections.remove(site)
            if (scope == site) {
                // Disabling the only selected source must not broadcast a private query.
                val draft = input
                reset()
                input = draft
            }
        }
    }

    fun reset() {
        leaveSite()
        searches.values.forEach { it.cancel() }
        searches.clear()
        trails.clear()
        sections.clear()
        positions.clear()
        searchRevision++
        input = ""
        query = ""
        scope = null
    }

    fun submit(vm: Workbench, text: String = input) {
        val word = text.trim()
        if (word.isBlank()) { vm.toast = "请输入关键词、编号或作品链接"; return }
        val direct = ParkLinks.parse(word, scope)
        if (direct != null) { open(vm, direct); return }
        if (word.contains("://") || word.length > 200) {
            vm.alert = "无法识别这条链接。请粘贴单条作品链接，或输入 200 字以内的搜索词。"
            return
        }
        val sites = scope?.let { listOf(it) } ?: enabled
        if (sites.isEmpty()) { vm.alert = "请先在站点管理中选择搜索站点"; return }
        vm.home(Screen.DISCOVER)
        closeDetail()
        val selectedScope = scope
        reset()
        scope = selectedScope
        input = word
        query = word
        for (site in sites) load(site)
    }

    fun load(site: Site, more: Boolean = false, refresh: Boolean = false) {
        if (query.isBlank() || site !in enabled || sections[site]?.busy == true) return
        if (more && sections[site]?.page?.more != true) return
        val old = sections[site]?.page.takeIf { more || refresh }
        val previous = old.takeIf { more }
        val word = query
        val page = (previous?.page ?: 0) + 1
        sections[site] = ParkSection(old, busy = true, refreshing = refresh)
        searches[site]?.cancel()
        searches[site] = viewModelScope.launch {
            try {
                val result = slots.withPermit {
                    parkCall(context) { service, r -> service.search(site, word, page, previous?.cursor, r) }
                }
                ensureActive()
                sections[site] = trails.getOrPut(site) { PageTrail() }.append(previous, result)
                if (refresh) positions.remove(site)
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                if (isActive) sections[site] = ParkSection(old, error = e.parkMessage(), retryMore = more)
            }
        }
    }

    fun open(vm: Workbench, ref: ParkRef) {
        val incoming = vm.screen == Screen.INBOX
        if (incoming) vm.home(Screen.DISCOVER)
        fromInbox = incoming
        read(ref)
    }

    fun read(ref: ParkRef, refresh: Boolean = false) {
        if (refresh) {
            if (target != ref || chapter != null || detailJob?.isActive == true) return
            detailRefreshing = true
            detailError = ""
        } else {
            closeDetail()
            chapterList = LazyListState()
            target = ref
        }
        val previous = book
        detailJob = viewModelScope.launch {
            try {
                val data = parkCall(context) { service, r -> service.detail(ref, r) }
                val saved = if (previous == null) withContext(Dispatchers.IO) {
                    ParkInbox.of(context).get(ref.key)
                } else null
                ensureActive()
                // The user can start reading or edit the selection while the old page is visible.
                if (chapter != null || target != ref) return@launch
                val ids = data.chapters.map { it.id }.toSet()
                selected = when {
                    previous != null -> selected.intersect(ids)
                    ids.size == 1 -> ids
                    else -> saved?.selected.orEmpty().intersect(ids)
                }
                if (previous != null && previous.chapters != data.chapters) releasePages()
                if (refresh) chapterList = LazyListState()
                book = data
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                if (isActive && target == ref && chapter == null) detailError = e.parkMessage()
            } finally {
                if (isActive) detailRefreshing = false
            }
        }
    }

    // Keep a single upstream generation for the current detail. The reader can join
    // an in-flight manifest request without restarting the native parser or image.
    private class Session(val key: String) : AutoCloseable {
        lateinit var loading: Deferred<ReaderPages>
        var opened: ReaderPages? = null
        var preview: Job? = null
        var viewed = false

        override fun close() {
            preview?.cancel()
            loading.cancel()
            opened?.close()
        }
    }
    private var retained: Session? = null

    private fun remoteSession(work: ParkBook, part: ParkChapter): Session {
        val key = work.ref.chapterKey(part.id)
        retained?.takeIf { it.key == key && !it.loading.isCancelled }?.let { return it }
        releasePages()
        val session = Session(key)
        session.loading = viewModelScope.async {
            var acquired: uniffi.park_ffi.ChapterImages? = null
            try {
                val pages = parkCall(context) { service, request ->
                    val images = service.reader(work.ref, part.id, request)
                    acquired = images
                    ReaderPages.remote(images)
                }
                ensureActive()
                session.opened = pages
                acquired = null
                pages
            } finally { acquired?.close() }
        }
        retained = session
        return session
    }

    fun previewPage(work: ParkBook, part: ParkChapter, options: ReaderOptions) {
        if (!options.prime || options.preload == 0 || retained != null || chapter != null) return
        val session = remoteSession(work, part)
        session.preview = viewModelScope.launch {
            try {
                val pages = session.loading.await()
                val first = readPage(work, part).coerceIn(0, pages.count - 1)
                if (!session.viewed) pages.warm(first, options.crop)
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { /* Normal visible loading handles errors and retry. */ }
        }
    }

    fun stopPreview() {
        if (chapter == null && retained?.viewed == false) releasePages()
    }

    suspend fun chapterPages(work: ParkBook, part: ParkChapter, local: org.json.JSONObject? = null): ReaderPages {
        val key = work.ref.chapterKey(part.id)
        if (local != null) {
            try {
                val saved = ReaderPages.local(local.getInt("sid"), local.getInt("pid"), local.getString("uid"),
                    key, work.ref.key, if (work.chapters.size == 1) work.pages else 0)
                releasePages()
                return saved
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { /* Missing, partial or moved pack. Resolve the original online. */ }
        }
        val session = remoteSession(work, part)
        session.viewed = true
        try {
            return session.loading.await()
        } finally {
            if (chapter == null && !session.loading.isCompleted && retained === session) releasePages()
        }
    }

    fun releasePages() {
        retained?.close()
        retained = null
    }

    override fun onCleared() { releasePages() }

    fun closeDetail() {
        releasePages()
        detailJob?.cancel()
        detailRefreshing = false
        chapter = null
        target = null
        book = null
        selected = emptySet()
        detailError = ""
    }

    fun returnFromDetail(vm: Workbench) {
        closeDetail()
        if (fromInbox) vm.home(Screen.INBOX)
        fromInbox = false
    }

    fun account(site: Site) {
        accountSite = site
        login = null
        updateLogin()
    }

    fun updateLogin(values: Map<String, String>? = null) {
        val site = accountSite ?: return
        loginBusy = true
        loginError = ""
        accountJob?.cancel()
        accountJob = viewModelScope.launch {
            try {
                val status = parkCall(context) { service, r -> service.account(site, r, values) }
                ensureActive()
                login = status
                if (values != null) {
                    previews[site]?.reload()
                    target?.takeIf { it.site == site }?.let { read(it) }
                    if (site in sections) {
                        searches.remove(site)?.cancel()
                        sections.remove(site)
                        load(site)
                    }
                }
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) { loginError = e.parkMessage() }
            finally { if (isActive) loginBusy = false }
        }
    }

    fun closeLogin() {
        accountJob?.cancel()
        accountSite = null
        loginBusy = false
        login = null
    }

    fun save(vm: Workbench, item: ParkEntry, after: (() -> Unit)? = null) {
        val editing = book != null && book?.ref == item.ref
        vm.task({ ParkInbox.of(context).add(item, replaceSelection = editing) }) { added ->
            if (after != null) after()
            else {
                vm.toast = if (added) "已存入待汉化" else if (editing) "已更新待汉化章节" else "待汉化中已有这项内容"
                if (editing) { closeDetail(); vm.home(Screen.INBOX) }
            }
        }
    }

    fun start(vm: Workbench, item: ParkEntry, translate: Boolean, saveFirst: Boolean = false) {
        val chapters = item.selected.size
        val scope = if (item.isFile) item.summary else "已选 $chapters 章"
        val run = {
            val submit = {
                closeDetail()
                vm.home(Screen.INBOX)
                vm.start(Request.Park(item.key, translate), if (translate) "auto" else "import")
            }
            if (saveFirst) save(vm, item, submit) else submit()
        }
        if (translate) vm.ask("导入并开始汉化？",
            "${item.title}\n$scope\n\n仅处理选中的内容，已导入的页面会直接复用。" +
                (if (item.isFile) "" else "下载期间即开始汉化，整章收齐后进入工作台。即使下载中断，已发出的请求也可能计费。") +
                "\n\n翻译配置为 ${vm.lib.translationProfile}。会发送待译文字和启用的上下文，可能产生费用。${vm.lib.imageNotice}",
            "确认汉化") { run() }
        else run()
    }

    fun reopen(vm: Workbench, item: ParkEntry) {
        vm.call("parkLookup", json("work" to item.key, "select" to emptyList<String>())) { result ->
            vm.switch(result.getInt("sid"), result.getInt("pid"))
        }
    }
}
