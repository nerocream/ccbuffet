package app.ccbuffet.mobile

import android.content.Context
import android.graphics.BitmapFactory
import org.json.JSONObject
import uniffi.park_ffi.Request as SourceRequest
import java.io.File
import java.io.FileOutputStream
import java.security.DigestOutputStream
import java.security.MessageDigest

/** A completed chapter is a normal ccbuffet pack. Partial chapters never enter its queue. */
internal object ParkImporter {
    private const val MAX_PAGES = 2000
    private const val MAX_BYTES = 96L * 1024 * 1024
    private data class Selection(val keys: List<String>, val processed: JSONObject? = null)

    fun run(context: Context, request: Request.Park, control: JobControl,
            backend: () -> ParkBackend = { ParkSources.get(context) }): JSONObject {
        val inbox = ParkInbox.of(context)
        val entry = inbox.get(request.key) ?: throw UserProblem("条目已移除")
        var imported = false
        try {
            control.check()
            inbox.update(entry.key) { it.copy(state = "准备导入") }
            val selection = when {
                entry.isFile -> {
                    val result = Core.process(json("action" to "parkImport", "kind" to entry.kind,
                        "token" to entry.token, "count" to entry.count, "title" to entry.title,
                        "work" to entry.key, "identity" to entry.key), control)
                    control.check()
                    if (!result.has("sid")) throw UserProblem("本地文件未能导入")
                    Selection(listOf(entry.key))
                }
                entry.ref != null && entry.selected.isNotEmpty() ->
                    download(context, entry, control, inbox, backend, request.translate)
                else -> throw UserProblem("请先查看作品并选择章节")
            }
            control.check()
            val target = selection.processed ?: Core.call("parkLookup", json("work" to entry.key, "select" to selection.keys))
            imported = true
            inbox.update(entry.key) { it.copy(sid = target.getInt("sid"), pid = target.getInt("pid"),
                uid = target.getString("uid"), state = "已导入 · ${target.getJSONArray("ids").length()} 页") }
            if (!request.translate) return target
            control.check()
            if (target.has("translationProblem")) throw UserProblem(target.getString("translationProblem"))
            val result = selection.processed ?: Core.process(json("action" to "auto", "sid" to target.getInt("sid"),
                "scoped" to true, "parkOrder" to !entry.isFile, "ids" to target.getJSONArray("ids")), control)
            val message = result.optString("message")
            inbox.update(entry.key) { it.copy(state = "已导入 · " + message.take(80)) }
            return result.put("sid", target.getInt("sid")).put("pid", target.getInt("pid"))
        } catch (e: Exception) {
            val why = when {
                control.isCancelled() -> "已停止，已完成的进度已保留"
                e is uniffi.park_ffi.SourceFailure -> e.parkMessage()
                else -> e.userMessage()
            }
            val message = if (imported) "已导入工作台。$why" else why
            inbox.update(entry.key) { it.copy(state = message.take(180)) }
            throw UserProblem(message)
        } catch (_: LinkageError) {
            inbox.update(entry.key) { it.copy(state = "设备无法启动站点组件") }
            throw UserProblem("设备无法启动站点组件，可通过分享本地文件继续")
        }
    }

    private fun download(context: Context, entry: ParkEntry, job: JobControl, inbox: ParkInbox,
                         backend: () -> ParkBackend, translate: Boolean): Selection {
        val ref = requireNotNull(entry.ref)
        val selected = entry.selected.distinct()
        val keys = selected.map(ref::chapterKey)
        val lookup = Core.call("parkLookup", json("work" to ref.key))
        val existing = lookup.array("origins").objects()
        val staged = lookup.array("staged").objects()
        if ((existing + staged).any { it.optInt("archived") != 0 }) throw UserProblem("请先到空间恢复已归档的作品")
        val expected = staged.associate { it.getString("identity") to it.getInt("expected") }
        val known = existing.map { it.getString("identity") }.toSet()
        if (known.containsAll(keys)) return Selection(keys)
        job.progress(0, 0, 0, "核对章节目录")
        SourceRequest().use { call ->
            job.onStop { call.cancel() }
            try {
                job.check()
                val source = backend()
                val book = source.detail(ref, call)
                val chapters = book.chapters.filter { it.id in selected }
                val order = chapters.map { ref.chapterKey(it.id) }
                if (order.size != keys.size || order.toSet() != keys.toSet())
                    throw UserProblem("章节目录已变化，请重新选择")
                val transfer = if (translate) ParkTransfer(job, ref.key, book.title, order) else null
                transfer.use {
                    val pending = mutableListOf<File>()
                    for ((i, chapter) in chapters.withIndex()) {
                        job.check()
                        val identity = order[i]
                        val directory = File(context.filesDir, "park-pending/${ref.key}/$identity")
                        if (identity in known) {
                            if (directory.exists()) directory.deleteRecursively()
                            continue
                        }
                        val prefix = if (chapters.size > 1) "第 ${i + 1}/${chapters.size} 章 · " else ""
                        inbox.update(ref.key) { it.copy(state = prefix + "正在获取原页") }
                        var count = 0
                        source.chapter(ref, chapter.id, call) { pages ->
                            count = pages.size
                            if (count !in 1..MAX_PAGES) throw UserProblem("本章无可用页面或超过 2000 页")
                            if (identity in expected && count != expected[identity])
                                throw UserProblem("章节页数已变化，请核对后移除暂存条目再导入")
                            prepare(directory, count)
                            fetchPages(context, job, directory, pages, identity, chapter.title, prefix, transfer)
                        }
                        job.check()
                        if (count == 0) throw UserProblem("章节无可用页面")
                        if (transfer != null) {
                            pending.add(directory)
                            continue
                        }
                        val result = Core.process(json("action" to "parkImport", "work" to ref.key, "identity" to identity,
                            "kind" to "work", "count" to count, "title" to book.title, "chapter" to chapter.title), job)
                        job.check()
                        if (!result.has("sid")) throw UserProblem("章节尚未导入，请重试")
                        inbox.update(ref.key) { it.copy(sid = result.getInt("sid"), pid = result.getInt("pid"),
                            uid = result.getString("uid"), state = "已导入 ${i + 1}/${chapters.size} 章") }
                        directory.deleteRecursively()
                    }
                    val processed = transfer?.finish()
                    job.check()
                    if (processed?.has("sid") == true) pending.forEach { it.deleteRecursively() }
                    return Selection(keys, processed)
                }
            } finally {
                job.onStop(null)
            }
        }
    }

