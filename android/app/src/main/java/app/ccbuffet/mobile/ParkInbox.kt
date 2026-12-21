package app.ccbuffet.mobile

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.net.Uri
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.URI
import java.security.DigestOutputStream
import java.security.MessageDigest
import java.util.UUID

internal fun String.parkDigest() = MessageDigest.getInstance("SHA-256").digest(toByteArray()).hex()
private fun ByteArray.hex(): String = joinToString("") { "%02x".format(it) }
internal fun String.parkTitle(): String = replace(Regex("""[\p{Cntrl}\u202a-\u202e\u2066-\u2069]+"""), " ")
    .replace(Regex("""\s+"""), " ").trim().take(240)

internal enum class Site(val key: String, val title: String, val monogram: String, val hue: Long) {
    EH("ehentai","E-Hentai","E",0xFFA64D49),
    JM("jm","禁漫天堂","JM",0xFFE6922B),
    NH("nhentai","nhentai","n",0xFFBD3155),
    WN("wnacg","绅士漫画","绅",0xFF507AA7),
    PI("pica","哔咔漫画","哔",0xFFCD5375);

    companion object {
        fun named(key: String?) = entries.find { it.key == key }
    }
}

internal data class ParkRef(val site: Site, val id: String) {
    init { require(id.isNotBlank() && id.length <= 512 && !id.any { it.isISOControl() }) }
    // Immutable identity, used repeatedly for scrolling, pagination and saved marks.
    val key = (site.key + "\u0000" + id).parkDigest()
    fun chapterKey(chapter: String) = (key + "\u0000" + chapter).parkDigest()
    val label get() = site.title + " · " + id.substringBefore("/").take(30)
}

/** Parse locally, retaining only the work identity. A shared URL is never fetched as-is. */
internal object ParkLinks {
    private val url = Regex("""(?i)https?://[^\s<>"，。】）]+""")
    private val bareJm = Regex("""(?i)JM\s*[-_:：#]?\s*(\d{3,9})""")
    private val bareNh = Regex("""(?i)NH\s*[-_:：#]?\s*(\d{1,7})""")
    private val bareWn = Regex("""(?i)WN(?:ACG)?\s*[-_:：#]?\s*(\d{1,9})""")
    fun parse(raw: String, scope: Site? = null): ParkRef? {
        val text = raw.take(8192).trim()
        if (!text.contains("://")) {
            for ((pattern, site) in listOf(bareJm to Site.JM, bareNh to Site.NH, bareWn to Site.WN)) {
                pattern.matchEntire(text)?.let { return ParkRef(site, it.groupValues[1]) }
            }
            Regex("""(\d{1,12})[/_ ]([a-fA-F0-9]{10})/?""").matchEntire(text)?.let {
                return ParkRef(Site.EH, it.groupValues[1] + "/" + it.groupValues[2].lowercase())
            }
            if (text.matches(Regex("[A-Fa-f0-9]{24}"))) return ParkRef(Site.PI, text.lowercase())
            if (scope != null && text.all(Char::isDigit) && text.isNotEmpty() &&
                (scope == Site.NH && text.length <= 7 || scope == Site.WN && text.length <= 9 ||
                    scope == Site.JM && text.length in 3..9)) return ParkRef(scope, text)
            return null
        }
        val urls = url.findAll(text).take(2).toList()
        if (urls.size != 1) return null
        val u = runCatching { URI(urls.single().value.trimEnd(')', ']', '.', ',', ';')) }.getOrNull() ?: return null
        if (u.userInfo != null || u.port !in listOf(-1, 80, 443)) return null
        val host = u.host?.lowercase()?.removePrefix("www.") ?: return null
        val path = u.rawPath.orEmpty().trimEnd('/')
        val (site, match) = when {
            host == "e-hentai.org" || host == "exhentai.org" ->
                Site.EH to Regex("""/g/(\d{1,12}/[0-9a-fA-F]{10})""").matchEntire(path)
            host in setOf("nhentai.net","nhentai.to","nhentai.xxx","nhentai.website") ->
                Site.NH to Regex("""/g/(\d{1,7})(?:/\d+)?""").matchEntire(path)
            host.matches(Regex("""(?:18-?comic|jm-?comic)[a-z0-9.-]*\.[a-z]+""")) ->
                Site.JM to Regex("""/(?:album|photo)s?/(\d{3,9})(?:/[^/]*)?""").matchEntire(path)
            host.matches(Regex("""wn\d+\.cfd|wnacg\.(?:com|ru)""")) ->
                Site.WN to Regex("""/photos-(?:index|slide|list)-(?:page-\d+-)?aid-(\d{1,9})(?:-sid-\d+)?(?:-page-\d+)?\.html""").matchEntire(path)
            host.matches(Regex("""(?:picacomic|manhuabika|bika)[a-z0-9.-]*\.[a-z]+""")) ->
                Site.PI to Regex("""(?i)(?:^|[/=])([a-f0-9]{24})(?:$|[/?&])""")
                    .find(path + "/" + u.rawQuery.orEmpty() + "/" + u.rawFragment.orEmpty())
            else -> return null
        }
        return match?.let { ParkRef(site, it.groupValues[1].lowercase()) }
    }

