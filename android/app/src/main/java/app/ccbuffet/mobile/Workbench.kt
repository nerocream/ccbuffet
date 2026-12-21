package app.ccbuffet.mobile

import android.app.Application
import android.net.Uri
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

class Page(val raw: JSONObject) {
    val id = raw.getInt("id")
    val pid = raw.getInt("pid")
    val pdfPages = raw.optInt("pdfPages")
    val name = raw.getString("rel")
    val pack = raw.getString("name")
    val status = raw.getString("status")
    val stage = raw.getString("stage")
    val error = raw.optString("error")
    val mode = raw.getString("mode")
    val role = raw.optString("role")
    val ready = raw.getBoolean("ready")
    val hasPrevious = raw.optBoolean("hasPrevious")
    val flags = raw.array("flags").strings()
    val needsReview = error.isNotEmpty() || stage == "review" || flags.isNotEmpty()
    val exportName = File(name).nameWithoutExtension + " · 汉化" + raw.optString("extension")
}

class Library(val raw: JSONObject) {
    val sid = raw.getInt("sid")
    val spaces = raw.array("spaces").objects()
    // Keep the full grid in import order, even when opening a book changes sid.
    // Only the small home preview puts the current work first.
    internal val comics = spaces.filter { it.optInt("total") > 0 }
    internal val comicPreview = (listOfNotNull(comics.firstOrNull { it.getInt("id") == sid }) +
        comics.take(4)).distinctBy { it.getInt("id") }.take(4)
    internal val covers = LocalCovers()
    val archived = raw.array("archived").objects()
    val space = spaces.find { it.getInt("id") == sid }
    val name = space?.getString("name") ?: "工作台"
    val packs = raw.array("packs").objects()
    val pages = raw.array("pages").objects().map(::Page)
    val lastRange = raw.array("lastRange").let { array -> List(array.length()) { array.getInt(it) }.toSet() }
    val opts = raw.getJSONObject("settings")
    val pref = opts.getJSONArray("profiles").getJSONObject(opts.getInt("active"))
    val engine = when (opts.getString("engine")) {
        "gas" -> "Google Apps Script"
        "hybrid" -> "Google + " + pref.optString("model")
        else -> pref.optString("model").ifEmpty { pref.optString("name") }
    }
    val imageNotice = if (opts.optString("ocr_mode") == "vision") {
        val target = opts.array("profiles").optJSONObject(opts.optInt("visionIndex", -1))
        "已授权向 ${target?.optString("model").orEmpty()} 发送疑难框局部图复核，可能额外计费。"
    } else "识别与排版均在本机完成，不向模型发送图片。"
    val selection = raw.getJSONObject("selection")
    val isLight = opts.optString("theme") == "light"
    val translationProfile = raw.optString("translationProfile", engine)
}

enum class Screen {
    WORK, DISCOVER, INBOX, SPACES, SETTINGS, QUEUE, PROOF, MEMORY, TRANSLATION, LAYOUT, MODELS, USAGE, ABOUT,
    REMOVE, STORAGE, NOTICE, BATCH, COMPARE, LOCAL_READER, MY_COMICS
}
data class Question(val title: String, val text: String, val yes: String, val danger: Boolean, val confirm: () -> Unit)
data class SaveTarget(val ids: List<Int>, val zip: Boolean, val loose: JSONObject? = null,
                      val pdf: Boolean = false, val keepOriginal: Boolean = false)

