package app.ccbuffet.mobile

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.Base64
import android.util.LruCache
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import uniffi.park_ffi.BrowseMethod
import uniffi.park_ffi.BundledScripts
import uniffi.park_ffi.ChapterKey
import uniffi.park_ffi.ProgressStore
import uniffi.park_ffi.Request as SourceRequest
import uniffi.park_ffi.SourceFailure
import uniffi.park_ffi.SourceService
import uniffi.park_ffi.setPrivateStorageKey
import java.io.File
import java.security.KeyStore
import java.security.SecureRandom
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

internal fun JSONObject.clean(key: String) = if (isNull(key)) "" else optString(key).trim()
internal data class ParkChapter(val id: String, val title: String)
internal data class ParkBook(
    val ref: ParkRef, val title: String, val cover: String = "", val subtitle: String = "",
    val pages: Int = 0, val chapters: List<ParkChapter> = emptyList(), val description: String = "",
) {
    fun entry(selected: List<String>) = ParkEntry(ref.key, title, "work", ref, count = pages, selected = selected)
}
internal data class ParkResults(
    val books: List<ParkBook>, val page: Int, val more: Boolean, val cursor: String?, val total: Int,
)
internal data class ParkField(val key: String, val label: String, val secret: Boolean, val optional: Boolean)
internal data class ParkLogin(val fields: List<ParkField>, val configured: Boolean, val name: String)
internal data class ParkPageSet(val size: Int, val read: (Int, (File) -> Unit) -> Unit)

internal fun Exception.parkMessage() = when (this) {
    is SourceFailure.ConfirmationRequired -> "原站要求浏览器验证。可在原站完成操作后分享本地文件。"
    is SourceFailure.FirewallBlocked, is SourceFailure.AccessDenied -> "当前访问被原站拒绝，请核对站点权限"
    is SourceFailure.NotFound -> "作品不存在或已被移除"
    is SourceFailure.Unsupported -> "站点暂不支持此操作"
    is SourceFailure.Timeout, is SourceFailure.ReceiveTimeout -> "站点响应超时，请稍后重试"
    is SourceFailure.Network, is SourceFailure.Connection, is SourceFailure.Dns -> "无法连接站点，请检查网络"
    is SourceFailure.LoginRequired -> "请先登录该站点"
    is SourceFailure.Limit -> "站点返回的数据过大"
    is SourceFailure.Parse -> "未能解析站点内容，可能需要更新站点插件"
    is SourceFailure.Cancelled -> "已停止，下载进度已保留"
    is SourceFailure.Configuration -> "请检查站点配置和查询内容"
    is SourceFailure.Storage -> "站点数据无法打开，请检查可用空间后重试"
    is UserProblem -> reason
    else -> "站点暂时不可用，请稍后重试"
}

internal interface ParkBackend {
    fun catalog(site: Site, request: SourceRequest): SiteCatalog
    fun feed(site: Site, channel: String, options: Map<String, Any>, page: Int, cursor: String?,
             request: SourceRequest, common: Map<String, Map<String, Int>> = emptyMap()): ParkResults
    fun search(site: Site, word: String, page: Int, cursor: String?, request: SourceRequest,
               filters: SiteFilters = SiteFilters()): ParkResults
    fun detail(ref: ParkRef, request: SourceRequest): ParkBook
    fun cover(book: ParkBook, request: SourceRequest): Bitmap?
    fun reader(ref: ParkRef, id: String, request: SourceRequest): uniffi.park_ffi.ChapterImages
    fun chapter(ref: ParkRef, id: String, request: SourceRequest, use: (ParkPageSet) -> Unit)
    fun account(site: Site, request: SourceRequest, values: Map<String, String>? = null): ParkLogin
}

