package app.ccbuffet.mobile

import android.app.ActivityManager
import android.content.ComponentCallbacks2
import android.content.Context
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.annotation.RequiresApi
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

object Device {
    private const val ALIAS = "ccbuffet.api.v1"
    private lateinit var activity: ActivityManager
    private lateinit var power: PowerManager
    @Volatile private var pressureUntil = 0L

    internal fun monitor(context: Context) {
        activity = context.getSystemService(ActivityManager::class.java)
        power = context.getSystemService(PowerManager::class.java)
        context.registerComponentCallbacks(object : ComponentCallbacks2 {
            override fun onConfigurationChanged(newConfig: Configuration) = Unit
            @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
            override fun onLowMemory() = pressure()
            @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
            override fun onTrimMemory(level: Int) {
                if (level in ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW..ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL ||
                    level >= ComponentCallbacks2.TRIM_MEMORY_BACKGROUND) pressure()
                else if (level == ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN) Core.releaseIdle()
            }
        })
    }

    private fun pressure() {
        pressureUntil = SystemClock.elapsedRealtime() + 45_000
        Core.releaseIdle()
    }

    /** ICU boundaries are UTF-16 offsets. Python indexes Unicode code points. */
    @JvmStatic fun chineseWordEnds(text: String): IntArray {
        val words = android.icu.text.BreakIterator.getWordInstance(java.util.Locale.SIMPLIFIED_CHINESE)
        words.setText(text)
        var previous = words.first()
        var count = 0
        val ends = mutableListOf<Int>()
        while (true) {
            val next = words.next()
            if (next == android.icu.text.BreakIterator.DONE) break
            count += text.codePointCount(previous, next)
            ends.add(count)
            previous = next
        }
        return ends.toIntArray()
    }

    /** Native models use process RAM. Keep Android's own low-memory reserve untouched. */
    @JvmStatic fun capacity(): LongArray {
        val info = ActivityManager.MemoryInfo().also { activity.getMemoryInfo(it) }
        val limited = info.lowMemory || activity.isLowRamDevice || SystemClock.elapsedRealtime() < pressureUntil
        val thermal = if (Build.VERSION.SDK_INT >= 29) power.currentThermalStatus else 0
        return longArrayOf(info.totalMem / 1_048_576, (info.availMem - info.threshold).coerceAtLeast(0) / 1_048_576,
            if (limited) 1L else 0L, if (power.isPowerSaveMode) 1L else 0L, thermal.toLong())
    }

    @Synchronized
    private fun key(create: Boolean): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        check(create)
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256).build()
        )
        return generator.generateKey()
    }

    @JvmStatic fun protect(value: String, endpoint: String, decrypt: Boolean): String {
        val bytes = Base64.decode(value, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val aad = ("ccbuffet.api.v1|" + endpoint).toByteArray()
        val result = if (decrypt) {
            require(bytes.size >= 29 && bytes[0] == 1.toByte())
            cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(128, bytes, 1, 12))
            cipher.updateAAD(aad)
            cipher.doFinal(bytes, 13, bytes.size - 13)
        } else {
            cipher.init(Cipher.ENCRYPT_MODE, key(true))
            check(cipher.iv.size == 12)
            cipher.updateAAD(aad)
            byteArrayOf(1) + cipher.iv + cipher.doFinal(bytes)
        }
        return Base64.encodeToString(result, Base64.NO_WRAP)
    }

    @JvmStatic fun decodeImage(source: String, output: String): String {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            throw UnsupportedOperationException("此 Android 版本无法解码 HEIF 或 AVIF 图片")
        }
        return SystemImageCodec.decode(source, output)
    }
}

