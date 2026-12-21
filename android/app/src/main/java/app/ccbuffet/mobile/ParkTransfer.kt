package app.ccbuffet.mobile

import org.json.JSONObject
import java.io.Closeable
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ExecutionException
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * One coordinator per confirmed selection. Queue entries contain page numbers
 * and chapter metadata only. The source handle and image bytes stay in Android.
 */
class ParkTransfer internal constructor(
    private val job: JobControl, work: String, title: String, keys: List<String>,
) : Closeable {
    private val ready = ArrayBlockingQueue<String>(8)
    @Volatile private var aborted = false
    @Volatile private var ended = false
    @Volatile private var status = ""
    private val worker = FutureTask {
        Core.consume(json("action" to "parkStream", "work" to work, "title" to title, "select" to keys), this)
    }
    private val consumer = thread(name = "ccbuffet-pages") { worker.run() }

    // These four methods are callbacks from Python. Never use a synchronous
    // Core.call on the producer while the consumer owns the bridge write lock.
    fun isPaused() = job.isPaused() && !aborted
    fun isCancelled() = job.isCancelled() || aborted
    fun progress(pos: Int, total: Int, page: Int, message: String) {
        job.progress(pos, total, page, status + message)
    }

    fun nextPage(wait: Boolean): String {
        if (isCancelled()) return ""
        val page = if (wait) ready.poll(120, TimeUnit.MILLISECONDS) else ready.poll()
        if (page != null) return page
        if (ended) return ready.poll() ?: "end"
        return ""
    }

    internal fun check() {
        job.check()
        if (worker.isDone) {
            result()
            throw UserProblem("汉化任务提前结束，已保留进度")
        }
    }

    internal fun saved(identity: String, chapter: String, index: Int, count: Int, prefix: String) {
        val event = json("identity" to identity, "chapter" to chapter, "index" to index, "count" to count)
        status = "${prefix}原页 $index/$count · "
        val notice = event.toString()
        while (!ready.offer(notice, 120, TimeUnit.MILLISECONDS)) check()
    }

    internal fun finish(): JSONObject {
        ended = true
        return result()
    }

    private fun result(): JSONObject = try {
        worker.get()
    } catch (e: ExecutionException) {
        throw e.cause ?: e
    }

    override fun close() {
        // Source failures terminate pending reads, then let the coordinator
        // persist any response already in flight before another job can start.
        aborted = true
        consumer.join()
    }
}