class Workbench(app: Application) : AndroidViewModel(app) {
    internal val updates = AppUpdater(app, viewModelScope)
    private val queue = Dispatchers.IO.limitedParallelism(1)
    var library by mutableStateOf<Library?>(null)
        private set
    val lib get() = requireNotNull(library)
    var editionRevision by mutableIntStateOf(0)
        private set
    val stack = mutableStateListOf(Screen.WORK)
    val screen get() = stack.last()
    internal var fixPlan by mutableStateOf<JSONObject?>(null)
    var overlay by mutableStateOf("")
    var question by mutableStateOf<Question?>(null)
    var alert by mutableStateOf("")
    var toast by mutableStateOf("")
    var loading by mutableStateOf(false)
    var dirty by mutableStateOf(false)
    var initialError by mutableStateOf("")
    var param by mutableStateOf(JSONObject())
    var envEntries by mutableStateOf(emptyList<JSONObject>())
    var importSid by mutableIntStateOf(0)
    var importRun by mutableStateOf(false)
    var saveTarget: SaveTarget? = null
    var section by mutableStateOf("")
    var pid by mutableIntStateOf(0)
    var pageId by mutableIntStateOf(0)
    var previewMode by mutableIntStateOf(0)
    var search by mutableStateOf("")
    var filter by mutableIntStateOf(0)
    var fullScreen by mutableStateOf(false)
    val selection = mutableStateListOf<Int>()
    private var afterJob = ""
    private var navigation = 0L
    private var jobNavigation = -1L
    private var welcome by mutableStateOf(false)
    internal val comicShelf = ComicShelfState()
    internal var fromComicShelf by mutableStateOf(false)
        private set
    val onShelf get() = welcome || library?.pages.isNullOrEmpty()
    internal var localReading by mutableStateOf<LocalReading?>(null)
        private set
    var running by mutableStateOf(Jobs.progress.value != null)
        private set
    val book: List<Page> by derivedStateOf { library?.pages.orEmpty().filter { pid == 0 || pid == it.pid } }
    val pageNumbers by derivedStateOf { book.mapIndexed { index, page -> page.id to index + 1 }.toMap() }
    val visible: List<Page> by derivedStateOf {
        val pattern = search.trim()
        book.filter {
            when (filter) {
                1 -> !it.ready || it.error.isNotEmpty()
                2 -> it.needsReview
                3 -> it.ready
                else -> true
            } && (pattern.isEmpty() || it.name.contains(pattern, true) || it.pack.contains(pattern, true))
        }
    }
    val page get() = visible.firstOrNull { it.id == pageId } ?: visible.firstOrNull()
    val checked by derivedStateOf { selection.toSet() }
    val range by derivedStateOf { if (checked.isEmpty()) visible else visible.filter { it.id in checked } }
    val busy get() = loading || running

    init {
        initCore()
        viewModelScope.launch { Jobs.progress.collect { running = it != null } }
        viewModelScope.launch {
            Jobs.completion.collect { done ->
                if (done == null || !Jobs.completion.compareAndSet(done, null)) return@collect
                val result = done.result
                val msg = result.optString("message")
                val problems = result.array("warnings").strings()
                if (done.problem) alert = msg
                else if (problems.isNotEmpty()) alert = msg + "\n\n" + problems.take(8).joinToString("\n")
                else toast = msg
                val action = afterJob
                afterJob = ""
                while (loading || running) delay(40)
                val imported = result.has("sid")
                // Never replace a reader, another work or an in-progress settings draft.
                val follow = jobNavigation == navigation
                val enter = follow && imported
                if (imported && !follow && onShelf) welcome = true
                refresh(if (enter) result.getInt("sid") else library?.sid ?: 0, reset = enter) {
                    editionRevision++
                    if (enter && navigation == jobNavigation) {
                        welcome = false
                        home(Screen.WORK)
                    }
                    if (follow && action in listOf("render", "fill", "translate", "auto", "rebuild", "fix") && page?.ready == true)
                        previewMode = 1
                    if (!follow && !onShelf && lib.sid != 0) choose(page?.id ?: 0)
                }
            }
        }
    }

    private fun read(sid: Int) = Library(Core.call("snapshot", json("sid" to sid)))

