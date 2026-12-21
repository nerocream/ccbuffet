package app.ccbuffet.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.IBinder
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject
import java.io.IOException

sealed class Request(val label: String) {
    internal class Park(val key: String, val translate: Boolean) :
        Request(if (translate) "导入并汉化" else "导入工作台")
    class Run(val data: JSONObject, title: String) : Request(title)
    class Import(val tree: Uri?, val uris: List<Uri>, val sid: Int, val recursive: Boolean,
                 val run: Boolean) : Request(if (run) "导入并汉化" else "导入图片包")
    class Export(val uri: Uri, val ids: List<Int>, val zip: Boolean, val loose: JSONObject? = null,
                 val pdf: Boolean = false, val keepOriginal: Boolean = false) :
        Request(if (pdf) "合成并导出 PDF" else "导出文件")
}

data class Progress(val title: String, val pos: Int = 0, val total: Int = 0, val page: Int = 0,
                    val text: String = "正在准备", val paused: Boolean = false, val cancelled: Boolean = false)
data class Completion(val result: JSONObject, val problem: Boolean = false)

class JobControl(title: String, private val update: (Progress) -> Unit) {
    private var interrupt: (() -> Unit)? = null
    @Synchronized internal fun onStop(action: (() -> Unit)?) {
        interrupt = action
        if (isCancelled()) action?.invoke()
    }
    @Volatile var current = Progress(title)
        private set

    fun isPaused() = current.paused
    fun isCancelled() = current.cancelled
    @Synchronized fun progress(pos: Int, total: Int, page: Int, message: String) {
        current = current.copy(pos = pos, total = total, page = page, text = message)
        update(current)
    }
    @Synchronized fun toggle(stop: Boolean) {
        if (isCancelled()) return
        current = current.copy(paused = !stop && !current.paused, cancelled = stop)
        if (stop) interrupt?.invoke()
        update(current)
    }
    fun check() {
        while (isPaused()) Thread.sleep(120)
        if (isCancelled()) throw UserProblem("已停止任务")
    }
}

internal fun Exception.userMessage() = when (this) {
    is UserProblem -> reason
    is SecurityException -> "没有文件访问权限，请重新选择"
    is IOException -> "无法读写文件，请检查可用空间和文件权限"
    else -> "本次操作未完成，请重试。若问题持续，请到设置中校验本地资源。"
}

/** Keep the payload private and avoid Binder size limits for large books. */
object Jobs {
    val progress = MutableStateFlow<Progress?>(null)
    val completion = MutableStateFlow<Completion?>(null)
    @Volatile private var preparing = CompletableDeferred(Unit)
    suspend fun awaitSettingsSnapshot() = preparing.await()
    internal fun snapshotReady() { preparing.complete(Unit) }
    private var pending: Request? = null
    @Volatile var control: JobControl? = null
        private set

    @Synchronized fun submit(context: Context, request: Request) {
        if (progress.value != null) throw UserProblem("请等待当前任务结束")
        preparing = CompletableDeferred()
        pending = request
        progress.value = Progress(request.label)
        try {
            context.startForegroundService(Intent(context, MediaJobService::class.java))
        } catch (e: Exception) {
            pending = null
            snapshotReady()
            progress.value = null
            throw UserProblem("请回到应用前台后再次开始")
        }
    }
    @Synchronized fun take(notify: (Progress) -> Unit): Pair<Request, JobControl>? {
        val request = pending ?: return null
        pending = null
        val job = JobControl(request.label) {
            progress.value = it
            notify(it)
        }
        control = job
        return request to job
    }
    @Synchronized fun finish(job: JobControl, done: Completion) {
        if (control !== job) return
        control = null
        snapshotReady()
        progress.value = null
        completion.value = done
    }
}

class MediaJobService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val channel = "local-work"
    private val manager by lazy { getSystemService(NotificationManager::class.java) }
    private var last = 0L
    override fun onBind(intent: Intent?): IBinder? = null

    private fun notification(p: Progress): Notification {
        val flags = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), flags)
        val cancel = PendingIntent.getService(this, 1, Intent(this, MediaJobService::class.java).setAction("stop"), flags)
        val status = when {
            p.cancelled -> "正在安全停止"
            p.paused -> "已暂停"
            p.total > 0 -> "进度 ${p.pos.coerceIn(0, p.total)} / ${p.total}"
            else -> "处理中"
        }
        return Notification.Builder(this, channel)
            .setSmallIcon(R.drawable.ic_job).setContentTitle("ccbuffet · " + p.title)
            .setContentText(status).setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setProgress(p.total.coerceAtLeast(0), p.pos.coerceAtLeast(0), p.total <= 0)
            .addAction(Notification.Action.Builder(null, "停止", cancel).build()).build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == "stop") {
            Jobs.control?.toggle(true) ?: stopSelf()
            return START_NOT_STICKY
        }
        val (request, job) = Jobs.take {
            val now = android.os.SystemClock.elapsedRealtime()
            if (now - last > 550 || it.paused || it.cancelled) {
                last = now
                runCatching { manager.notify(1, notification(it)) }
            }
        } ?: run {
            if (Jobs.control == null) stopSelf()
            return START_NOT_STICKY
        }
        try {
            manager.createNotificationChannel(NotificationChannel(channel, "图片处理", NotificationManager.IMPORTANCE_LOW))
            val banner = notification(job.current)
            when {
                Build.VERSION.SDK_INT >= 35 -> startForeground(1, banner, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROCESSING)
                Build.VERSION.SDK_INT >= 29 -> startForeground(1, banner, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
                else -> startForeground(1, banner)
            }
        } catch (e: Exception) {
            Jobs.finish(job, Completion(json("message" to "无法启动后台处理，请检查应用权限后重试"), true))
            stopSelf()
            return START_NOT_STICKY
        }
        scope.launch {
            val done = try {
                Core.init(this@MediaJobService)
                Core.beginJob()
                Jobs.snapshotReady()
                val result = try {
                    when (request) {
                        is Request.Park -> ParkImporter.run(this@MediaJobService, request, job)
                        is Request.Run -> Core.process(request.data, job)
                        is Request.Import -> Documents.importPack(this@MediaJobService, request, job)
                        is Request.Export -> Documents.export(this@MediaJobService, request, job)
                    }
                } finally { Core.endJob() }
                Completion(result)
            } catch (e: Exception) {
                Completion(json("message" to e.userMessage()), !job.isCancelled())
            }
            withContext(NonCancellable + Dispatchers.Main.immediate) {
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                Jobs.finish(job, done)
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        Jobs.control?.toggle(true)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }
}
