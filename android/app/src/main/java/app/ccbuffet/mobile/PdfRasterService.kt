package app.ccbuffet.mobile

import android.app.Application
import android.app.Service
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.os.IBinder
import android.os.ParcelFileDescriptor
import androidx.core.graphics.createBitmap
import java.io.File
import java.util.concurrent.CompletableFuture
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

private object PdfSplicer {
    init { System.loadLibrary("ccpdf") }
    external fun merge(original: Int, replacements: Int, target: Int, expected: Int, indices: IntArray): Boolean
}

/** Isolated process, no network or access to app-private storage by path. */
class PdfRasterService : Service() {
    private val delegate = object : IPdfRaster.Stub() {
        private fun <T> read(fd: ParcelFileDescriptor, block: (PdfRenderer) -> T): T {
            try {
                // The renderer takes ownership of the incoming descriptor.
                return PdfRenderer(fd).use(block)
            } catch (e: SecurityException) {
                throw SecurityException("无法打开受保护的 PDF")
            } catch (e: Exception) {
                throw IllegalArgumentException("无法读取 PDF，请检查文件完整性")
            } finally {
                runCatching { fd.close() }
            }
        }

        override fun inspect(pdf: ParcelFileDescriptor): IntArray = read(pdf) { intArrayOf(it.pageCount) }

        override fun splice(pdf: ParcelFileDescriptor, replacements: ParcelFileDescriptor,
                            target: ParcelFileDescriptor, expected: Int, indices: IntArray): Boolean =
            pdf.use { src ->
                replacements.use { selected ->
                    target.use { dst ->
                        PdfSplicer.merge(src.fd, selected.fd, dst.fd, expected, indices)
                    }
                }
            }

        override fun render(pdf: ParcelFileDescriptor, index: Int, maxEdge: Int, target: ParcelFileDescriptor): IntArray {
            ParcelFileDescriptor.AutoCloseOutputStream(target).use { out ->
                return read(pdf) { doc ->
                    require(index in 0 until doc.pageCount)
                    doc.openPage(index).use { page ->
                        val w = page.width
                        val h = page.height
                        require(w in 1..144000 && h in 1..144000)
                        if (maxEdge <= 0) return@read intArrayOf(doc.pageCount, w, h, 0, 0)
                        val pixels = 12_000_000
                        val factor = minOf(3.0, sqrt(pixels.toDouble() / w / h), min(10000, maxEdge).toDouble() / maxOf(w, h))
                        var width = (w * factor).roundToInt().coerceAtLeast(1)
                        var height = (h * factor).roundToInt().coerceAtLeast(1)
                        if (width.toLong() * height > pixels) {
                            if (width > height) width = pixels / height else height = pixels / width
                        }
                        val image = createBitmap(width, height)
                        try {
                            image.eraseColor(Color.WHITE)
                            page.render(image, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                            check(image.compress(Bitmap.CompressFormat.PNG, 100, out))
                        } finally { image.recycle() }
                        intArrayOf(doc.pageCount, w, h, width, height)
                    }
                }
            }
        }
    }
    override fun onBind(intent: Intent): IBinder = delegate
}

/** Calls originate on a worker thread. Reuse the isolated process for consecutive pages. */
object PdfRaster {
    private lateinit var app: Application
    private val timer by lazy { Executors.newSingleThreadScheduledExecutor() }
    private var pending: ScheduledFuture<*>? = null
    private var active: Connection? = null

    fun setup(application: Application) { app = application }

    private class Connection : ServiceConnection {
        val ready = CompletableFuture<IPdfRaster>()
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            ready.complete(IPdfRaster.Stub.asInterface(binder))
        }
        override fun onServiceDisconnected(name: ComponentName) {
            ready.completeExceptionally(IllegalStateException("PDF 进程已停止"))
        }
        override fun onBindingDied(name: ComponentName) = onServiceDisconnected(name)
        override fun onNullBinding(name: ComponentName) = onServiceDisconnected(name)
    }

    @Synchronized private fun release(holder: Connection) {
        if (active === holder) {
            runCatching { app.unbindService(holder) }
            active = null
        }
    }

    @Synchronized private fun <T> connected(call: (IPdfRaster) -> T): T {
        pending?.cancel(false)
        val holder = active ?: Connection().also {
            check(app.bindService(Intent(app, PdfRasterService::class.java), it, Context.BIND_AUTO_CREATE))
            active = it
        }
        try {
            return call(holder.ready.get(20, TimeUnit.SECONDS))
        } catch (e: Exception) {
            release(holder)
            throw e
        } finally {
            pending = timer.schedule({ release(holder) }, 20, TimeUnit.SECONDS)
        }
    }

    @JvmStatic fun read(path: String, page: Int, limit: Int, output: String): IntArray = connected { remote ->
        ParcelFileDescriptor.open(File(path), ParcelFileDescriptor.MODE_READ_ONLY).use { input ->
            if (page < 0) remote.inspect(input)
            else {
                val mode = ParcelFileDescriptor.MODE_CREATE or ParcelFileDescriptor.MODE_TRUNCATE or ParcelFileDescriptor.MODE_WRITE_ONLY
                ParcelFileDescriptor.open(File(output), mode).use { target -> remote.render(input, page, limit, target) }
            }
        }
    }

    @JvmStatic fun splice(input: Int, translated: Int, output: Int, expected: Int, indices: IntArray): Boolean =
        connected { remote ->
            ParcelFileDescriptor.fromFd(input).use { original ->
                ParcelFileDescriptor.fromFd(translated).use { selected ->
                    ParcelFileDescriptor.fromFd(output).use { target ->
                        remote.splice(original, selected, target, expected, indices)
                    }
                }
            }
        }
}