    fun initCore() {
        if (loading) return
        initialError = ""
        loading = true
        viewModelScope.launch {
            try {
                val data = withContext(queue) {
                    Core.init(getApplication<Application>())
                    read(0)
                }
                adopt(data, true)
            } catch (e: Exception) {
                initialError = "工作库打开失败。请确认设备可用空间充足，再重新加载。"
            } finally { loading = false }
        }
    }

    fun <T> task(block: () -> T, done: (T) -> Unit) = operate(false, { block() }, done)

    private fun <T> operate(duringJob: Boolean, block: suspend () -> T, done: (T) -> Unit) {
        if (loading || (running && !duringJob)) {
            toast = "请等待当前任务结束"
            return
        }
        loading = true
        viewModelScope.launch {
            try {
                val response = withContext(queue) { block() }
                loading = false
                done(response)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                loading = false
                alert = e.userMessage()
            }
        }
    }

    fun call(command: String, data: JSONObject = JSONObject(), done: (JSONObject) -> Unit) =
        operate(command in setOf("settings", "models", "efforts", "env", "metrics", "loose"), {
            if (command == "settings") Jobs.awaitSettingsSnapshot()
            Core.call(command, data)
        }, done)

    private fun adopt(next: Library, reset: Boolean) {
        val changed = library?.sid != next.sid || reset
        library = next
        if (changed) {
            resetFilter()
            pid = next.selection.optInt("pid")
            pageId = next.selection.optInt("page")
            previewMode = 0
        }
        if (next.packs.none { it.getInt("id") == pid }) pid = 0
        if (next.pages.isEmpty()) resetFilter()
        if (next.pages.none { it.id == pageId }) pageId = visible.firstOrNull()?.id ?: 0
        selection.retainAll(visible.mapTo(mutableSetOf()) { it.id })
        if (page?.ready != true) previewMode = 0
    }

    fun refresh(sid: Int = lib.sid, reset: Boolean = false, done: () -> Unit = {}) {
        operate(true, { read(sid) }) {
            adopt(it, reset)
            done()
        }
    }

    fun resetFilter() {
        search = ""
        filter = 0
        selection.clear()
    }

    fun shelf() {
        val backToBooks = screen == Screen.WORK && !onShelf && fromComicShelf
        welcome = true
        home(Screen.WORK)
        if (backToBooks) open(Screen.MY_COMICS)
    }

    fun resumeWork() {
        val fromBooks = screen == Screen.MY_COMICS
        welcome = false
        home(Screen.WORK)
        fromComicShelf = fromBooks
    }

    /** Open a read-only copy of the page list. Leave the workbench and its selection intact. */
    fun readLocal(sid: Int = lib.sid, pack: Int? = null, start: Int? = null) {
        val before = navigation
        fun show(source: Library) {
            if (navigation != before) return
            if (source.sid != sid || source.pages.isEmpty()) {
                toast = "这部作品暂无可读页面"
                return
            }
            localReading = LocalReading(source, pack, start, getApplication<Application>())
            open(Screen.LOCAL_READER)
        }
        if (sid == lib.sid && !running) show(lib)
        else operate(true, { read(sid) }, ::show)
    }

    fun switch(sid: Int, pack: Int? = null) {
        refresh(sid, reset = true) {
            if (pack != null) pid = pack
            resumeWork()
            choose(page?.id ?: 0)
        }
    }

    fun choose(id: Int) {
        pageId = id
        if (page?.ready != true) previewMode = 0
        if (busy || lib.sid == 0) return
        val data = json("sid" to lib.sid, "pid" to pid, "page" to id)
        viewModelScope.launch(queue) { runCatching { Core.call("select", data) } }
    }