    fun sharedText(raw: String): ParkEntry {
        if (raw.length > 8192 || raw.isBlank()) throw UserProblem("请分享一条作品链接或简短的搜索词")
        val ref = parse(raw)
        val title = url.replace(raw, " ").parkTitle()
        if (ref != null) return ParkEntry(ref.key, title.ifBlank { ref.label }, "work", ref = ref)
        if (title.isBlank() || raw.contains("://")) throw UserProblem("暂不支持这条链接，可在发现页用作品名搜索")
        return ParkEntry(("text:" + title).parkDigest(), title, "text")
    }
}

internal data class ParkEntry(
    val key: String, val title: String, val kind: String, val ref: ParkRef? = null,
    val token: String = "", val count: Int = 0, val size: Long = 0,
    val added: Long = System.currentTimeMillis(), val selected: List<String> = emptyList(),
    val sid: Int = 0, val pid: Int = 0, val uid: String = "", val state: String = "",
) {
    val isFile get() = token.isNotEmpty()
    val summary get() = when (kind) {
        "images" -> "图片 · $count 张"
        "pdf" -> "PDF 文档"
        "cbz" -> "漫画压缩包"
        "text" -> "搜索词"
        else -> ref?.site?.title.orEmpty() + when {
            selected.isNotEmpty() -> " · 已选 ${selected.size} 章"
            count > 0 -> " · $count 页"
            else -> " · 作品链接"
        }
    }
    fun jsonString() = json("k" to key, "title" to title, "kind" to kind, "source" to ref?.site?.key,
        "id" to ref?.id, "token" to token, "count" to count, "size" to size, "added" to added,
        "selected" to selected, "sid" to sid, "pid" to pid, "uid" to uid, "state" to state).toString()
    companion object {
        fun read(raw: String): ParkEntry {
            val o = JSONObject(raw)
            return ParkEntry(o.getString("k"), o.getString("title"), o.getString("kind"),
                Site.named(o.optString("source"))?.let { ParkRef(it, o.getString("id")) },
                o.optString("token"), o.optInt("count"), o.optLong("size"), o.getLong("added"),
                o.array("selected").strings(), o.optInt("sid"), o.optInt("pid"), o.optString("uid"), o.optString("state"))
        }
    }
}