/** Keep ImageDecoder types out of the class used by Android 8 for Keystore operations. */
@RequiresApi(Build.VERSION_CODES.P)
private object SystemImageCodec {
    fun decode(source: String, output: String): String {
        var type = "HEIF"
        val bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(File(source))) { decoder, info, _ ->
            require(info.size.width.toLong() * info.size.height <= 24_000_000)
            decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            if (info.mimeType.contains("avif")) type = "AVIF"
        }
        try {
            File(output).outputStream().buffered().use { check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
        } finally {
            bitmap.recycle()
        }
        return type
    }
}

class UserProblem(val reason: String) : Exception(reason)

fun json(vararg pairs: Pair<String, Any?>) = JSONObject().apply {
    for ((key, value) in pairs) put(key, if (value is Collection<*>) JSONArray(value) else value)
}

fun JSONArray.objects(): List<JSONObject> = List(length()) { getJSONObject(it) }
fun JSONArray.strings(): List<String> = List(length()) { getString(it) }
fun JSONObject.array(name: String): JSONArray = optJSONArray(name) ?: JSONArray()
fun JSONObject.copyJson() = JSONObject(toString())

/** All Python calls originate off the UI thread. Python never gets a reference to an Activity. */
object Core {
    @Volatile private var bridge: PyObject? = null
    var extensions = emptySet<String>()
        private set
    var cacheSuffixes = emptySet<String>()
        private set

    @Synchronized fun init(context: Context) {
        if (bridge != null) return
        val app = context.applicationContext as android.app.Application
        PdfRaster.setup(app)
        if (!Python.isStarted()) Python.start(AndroidPlatform(app))
        val module = Python.getInstance().getModule("ccbridge")
        val meta = JSONObject(module.callAttr("initialize", app.filesDir.absolutePath, app.applicationInfo.sourceDir,
            app.cacheDir.absolutePath).toString())
        check(meta.getString("version") == BuildConfig.VERSION_NAME)
        UpdateResources.restore(app, module)
        extensions = meta.getJSONArray("extensions").strings().toSet()
        cacheSuffixes = meta.getJSONArray("cache_suffixes").strings().toSet()
        bridge = module
        Device.monitor(app)
    }

    // Never wait for native inference or the Python interpreter on the UI thread.
    private val trimming = java.util.concurrent.atomic.AtomicBoolean()
    internal fun releaseIdle() {
        val module = bridge ?: return
        if (trimming.compareAndSet(false, true)) kotlin.concurrent.thread(isDaemon = true, name = "ccbuffet-trim") {
            try { module.callAttr("release_idle") }
            finally { trimming.set(false) }
        }
    }

    private fun parse(response: PyObject): JSONObject = JSONObject(response.toString()).also {
        if (it.has("problem")) throw UserProblem(it.getString("problem"))
    }

    fun call(command: String, payload: JSONObject = JSONObject()): JSONObject =
        parse(checkNotNull(bridge).callAttr("call", command, payload.toString()))

    internal fun changeResources(data: String): Boolean =
        checkNotNull(bridge).callAttr("activate_resources", data).toBoolean()

    internal fun beginJob() { checkNotNull(bridge).callAttr("begin_job") }
    internal fun endJob() { checkNotNull(bridge).callAttr("end_job") }

    fun process(payload: JSONObject, callback: JobControl): JSONObject =
        parse(checkNotNull(bridge).callAttr("process", payload.toString(), callback))

    internal fun consume(payload: JSONObject, callback: ParkTransfer): JSONObject =
        parse(checkNotNull(bridge).callAttr("process", payload.toString(), callback))

    fun cacheHeader(prefix: ByteArray): Boolean =
        checkNotNull(bridge).callAttr("cache_header", prefix).toBoolean()

    fun bookCover(sid: Int): ByteArray =
        checkNotNull(bridge).callAttr("book_cover", sid).toJava(ByteArray::class.java)

    fun preview(id: Int, result: Boolean, bound: Int, edition: String = ""): ByteArray =
        checkNotNull(bridge).callAttr("preview", id, result, bound, edition).toJava(ByteArray::class.java)
}
