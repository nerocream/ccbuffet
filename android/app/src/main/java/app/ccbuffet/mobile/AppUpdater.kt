package app.ccbuffet.mobile

import android.app.Application
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.compose.runtime.*
import androidx.core.content.FileProvider
import androidx.core.content.edit
import kotlinx.coroutines.*
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.URL
import java.util.Locale
import javax.net.ssl.HttpsURLConnection

private const val MAX_APK = 512L * 1024 * 1024
private const val MANIFEST_LIMIT = 64L * 1024
internal const val PIN = "8cd62b3fb5dce5ecf6e4d03bf23a96e17b3f74bf09a05f73728ddb085bcd9bda"
internal fun updateSize(bytes: Long) = when {
    bytes < 1024 -> "$bytes B"
    bytes < 1048576 -> String.format(Locale.ROOT, "%.1f KiB", bytes / 1024.0)
    else -> String.format(Locale.ROOT, "%.2f MiB", bytes / 1048576.0)
}

internal data class UpdateAsset(val url: URL, val bytes: Long, val sha: String)
internal data class UpdateOffer(val version: String, val code: Int, val notes: String,
                                val full: UpdateAsset, val patch: UpdateAsset?)

internal fun updateUrl(value: String): URL {
    val url = runCatching { java.net.URI(value).toURL() }.getOrNull()
    if (url == null || url.protocol != "https" || url.host.isBlank() || url.userInfo != null ||
        url.ref != null || value.length > 2048) throw UserProblem("请填写 HTTPS 更新清单地址")
    return url
}

// 41205 could store an empty index when only the automatic-check switch changed.
internal fun effectiveUpdateIndex(value: String?) =
    value.orEmpty().trim().ifEmpty { BuildConfig.UPDATE_INDEX }

internal fun readOffer(index: URL, data: JSONObject, code: Int, baseHash: () -> String): UpdateOffer? {
    fun JSONObject.asset(): UpdateAsset {
        val name = getString("file")
        val length = getLong("bytes")
        val digest = getString("sha256").lowercase(Locale.ROOT)
        if (!name.matches(Regex("[A-Za-z0-9_-][A-Za-z0-9_.-]{0,158}")) ||
            length !in 1..MAX_APK || !digest.matches(Regex("[0-9a-f]{64}")))
            throw UserProblem("更新清单中的文件信息不完整")
        return UpdateAsset(URL(index, name), length, digest)
    }
    if (data.getString("package") != "app.ccbuffet.park" || !data.getString("signerSha256").equals(PIN, true))
        throw UserProblem("更新清单与此应用不匹配")
    val next = data.getLong("versionCode")
    if (next <= code) return null
    if (next > Int.MAX_VALUE) throw UserProblem("版本号无效")
    // A stand-alone asset channel has no APK for older clients. Never parse
    // its signed resources as an application package or apply them cross-build.
    if (!data.has("file") && data.optJSONObject("resources") != null) return null
    val full = data.asset()
    val local by lazy(baseHash)
    val patch = data.array("patches").objects().firstOrNull {
        it.optInt("fromCode") == code && it.optString("fromSha256").equals(local, true)
    }?.asset()?.takeIf { it.bytes < full.bytes }
    return UpdateOffer(data.getString("version").take(36), next.toInt(),
        data.optString("notes").trim().take(1200), full, patch)
}

/** No account cookies, API credentials, book names or model data are attached to these requests. */
private fun <T> fetch(initial: URL, limit: Long, consume: (InputStream) -> T): T {
    var url = initial
    repeat(6) {
        val connection = url.openConnection() as HttpsURLConnection
        try {
            connection.connectTimeout = 7000
            connection.readTimeout = if (limit == MANIFEST_LIMIT) 9000 else 30000
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.setRequestProperty("Accept-Encoding", "identity")
            when (val status = connection.responseCode) {
                301, 302, 303, 307, 308 -> {
                    val location = connection.getHeaderField("Location") ?: throw IOException()
                    url = updateUrl(URL(url, location).toExternalForm())
                }
                200 -> {
                    if (connection.contentLengthLong > limit) throw UserProblem("下载文件超过声明大小")
                    return connection.inputStream.use(consume)
                }
                404 -> if (limit == MANIFEST_LIMIT) {
                    throw UserProblem("未找到更新清单（HTTP 404），请核对地址或稍后再试")
                } else throw UserProblem("未找到更新文件（HTTP 404），请重新检查更新")
                else -> throw UserProblem("更新服务器返回 HTTP $status")
            }
        } finally { connection.disconnect() }
    }
    throw UserProblem("更新地址重定向次数过多")
}

