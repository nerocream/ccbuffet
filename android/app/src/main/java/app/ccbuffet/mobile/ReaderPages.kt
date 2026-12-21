// Android chapter loading and priority policy adapted from Hentai-Park (AGPL-3.0).
package app.ccbuffet.mobile

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import uniffi.park_ffi.ChapterImages
import java.io.IOException

private fun readBitmap(path: String, maxPixels: Long): Bitmap? {
    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(path, options)
    if (options.outWidth <= 0 || options.outHeight <= 0) return null
    options.inJustDecodeBounds = false
    options.inSampleSize = 1
    while (options.outWidth.toLong() * options.outHeight / options.inSampleSize / options.inSampleSize > maxPixels)
        options.inSampleSize *= 2
    return BitmapFactory.decodeFile(path, options)
}

internal data class ReaderFile(val id: Int, val original: String, val result: String, val ready: Boolean,
                               val editionNote: String = "")

/** Only one native generation is retained, until the user leaves the detail or changes chapters. */
internal class ReaderPages private constructor(
    val count: Int,
    val aspects: List<Double>,
    private val native: ChapterImages?,
    private val files: List<ReaderFile>,
) : AutoCloseable {
    val local get() = native == null
    val hasResults = files.any { it.ready }
    fun translated(index: Int) = files.getOrNull(index)?.ready == true
    fun editionNote(index: Int) = files.getOrNull(index)?.editionNote.orEmpty()

    companion object {
        fun remote(native: ChapterImages): ReaderPages {
            val size = native.count()
            if (size <= 0) throw UserProblem("本章暂无可阅读的页面")
            return ReaderPages(size, native.aspects(), native, emptyList())
        }

        suspend fun local(sid: Int, pid: Int, uid: String, identity: String? = null, work: String? = null,
                          expected: Int = 0): ReaderPages = withContext(Dispatchers.IO) {
            val query = json("sid" to sid, "pid" to pid, "uid" to uid)
            if (identity != null) query.put("identity", identity).put("work", work).put("expected", expected)
            val data = Core.call("readerPages", query)
            val files = data.array("pages").objects().map {
                ReaderFile(it.getInt("id"), it.getString("original"), it.getString("result"),
                    it.getBoolean("ready"), it.optString("editionNote"))
            }
            if (files.isEmpty()) throw UserProblem("图片包中没有可读页面")
            ReaderPages(files.size, emptyList(), null, files)
        }
    }

    suspend fun decode(index: Int, edition: Boolean, crop: Boolean, maxPixels: Long): Bitmap {
        if (native != null) return parkRequest { request ->
            repeat(2) {
                native.image(index, crop, false, request).use { asset ->
                    readBitmap(asset.path(), maxPixels)?.let { return@parkRequest it }
                    asset.invalidate()
                }
            }
            throw IOException()
        }
        return withContext(Dispatchers.IO) {
            val file = files[index]
            val result = edition && file.ready
            val path = if (result) file.result else file.original
            if (path.isNotEmpty()) readBitmap(path, maxPixels)?.let { return@withContext it }
            ensureActive()
            val bytes = Core.preview(file.id, result, if (maxPixels <= 2_000_000) 1600 else 3072)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: throw IOException()
        }
    }

    suspend fun warm(index: Int, crop: Boolean) {
        // Native tickets deduplicate visible/preload reads, and promote in-flight requests
        // if the reader turns the page while it is being downloaded. Do not decode ahead.
        if (native != null) parkRequest { req -> native.image(index, crop, true, req).close() }
    }

    override fun close() { native?.close() }
}

private val visibleSlots = Semaphore(2)

/**
 * A sliding, cancellable window. All scheduling operations are confined to the UI
 * coroutine. Keep overlapping jobs alive across turns. Never allocate a bitmap for
 * every future network page or put a user-visible request behind the warm-up queue.
 */
internal class ReaderWindow(
    private val pages: ReaderPages,
    private val scope: CoroutineScope,
    private val edition: Boolean,
    private val crop: Boolean,
    strip: Boolean,
    concurrency: Int = 6,
) : AutoCloseable {
    private val maxPixels = if (strip) 2_000_000L else 8_000_000L
    // Leave room for foreground reads and other visible images in the shared upstream pool.
    private val background = Semaphore((concurrency / 3).coerceIn(1, 4))
    private val pending = mutableMapOf<Int, Job>()
    private class Shared(val work: Deferred<Result<Bitmap>>, var readers: Int = 0)
    private val localReads = mutableMapOf<Int, Shared>()
    private val recent = object : LruCache<Int, Bitmap>(
        minOf(24 * 1024 * 1024L, Runtime.getRuntime().maxMemory() / 10).toInt().coerceAtLeast(1)
    ) {
        override fun sizeOf(key: Int, value: Bitmap) = value.allocationByteCount.coerceAtLeast(1)
    }

    private suspend fun local(index: Int): Bitmap {
        recent.get(index)?.let { return it }
        // Only a single future local page is decoded. Visible reads join it instead of
        // decoding large local files twice, including PDF and multi-frame fallbacks.
        val read = localReads.getOrPut(index) {
            Shared(scope.async {
                try { Result.success(visibleSlots.withPermit { pages.decode(index, edition, false, maxPixels) }) }
                catch (e: CancellationException) { throw e }
                catch (e: Exception) { Result.failure(e) }
            })
        }
        read.readers++
        try {
            return read.work.await().getOrThrow().also { recent.put(index, it) }
        } finally {
            if (--read.readers == 0) {
                localReads.remove(index)
                read.work.cancel()
            }
        }
    }

    suspend fun read(index: Int): Bitmap {
        recent.get(index)?.let { return it }
        if (pages.local) return local(index)
        return visibleSlots.withPermit { pages.decode(index, edition, crop, maxPixels) }
            .also { recent.put(index, it) }
    }

    fun plan(index: Int, limit: Int) {
        val size = limit.coerceIn(0, if (pages.local) 1 else 10)
        val ahead = index + 1 until minOf(pages.count, index + 1 + size)
        pending.keys.toList().filterNot { it in ahead }.forEach { pending.remove(it)?.cancel() }
        for (next in ahead) {
            if (next in pending || recent.get(next) != null) continue
            pending[next] = scope.launch {
                try {
                    background.withPermit {
                        if (pages.local) local(next) else pages.warm(next, crop)
                    }
                } catch (e: CancellationException) { throw e }
                catch (_: Exception) { /* A speculative failure is retried only on a visible read. */ }
            }
        }
    }

    fun pause() {
        pending.values.forEach { it.cancel() }
        pending.clear()
    }

    override fun close() {
        pause()
        localReads.values.toList().forEach { it.work.cancel() }
        localReads.clear()
        recent.evictAll()
    }
}