/** Separate, local-only queue. No API key, source session, signed URL or media token is ever stored here. */
internal class ParkInbox private constructor(context: Context) :
    SQLiteOpenHelper(context, "park-inbox.sqlite", null, 1) {
    private val root = File(context.filesDir, "park-inbox").apply { mkdirs() }
    private val pending = File(context.filesDir, "park-pending")
    val revision = MutableStateFlow(0L)
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE inbox (identity TEXT PRIMARY KEY, saved INTEGER NOT NULL, item TEXT NOT NULL)")
    }
    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit
    fun entries(): List<ParkEntry> = readableDatabase.rawQuery(
        "SELECT item FROM inbox ORDER BY saved DESC, rowid DESC", null
    ).use { cursor -> buildList { while (cursor.moveToNext()) add(ParkEntry.read(cursor.getString(0))) } }
    fun get(key: String): ParkEntry? = readableDatabase.rawQuery(
        "SELECT item FROM inbox WHERE identity=?", arrayOf(key)
    ).use { if (it.moveToFirst()) ParkEntry.read(it.getString(0)) else null }

    @Synchronized private fun write(entry: ParkEntry) {
        val values = ContentValues().apply {
            put("identity", entry.key); put("saved", entry.added); put("item", entry.jsonString())
        }
        check(writableDatabase.insertWithOnConflict("inbox", null, values, SQLiteDatabase.CONFLICT_REPLACE) != -1L)
        revision.value++
    }
    @Synchronized fun add(entry: ParkEntry, replaceSelection: Boolean = false): Boolean {
        val existing = get(entry.key)
        if (existing != null) {
            if (replaceSelection || entry.selected.isNotEmpty() || entry.ref != null && entry.title != entry.ref.label &&
                existing.title == entry.ref.label) {
                write(existing.copy(selected = if (replaceSelection) entry.selected else entry.selected.ifEmpty { existing.selected },
                    title = entry.title, count = entry.count.takeIf { it > 0 } ?: existing.count,
                    added = System.currentTimeMillis(), state = ""))
            }
            return false
        }
        write(entry)
        return true
    }
    @Synchronized fun update(key: String, block: (ParkEntry) -> ParkEntry) {
        get(key)?.let { write(block(it)) }
    }
    fun files(entry: ParkEntry): File {
        require(entry.token.matches(Regex("[a-f0-9-]{36}")))
        return File(root, entry.token).also { check(it.canonicalFile.parentFile == root.canonicalFile) }
    }
    fun remove(entry: ParkEntry) {
        if (entry.ref != null && entry.key == entry.ref.key && get(entry.key)?.token == entry.token)
            Core.call("parkDiscard", json("work" to entry.key))
        forget(entry)
    }

    @Synchronized private fun forget(entry: ParkEntry) {
        val current = get(entry.key) ?: return
        if (current.token != entry.token) return
        writableDatabase.delete("inbox", "identity=?", arrayOf(entry.key))
        if (current.isFile) files(current).deleteRecursively()
        if (current.ref != null && current.key == current.ref.key) {
            val cached = File(pending, current.ref.key)
            if (cached.canonicalFile.parentFile == pending.canonicalFile) cached.deleteRecursively()
        }
        revision.value++
    }

    /** Copy while the sender's read grant is valid. Ignore file names for paths and page ordering. */
    fun receive(context: Context, uris: List<Uri>, mime: String, control: JobControl): Boolean {
        if (uris.isEmpty() || uris.size > 2000) throw UserProblem("请一次分享 1 至 2000 张图片，或一份 PDF、CBZ 文件")
        val token = UUID.randomUUID().toString()
        val dir = File(root, token)
        check(dir.mkdir())
        var keep = false
        try {
            val resolver = context.contentResolver
            var bytes = 0L
            val capacity = minOf(Documents.importCapacity(context, dir), 4L * 1024 * 1024 * 1024)
            val buffer = ByteArray(128 * 1024)
            val parts = mutableListOf<String>()
            var title = ""
            var kind = "images"
            for ((i, uri) in uris.withIndex()) {
                // Unrelated apps may share a package prefix. Reject only our own
                // providers, then let ContentResolver enforce the sender's grant.
                val authority = uri.authority?.substringAfterLast('@')
                if (uri.scheme != "content" || authority.isNullOrBlank() ||
                    context.packageManager.resolveContentProvider(authority, 0)
                        ?.applicationInfo?.uid == context.applicationInfo.uid)
                    throw UserProblem("仅接受系统授权的文件")
                val name = runCatching { Documents.displayName(resolver, uri) }.getOrDefault("分享文件")
                if (i == 0) title = name.substringBeforeLast('.').parkTitle().ifBlank { "分享文件" }
                control.progress(i, uris.size, 0, "正在保存到待汉化")
                val digest = MessageDigest.getInstance("SHA-256")
                val input = resolver.openInputStream(uri)?.buffered() ?: throw UserProblem("分享文件读取失败，请重新分享")
                input.use {
                    it.mark(128)
                    val header = ByteArray(64)
                    var n = 0
                    while (n < header.size) { val got = it.read(header, n, header.size - n); if (got <= 0) break; n += got }
                    it.reset()
                    val type = ParkFiles.type(header.copyOf(n)) ?: throw UserProblem("不支持的文件内容，请分享图片、PDF 或 CBZ")
                    if (type == "cbz" || type == "pdf") {
                        if (uris.size != 1 || mime.startsWith("image/")) throw UserProblem("文档需要单独分享")
                        kind = type
                    }
                    val dest = File(dir, (i + 1).toString().padStart(6, '0') + "." + type)
                    FileOutputStream(dest).use { file ->
                        val added = Documents.transfer(it, DigestOutputStream(file, digest), control, buffer, capacity - bytes)
                        if (added == 0L) throw UserProblem("分享文件为空")
                        bytes += added
                        file.fd.sync()
                    }
                }
                parts.add(digest.digest().hex())
            }
            val key = (kind + ":" + parts.joinToString(",")).parkDigest()
            control.check()
            val entry = ParkEntry(key, title, kind, token = token, count = uris.size, size = bytes)
            keep = add(entry)
            return keep
        } finally {
            if (!keep && dir.canonicalFile.parentFile == root.canonicalFile) dir.deleteRecursively()
        }
    }

    companion object {
        @Volatile private var singleton: ParkInbox? = null
        fun of(context: Context) = singleton ?: synchronized(this) {
            singleton ?: ParkInbox(context.applicationContext).also { singleton = it }
        }
    }
}