    private fun fetchPages(context: Context, job: JobControl, directory: File, pages: ParkPageSet,
                           identity: String, chapter: String, prefix: String, transfer: ParkTransfer?) {
        val buffer = ByteArray(128 * 1024)
        for (index in 0 until pages.size) {
            if (transfer == null) job.check() else transfer.check()
            val name = (index + 1).toString().padStart(6, '0')
            val image = File(directory, "pages/$name.img")
            val checksum = File(directory, "$name.sha256")
            val reused = valid(image, checksum, job, buffer)
            if (!reused) {
                if (transfer == null || index == 0) job.progress(index, pages.size, 0, prefix + "获取第 ${index + 1} 页")
                pages.read(index) { file -> save(context, file, image, checksum, job, buffer) }
            }
            if (transfer != null) transfer.saved(identity, chapter, index + 1, pages.size, prefix)
            else job.progress(index + 1, pages.size, 0, prefix + if (reused) "复用已下载页" else "已保存原页")
        }
    }

    private fun prepare(directory: File, size: Int) {
        val meta = File(directory, "count")
        if (directory.exists() && (!meta.isFile || meta.readText() != size.toString()))
            directory.deleteRecursively()
        val pages = File(directory, "pages")
        check(pages.isDirectory || pages.mkdirs())
        meta.writeText(size.toString())
    }

    private fun valid(image: File, stamp: File, job: JobControl, buffer: ByteArray): Boolean {
        if (!image.isFile || !stamp.isFile || image.length() !in 1L..MAX_BYTES) return false
        val digest = MessageDigest.getInstance("SHA-256")
        image.inputStream().use { stream ->
            while (true) {
                job.check()
                val got = stream.read(buffer)
                if (got <= 0) break
                digest.update(buffer, 0, got)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) } == stamp.readText()
    }

    private fun save(context: Context, file: File, image: File, stamp: File, job: JobControl, buffer: ByteArray) {
        if (file.length() !in 1L..MAX_BYTES) throw UserProblem("原页为空或超过 96 MiB")
        val part = File(stamp.parentFile, "current.part")
        val digest = MessageDigest.getInstance("SHA-256")
        try {
            val available = minOf(MAX_BYTES, Documents.importCapacity(context, requireNotNull(part.parentFile)))
            FileOutputStream(part).use { out ->
                file.inputStream().use { input ->
                    val copied = Documents.transfer(input, DigestOutputStream(out, digest), job, buffer, available)
                    if (copied != file.length()) throw UserProblem("页面下载不完整，请重试")
                }
                out.fd.sync()
            }
            val type = part.inputStream().use { stream ->
                val header = ByteArray(64)
                ParkFiles.type(header.copyOf(stream.read(header).coerceAtLeast(0)))
            }
            if (type == null || type == "pdf" || type == "cbz") throw UserProblem("站点未返回有效图片")
            val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(part.path, options)
            if (options.outWidth.toLong() * options.outHeight > 24_000_000)
                throw UserProblem("单页超过 2400 万像素，请分段处理")
            job.check()
            check(part.renameTo(image))
            stamp.writeText(digest.digest().joinToString("") { "%02x".format(it) })
        } finally { part.delete() }
    }
}