internal fun readIndex(input: InputStream): JSONObject {
    val buffer = ByteArray(MANIFEST_LIMIT.toInt() + 1)
    var count = 0
    while (count < buffer.size) {
        val n = input.read(buffer, count, buffer.size - count)
        if (n < 0) return JSONObject(String(buffer, 0, count, Charsets.UTF_8))
        count += n
    }
    throw UserProblem("更新清单过大")
}

internal class AppUpdater(
    private val app: Application,
    private val scope: CoroutineScope,
    private val stream: (URL, Long, (InputStream) -> Unit) -> Unit = { url, limit, read ->
        fetch(url, limit, read)
    },
) {
    private val prefs = app.getSharedPreferences("app-updates", 0)
    private val base get() = File(app.applicationInfo.sourceDir)
    private val verified get() = File(app.cacheDir, "ccbuffet-verified")
    private var action: Job? = null
    private var startupChecked = false
    var address by mutableStateOf(effectiveUpdateIndex(prefs.getString("index", null)))
        private set
    var auto by mutableStateOf(prefs.getBoolean("auto", true))
        private set
    var open by mutableStateOf(false)
    var announce by mutableStateOf(false)
    var offer by mutableStateOf<UpdateOffer?>(null)
        private set
    var resources by mutableStateOf<ResourceOffer?>(null)
        private set
    var resourceRevision by mutableIntStateOf(UpdateResources.revision(app))
        private set
    var applying by mutableStateOf(false)
        private set
    var ready by mutableStateOf<Pair<File, Int>?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var status by mutableStateOf("")
    var fraction by mutableFloatStateOf(-1f)
        private set
    val summary get() = when {
        ready != null -> "已校验 · 等待安装"
        offer != null -> "发现新版本 · ${offer?.code}"
        resources != null -> "有可用的资源更新"
        else -> "当前 ${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）"
    }

    init {
        // Only files generated by this updater are ever removed.
        scope.launch(Dispatchers.IO) {
            val cutoff = System.currentTimeMillis() - 24 * 3600_000L
            listOf(verified, File(app.cacheDir, "ccbuffet-staging")).forEach { folder ->
                folder.listFiles()?.filter { it.name.startsWith("app-") && it.lastModified() < cutoff }
                    ?.forEach { it.delete() }
            }
        }
    }

    fun configure(value: String, enabled: Boolean): Boolean {
        val endpoint = effectiveUpdateIndex(value)
        if (busy) return false
        if (endpoint.isNotEmpty()) try { updateUrl(endpoint) }
        catch (e: UserProblem) { status = e.reason; return false }
        if (address != endpoint) { offer = null; resources = null; announce = false }
        address = endpoint
        auto = enabled
        prefs.edit {
            if (address == BuildConfig.UPDATE_INDEX) remove("index") else putString("index", address)
            putBoolean("auto", auto)
        }
        status = "已保存更新设置"
        return true
    }

    fun later() {
        startupChecked = true
        announce = false
        open = false
    }

    private fun execute(label: String, block: suspend () -> Unit) {
        if (busy) return
        busy = true
        status = label
        fraction = -1f
        action = scope.launch {
            try { block() }
            catch (e: CancellationException) { status = "已取消"; throw e }
            catch (e: UserProblem) { status = e.reason }
            catch (_: org.json.JSONException) { status = "未能识别更新清单，请核对地址" }
            catch (_: Exception) { status = "更新未完成，请检查网络、文件和设备空间后重试" }
            finally { busy = false; applying = false; fraction = -1f }
        }
    }

    fun cancel() { if (!applying) action?.cancel() }

    fun check(automatic: Boolean = false) {
        if (busy || ready != null || (automatic && (startupChecked || !auto || open || address.isBlank()))) return
        if (address.isBlank()) { status = "请先设置更新清单地址"; return }
        startupChecked = true
        execute("正在检查新版本") {
            val response = withContext(Dispatchers.IO) {
                val index = updateUrl(address)
                lateinit var data: JSONObject
                stream(index, MANIFEST_LIMIT) { data = readIndex(it) }
                ensureActive()
                val apk = readOffer(index, data, BuildConfig.VERSION_CODE) {
                    AppUpdateFiles.sha256(base)
                }
                val hot = if (data.optInt("versionCode") == BuildConfig.VERSION_CODE)
                    UpdateResources.find(app, index, data.optJSONObject("resources")) else null
                Triple(apk, hot, data.getLong("versionCode"))
            }
            offer = response.first
            resources = response.second
            resourceRevision = UpdateResources.revision(app)
            status = when {
                offer != null || resources != null -> ""
                response.third > BuildConfig.VERSION_CODE -> "此资源仅适用于版本 ${response.third}，请先更新应用"
                else -> "当前已是最新版本"
            }
            announce = automatic && !open && (offer != null || resources != null)
        }
    }

    fun changeData(restore: Boolean = false) {
        val plan = if (restore) null else resources ?: return
        execute("正在准备更新资源") {
            withContext(Dispatchers.IO) {
                if (plan != null) {
                    var done = 0L
                    val buffer = ByteArray(128 * 1024)
                    for (asset in plan.downloads) {
                        val temp = File.createTempFile("app-data-", ".part", app.cacheDir)
                        try {
                            stream(asset.url, asset.bytes) { stream ->
                                temp.outputStream().use { output ->
                                    var size = 0L
                                    while (true) {
                                        ensureActive()
                                        val n = stream.read(buffer)
                                        if (n < 0) break
                                        size += n
                                        if (size > asset.bytes) throw UserProblem("资源长度异常")
                                        output.write(buffer, 0, n)
                                        fraction = (done + size).toFloat() / plan.bytes
                                    }
                                }
                            }
                            UpdateResources.store(app, asset, temp)
                            done += asset.bytes
                        } finally { temp.delete() }
                    }
                }
                ensureActive()
                applying = true
                status = "正在校验并切换资源"
                UpdateResources.activate(app, plan)
            }
            resourceRevision = UpdateResources.revision(app)
            resources = null
            status = if (restore) "已恢复内置资源" else "资源已更新，下次处理即生效"
        }
    }

    fun download(patch: Boolean) {
        val update = offer ?: return
        val asset = if (patch) update.patch ?: return else update.full
        if (busy || ready != null) return
        execute("正在下载 ${updateSize(asset.bytes)}") {
            val staging = File(app.cacheDir, "ccbuffet-staging")
            val token = "app-" + java.util.UUID.randomUUID()
            val raw = File(staging, "$token.part")
            val built = File(staging, "$token.apk")
            val target = File(verified, "$token.apk")
            try {
                ready = withContext(Dispatchers.IO) {
                    staging.mkdirs()
                    verified.mkdirs()
                    val reserve = if (patch) update.full.bytes else 0L
                    if (staging.usableSpace < reserve + asset.bytes + 16L * 1048576)
                        throw UserProblem("设备空间不足，请清理空间后重试")
                    stream(asset.url, asset.bytes) { input ->
                        val buffer = ByteArray(128 * 1024)
                        var total = 0L
                        raw.outputStream().use { output ->
                            while (true) {
                                ensureActive()
                                val n = input.read(buffer)
                                if (n < 0) break
                                total += n
                                if (total > asset.bytes) throw UserProblem("更新文件过大")
                                output.write(buffer, 0, n)
                                fraction = total.toFloat() / asset.bytes
                            }
                        }
                        if (total != asset.bytes)
                            throw UserProblem("更新文件不完整")
                    }
                    ensureActive()
                    if (patch) {
                        if (AppUpdateFiles.sha256(raw) != asset.sha)
                            throw UserProblem("补丁校验失败，请重试或选择完整包")
                        status = "正在本机合成安装包"
                        fraction = 0f
                        AppUpdateFiles.applyPatch(base, raw, built) { done, total ->
                            ensureActive()
                            fraction = done.toFloat() / total
                        }
                    } else if (!raw.renameTo(built)) throw IOException()
                    ensureActive()
                    status = "正在核对包名、签名和版本"
                    fraction = -1f
                    if (built.length() != update.full.bytes)
                        throw UserProblem("安装包大小与更新清单不一致")
                    val code = AppUpdateFiles.verify(app, built, update.code, update.full.sha)
                    ensureActive()
                    if (!built.renameTo(target)) throw IOException()
                    target to code
                }
                status = "版本 ${ready?.second} 校验通过，确认后由系统安装"
            } finally {
                withContext(NonCancellable + Dispatchers.IO) {
                    raw.delete()
                    built.delete()
                    if (ready?.first != target) target.delete()
                }
            }
        }
    }

    fun discard() {
        if (busy) return
        val file = ready?.first ?: return
        ready = null
        status = ""
        scope.launch(Dispatchers.IO) { file.delete() }
    }

    fun install(context: Context, blocked: Boolean) {
        val (target, code) = ready ?: return
        if (blocked || Jobs.progress.value != null) { status = "请先完成当前任务并保存编辑"; return }
        try {
            if (!target.isFile) { ready = null; status = "缓存已清理，请重新下载"; return }
            if (!context.packageManager.canRequestPackageInstalls()) {
                status = "允许来自此应用的安装后，返回这里点「安装更新」"
                context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${app.packageName}")))
                return
            }
            val file = FileProvider.getUriForFile(context, app.packageName + ".updates", target)
            context.startActivity(Intent(Intent.ACTION_VIEW)
                .setDataAndType(file, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
            status = "已交给系统安装版本 $code"
        } catch (_: Exception) { status = "无法打开系统安装界面，请检查安装权限" }
    }
}