/** One native source catalog per application. Never started by the SEND receiver. */
internal class ParkSources internal constructor(
    val service: SourceService, private val store: ProgressStore,
) : ParkBackend, AutoCloseable {
    private val covers = object : LruCache<String, Bitmap>(12 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.allocationByteCount
    }

    private fun browse(site: Site, method: BrowseMethod, args: JSONArray, request: SourceRequest): JSONObject {
        val response = service.browse(site.key, method, args.toString(), request)
        response.confirmation?.let {
            it.close()
            throw SourceFailure.ConfirmationRequired()
        }
        return JSONObject(requireNotNull(response.content))
    }

    private fun book(site: Site, raw: JSONObject, existing: ParkRef? = null): ParkBook {
        val id = raw.clean("id")
        val ref = existing ?: ParkLinks.parse(id, site)?.takeIf { it.site == site } ?: ParkRef(site, id)
        val title = raw.clean("title").parkTitle().ifEmpty { ref.label }
        val authors = raw.optJSONArray("authors")?.let { list ->
            (0 until minOf(4, list.length())).mapNotNull { list.opt(it) as? String }.joinToString("、")
        }.orEmpty()
        val subtitle = listOf(authors.ifBlank { raw.clean("subtitle") }, raw.clean("language"))
            .filter(String::isNotBlank).distinct().joinToString(" · ").parkTitle()
        val chapters = when {
            existing == null -> emptyList()
            raw.isNull("chapters") -> listOf(ParkChapter(raw.clean("singleChapterId").ifBlank { "_" }, title))
            else -> raw.array("chapters").objects().mapIndexedNotNull { i, item ->
                val cid = item.clean("id")
                if (cid.isEmpty() || cid.length > 512 || cid.any { it.isISOControl() }) null
                else ParkChapter(cid, item.clean("title").parkTitle().ifEmpty { "第 ${i + 1} 章" })
            }.distinctBy { it.id }
        }
        return ParkBook(ref, title, raw.clean("cover"), subtitle, raw.optInt("pages").coerceAtLeast(0),
            chapters, raw.clean("description").parkTitle())
    }

    override fun search(site: Site, word: String, page: Int, cursor: String?, request: SourceRequest,
                        filters: SiteFilters): ParkResults {
        val options = json("keyword" to word, "page" to page, "cursor" to cursor,
            "filters" to JSONObject(filters.options), "common" to JSONObject(filters.common))
        val result = browse(site, BrowseMethod.SEARCH, JSONArray().put(options), request)
        return results(site, result, page, cursor)
    }

    override fun catalog(site: Site, request: SourceRequest) =
        SiteCatalog.parse(JSONObject(service.sourceManifest(site.key, request)))

    override fun feed(site: Site, channel: String, options: Map<String, Any>, page: Int,
                      cursor: String?, request: SourceRequest, common: Map<String, Map<String, Int>>): ParkResults {
        val params = json("page" to page, "cursor" to cursor, "options" to JSONObject(options), "common" to JSONObject(common))
        val result = browse(site, BrowseMethod.FEED, JSONArray().put(channel).put(params), request)
        return results(site, result, page, cursor)
    }

    private fun results(site: Site, result: JSONObject, page: Int, cursor: String?): ParkResults {
        // Discovery.kt accepts mixed flat and grouped feeds, e.g. JM's promote channel.
        if (result.optJSONArray("items") == null && result.optJSONArray("sections") == null)
            throw UserProblem("站点没有返回有效的作品列表")
        val fetched = result.array("items").objects() + result.array("sections").objects().flatMap {
            it.array("items").objects()
        }
        val items = fetched.filter { it.clean("id").isNotEmpty() }
            .map { book(site, it) }.distinctBy { it.ref.key }
        val next = result.clean("cursor").ifBlank { null }
        return ParkResults(items, page, result.optBoolean("hasNext") && (cursor == null || next != cursor),
            next, result.optInt("total").coerceAtLeast(0))
    }

    override fun detail(ref: ParkRef, request: SourceRequest) = book(ref.site,
        browse(ref.site, BrowseMethod.DETAIL, JSONArray().put(ref.id), request), ref)

    override fun cover(book: ParkBook, request: SourceRequest): Bitmap? {
        if (book.cover.isBlank()) return null
        val key = book.ref.key + book.cover.parkDigest()
        covers.get(key)?.let { return it }
        return service.sourceImages(book.ref.site.key, store, request).use { loader ->
            loader.load(book.cover, request).use { asset ->
                val path = asset.path()
                val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeFile(path, options)
                if (options.outWidth <= 0 || options.outHeight <= 0) return null
                options.inJustDecodeBounds = false
                options.inSampleSize = 1
                while (maxOf(options.outWidth, options.outHeight) / options.inSampleSize > 720)
                    options.inSampleSize *= 2
                BitmapFactory.decodeFile(path, options)?.also { covers.put(key, it) }
            }
        }
    }

    override fun reader(ref: ParkRef, id: String, request: SourceRequest) =
        service.comicChapter(store, ChapterKey(ref.site.key, ref.id, id), request)

    override fun chapter(ref: ParkRef, id: String, request: SourceRequest, use: (ParkPageSet) -> Unit) {
        reader(ref, id, request).use { images ->
            use(ParkPageSet(images.count()) { index, consume ->
                images.image(index, false, false, request).use { image -> consume(File(image.path())) }
            })
        }
    }

    override fun account(site: Site, request: SourceRequest, values: Map<String, String>?): ParkLogin {
        val manifest = JSONObject(service.sourceManifest(site.key, request))
        val fields = manifest.optJSONObject("account")?.array("fields")?.objects().orEmpty().map {
            ParkField(it.getString("key"), it.clean("label").ifEmpty { it.getString("key") },
                it.optBoolean("secret"), it.optBoolean("optional"))
        }
        if (fields.isEmpty()) return ParkLogin(fields, false, "")
        if (values != null && values.isEmpty()) {
            service.signOut(site.key, request)
            covers.evictAll()
            return ParkLogin(fields, false, "")
        }
        val status = if (values == null) service.siteAccount(site.key, request)
            else service.signIn(site.key, values, request)
        return ParkLogin(fields, status.configured || status.loggedIn, status.name.parkTitle())
    }

    override fun close() {
        covers.evictAll()
        store.close()
        service.close()
    }

    companion object {
        @Volatile private var instance: ParkSources? = null
        private var installed = false

        // Same ProgressStore preference as the upstream Android app. A settings-only
        // visit must not start the source service or contact a site.
        @Synchronized fun setImageConcurrency(limit: Int) {
            instance?.store?.savePreference("imageConcurrency", limit.coerceIn(2, 12).toString())
        }

        // Keep the commit result. Never initialise the Rust catalog with an unpersisted key.
        @android.annotation.SuppressLint("UseKtx")
        @Synchronized private fun storageKey(context: Context) {
            if (installed) return
            val prefs = context.getSharedPreferences("park-private", Context.MODE_PRIVATE)
            val ref = "park_private_storage_v1"
            if (!prefs.contains(ref)) {
                val random = ByteArray(32).also { SecureRandom().nextBytes(it) }
                val sealed = Device.protect(Base64.encodeToString(random, Base64.NO_WRAP), ref, false)
                random.fill(0)
                check(prefs.edit().putString(ref, sealed).commit())
            }
            val raw = Device.protect(checkNotNull(prefs.getString(ref, null)), ref, true)
            val bytes = Base64.decode(raw, Base64.NO_WRAP)
            try { setPrivateStorageKey(bytes) } finally { bytes.fill(0) }
            installed = true
        }

        fun get(context: Context) = instance ?: synchronized(this) {
            instance ?: create(context.applicationContext).also { instance = it }
        }

        private fun create(context: Context): ParkSources {
            storageKey(context)
            val support = File(context.filesDir, "park-source").apply { mkdirs() }.absolutePath
            val cache = File(context.cacheDir, "park-source").apply { mkdirs() }.absolutePath
            val trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
            trust.init(null as KeyStore?)
            val roots = trust.trustManagers.filterIsInstance<X509TrustManager>().flatMap { manager ->
                manager.acceptedIssuers.map { it.encoded }
            }
            fun asset(name: String) = context.assets.open(name).bufferedReader().use { it.readText() }
            // The upstream database creates park/ and its lock files. Seeding first
            // would fail on a fresh install and make a retry ambiguous.
            val store = ProgressStore.openLibrary(support)
            val service = try { SourceService(support, cache, asset("park_polyfills.js"), "", roots) }
                catch (e: Throwable) { store.close(); throw e }
            try {
                SourceRequest().use { request ->
                    service.loadBundledPlugins(asset("sources/index.json"), object : BundledScripts {
                        override fun asset(name: String): ByteArray? = if (Site.entries.any { name == it.key + ".js" })
                            context.assets.open("sources/$name").use { it.readBytes() } else null
                    }, request)
                }
                val settings = context.getSharedPreferences("park-reader", 0)
                if (settings.contains("concurrency")) {
                    val limit = settings.getInt("concurrency", 6).coerceIn(2, 12)
                    store.savePreference("imageConcurrency", limit.toString())
                }
                return ParkSources(service, store)
            } catch (e: Throwable) {
                service.close()
                store.close()
                throw e
            }
        }
    }
}

/** Propagate cancellation to the Rust request, while keeping the handle alive until the read exits. */
internal suspend fun <T> parkCall(context: Context, block: (ParkBackend, SourceRequest) -> T): T =
    parkRequest { block(ParkSources.get(context), it) }

internal suspend fun <T> parkRequest(block: (SourceRequest) -> T): T =
    coroutineScope {
        suspendCancellableCoroutine { cont ->
            launch(Dispatchers.IO) {
                try {
                    SourceRequest().use { request ->
                        cont.invokeOnCancellation { runCatching { request.cancel() } }
                        if (cont.isActive) cont.resume(block(request))
                    }
                } catch (e: Exception) {
                    if (cont.isActive) cont.resumeWithException(e)
                } catch (_: LinkageError) {
                    if (cont.isActive) cont.resumeWithException(UserProblem("当前设备无法启动站点组件"))
                }
            }
        }
    }