    fun home(target: Screen) {
        navigation++
        fromComicShelf = false
        localReading = null
        overlay = ""
        fullScreen = false
        stack.clear()
        stack.add(target)
        dirty = false
        envEntries = emptyList()
        param = JSONObject()
    }
    fun open(target: Screen, data: JSONObject = JSONObject()) {
        navigation++
        overlay = ""
        fullScreen = false
        dirty = false
        param = data
        stack.add(target)
    }
    fun pop() {
        navigation++
        if (screen == Screen.LOCAL_READER) {
            val reading = localReading
            val current = reading?.currentId
            if (reading?.fromWorkPage == true && current != null && visible.any { it.id == current }) choose(current)
            localReading = null
        }
        if (stack.size > 1) stack.removeAt(stack.lastIndex) else home(Screen.WORK)
        overlay = ""
        dirty = false
        envEntries = emptyList()
        param = JSONObject()
    }
    fun back() {
        when {
            overlay.isNotEmpty() -> overlay = ""
            fullScreen -> fullScreen = false
            loading -> Unit
            screen == Screen.WORK && !onShelf -> shelf()
            dirty -> ask("放弃未保存的修改？", "离开后将恢复上次保存的内容。", "放弃", true) { pop() }
            else -> pop()
        }
    }
    fun ask(title: String, text: String, yes: String = "确定", danger: Boolean = false, confirm: () -> Unit) {
        question = Question(title, text, yes, danger, confirm)
    }

    fun start(request: Request, action: String = "") {
        if (busy) return
        overlay = ""
        try {
            Jobs.submit(getApplication<Application>(), request)
            afterJob = action
            jobNavigation = navigation
        } catch (e: Exception) { alert = e.userMessage() }
    }

    fun importFiles(tree: Uri?, images: List<Uri>) {
        if (tree == null && images.isEmpty()) return
        start(Request.Import(tree, images, importSid, lib.opts.getBoolean("recursive"), importRun),
            if (importRun) "auto" else "import")
    }
    fun exportTo(uri: Uri?) {
        val target = saveTarget ?: return
        saveTarget = null
        if (uri != null) start(Request.Export(uri, target.ids, target.zip, target.loose, target.pdf, target.keepOriginal))
    }
    fun importEnv(uri: Uri?) {
        if (uri != null) operate(true, { Documents.importEnv(getApplication<Application>(), uri) }) {
            envEntries = it.array("entries").objects()
            if (envEntries.isEmpty()) alert = "没有找到已知服务商的密钥变量。可直接在配置中填写密钥。"
        }
    }

    fun begin(action: String, ids: List<Int> = emptyList(), scoped: Boolean = false, keepManual: Boolean = false) {
        val label = when (action) {
            "verify" -> "校验本地资源"
            "ocr" -> "本地识别"
            "rescan" -> "重新识别"
            "rebuild" -> "重新识别并汉化"
            "render" -> "重新排版"
            "fill" -> "补译空白"
            "translate" -> "重新翻译"
            else -> "汉化漫画"
        }
        val params = json("action" to action, "ids" to ids, "sid" to lib.sid, "scoped" to scoped,
            "keepManual" to (action == "translate" && keepManual))
        start(Request.Run(params, label), action)
    }

    fun request(action: String, pages: List<Page>, scoped: Boolean = selection.isNotEmpty() || pages.size < book.size,
                keepManual: Boolean = false) {
        val ids = pages.map { it.id }
        if (ids.isEmpty()) { toast = "当前范围没有页面"; return }
        overlay = ""
        val count = ids.size
        val info = if (count == 1) "「${pages[0].name}」" else "所选的 $count 页"
        val bookNote = if (scoped && lib.opts.optBoolean("pdf_auto", true) && pages.any { it.pdfPages > 0 })
            "自动合成整本 PDF 时，未选页保留原文。" else ""
        when (action) {
            "rebuild" -> ask("重新识别并汉化 $count 页？",
                "将替换$info 的识别框、校对和译文。会发送待译文字和已启用的上下文到 ${lib.engine}，可能产生费用。原文件和已有成品保留。${lib.imageNotice}$bookNote",
                "重新识别并汉化", true) { begin(action, ids, scoped = true) }
            "rescan" -> ask("重新识别此页？", "$info 的校对、译文和排版将重置。已导出的文件会保留。", "重新识别", true) {
                begin(action, ids)
            }
            "translate" -> {
                val manual = if (keepManual) "保留手动修改过的译文。" else "手动修改过的译文也会重译。"
                ask("重新翻译 $count 页？",
                    "$info 将沿用文字框，跳过旧译缓存。$manual\n\n本次使用 ${lib.translationProfile}。将发送待译文字和已启用的上下文，可能再次计费。已有成品保留，可在「新旧对比」查看上一版。$bookNote",
                    "重新翻译") { begin(action, ids, scoped = true, keepManual = keepManual) }
            }
            "auto" -> ask("开始汉化 $count 页？",
                "将处理$info，跳过已完成的页面。将待译文字及启用的上下文发送给 ${lib.engine}，可能产生费用。${lib.imageNotice}$bookNote",
                "开始汉化") { begin(action, ids, scoped) }
            else -> begin(action, ids, action == "render" || scoped && action == "ocr")
        }
    }

    fun proof(p: Page) {
        overlay = ""
        call("proof", json("id" to p.id)) { open(Screen.PROOF, it) }
    }
    fun suggest(data: JSONObject, index: Int) {
        ask("重译这一句？", "本次使用 ${lib.translationProfile}。将发送这句原文和启用的上下文，可能产生费用。可先对比，再决定是否采用。", "获取新译") {
            call("suggest", data.copyJson().put("index", index)) { result ->
                if (param === data && screen == Screen.PROOF)
                    param = data.copyJson().put("offer", result)
                else toast = "校对内容有变化，已忽略返回的候选译文"
            }
        }
    }
    fun compare(p: Page) {
        overlay = ""
        call("compare", json("id" to p.id)) { open(Screen.COMPARE, it) }
    }
    fun chooseEdition(data: JSONObject, keys: List<String>?) {
        val id = data.getInt("id")
        val choice = json("id" to id, "revision" to data.getString("revision"))
        val title = if (keys == null) "切换到上一版？" else "采用 ${keys.size} 句旧译？"
        val detail = if (keys == null) "恢复整页文字框与译文。若成品可用，会一并恢复，否则将尽量在本地重排。"
        else "只替换所选译文并在本地重排，其余台词不变。"
        ask(title, detail + "当前版会成为上一版，可再次切回。已导出的文件保留，不调用翻译接口。",
            if (keys == null) "切换版本" else "采用并重排") {
            if (keys != null) choice.put("keys", JSONArray(keys))
            call(if (keys == null) "restore" else "adoptLines", choice) { result ->
                pop()
                if (result.getString("action") == "render") begin("render", listOf(id), scoped = true)
                else refresh {
                    if (page?.id == id && page?.ready == true) previewMode = 1
                    toast = if (result.optBoolean("ready")) "已切换到上一版" else "已恢复上一版台词，请核对后重排"
                }
            }
        }
    }
    fun saveProof(payload: JSONObject, action: String) {
        val save = {
            call("edit", payload.copyJson().put("action", action)) { result ->
                pop()
                val next = result.getString("action")
                if (next.isNotEmpty()) begin(next, listOf(payload.getInt("id")), scoped = true)
                else refresh { toast = "校对已保存，重排后即可导出" }
            }
        }
        if (action == "fill") ask("补译空白？", "先保存校对，再将缺少译文的文字发送给 ${lib.engine}。可能产生费用。", "保存并补译", confirm = save)
        else save()
    }

    fun remove(scope: String, sid: Int = lib.sid, ids: List<Int> = emptyList(), pack: Int? = null) {
        overlay = ""
        val data = json("scope" to scope, "sid" to sid, "ids" to ids, "pid" to pack)
        call("plan", data) { open(Screen.REMOVE, it) }
    }
}
