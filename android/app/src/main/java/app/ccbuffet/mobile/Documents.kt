package app.ccbuffet.mobile

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.os.StatFs
import android.os.storage.StorageManager
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.OpenableColumns
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.util.UUID
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import java.nio.ByteBuffer

/** Read only user-selected URIs and work on private immutable copies. */
object Documents {
    internal fun safeName(raw: String): String {
        val value = raw.replace(Regex("""[\\/:*?"<>|\p{Cntrl}]"""), "_").trim(' ', '.')
        if (value.isBlank()) return "未命名"
        if (value.toByteArray().size < 205) return value
        return value.take(45) + "-" + value.hashCode().toUInt().toString(16) +
            value.substringAfterLast('.', "").takeIf { it.length in 1..10 }?.let { ".$it" }.orEmpty()
    }

    internal fun displayName(resolver: ContentResolver, uri: Uri): String {
        val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
        return safeName(name ?: uri.lastPathSegment.orEmpty())
    }

    private fun unique(parent: File, name: String): File {
        val base = File(parent, name)
        var result = base
        var n = 2
        while (result.exists()) {
            val suffix = if (base.extension.isNotEmpty()) "." + base.extension else ""
            result = File(parent, base.nameWithoutExtension + " (" + n++ + ")" + suffix)
        }
        check(result.canonicalFile.parentFile == parent.canonicalFile)
        return result
    }

    internal fun transfer(input: InputStream, out: OutputStream, job: JobControl, buffer: ByteArray,
                         available: Long = Long.MAX_VALUE): Long {
        var copied = 0L
        while (true) {
            job.check()
            val length = input.read(buffer)
            if (length == -1) break
            if (copied + length > available) throw UserProblem("存储空间不足，已取消导入")
            out.write(buffer, 0, length)
            copied += length
        }
        return copied
    }

    /** Query once per import on the worker thread and leave space for the library transaction. */
    internal fun importCapacity(context: Context, folder: File): Long {
        val bytes = runCatching {
            val storage = requireNotNull(context.getSystemService(StorageManager::class.java))
            storage.getAllocatableBytes(storage.getUuidForPath(folder))
        }.getOrElse { StatFs(folder.absolutePath).availableBytes }
        return (bytes - 32L * 1024 * 1024).coerceAtLeast(0L)
    }

    private fun looksLikeDocument(input: InputStream): Boolean {
        val prefix = ByteArray(64)
        input.mark(prefix.size)
        var length = 0
        while (length < prefix.size) {
            val n = input.read(prefix, length, prefix.size - length)
            if (n <= 0) break
            length += n
        }
        input.reset()
        return Core.cacheHeader(prefix.copyOf(length))
    }

    private fun walk(
        resolver: ContentResolver, tree: Uri, recursive: Boolean, control: JobControl,
        file: (Uri, String, List<String>) -> Unit,
    ) {
        val queue = ArrayDeque<Pair<String, List<String>>>()
        val seen = HashSet<String>()
        val root = DocumentsContract.getTreeDocumentId(tree)
        queue.add(root to emptyList())
        seen.add(root)
        val columns = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE)
        while (queue.isNotEmpty()) {
            control.check()
            val (id, path) = queue.removeFirst()
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id)
            val items = resolver.query(children, columns, null, null, null)?.use { rows ->
                buildList<Triple<String, String, Boolean>> {
                    while (rows.moveToNext()) {
                        val child = rows.getString(0) ?: continue
                        val name = rows.getString(1) ?: continue
                        add(Triple(child, name, rows.getString(2) == Document.MIME_TYPE_DIR))
                    }
                }
            } ?: throw UserProblem("无法读取所选文件夹，请重新选择")
            if (items.any { it.second == ".ccbuffet-output" || it.second == ".moyi-output" } ||
                (items.any { it.second == "library.sqlite3" } && items.any { it.second == "cache" && it.third })) continue
            val folders = mutableSetOf<String>()
            for ((child, name, isDir) in items) {
                if (name.startsWith(".") || !seen.add(child)) continue
                if (isDir) {
                    if (!recursive) continue
                    val prefix = safeName(name)
                    var dir = prefix
                    var n = 2
                    while (!folders.add(dir)) dir = "$prefix (" + n++ + ")"
                    queue.add(child to path + dir)
                } else {
                    file(DocumentsContract.buildDocumentUriUsingTree(tree, child), safeName(name), path)
                }
            }
        }
    }

    fun importPack(context: Context, request: Request.Import, control: JobControl): JSONObject {
        val resolver = context.contentResolver
        val tree = request.tree
        val label = if (tree != null) {
            displayName(resolver, DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree)))
        } else request.uris.firstOrNull()?.let {
            displayName(resolver, it).substringBeforeLast('.') + if (request.uris.size > 1) " 等 ${request.uris.size} 张" else ""
        } ?: throw UserProblem("没有选中图片")
        val session = File(context.filesDir, "imports/${UUID.randomUUID()}")
        val folder = File(session, safeName(label))
        if (!folder.mkdirs()) throw UserProblem("无法建立图片包，请检查可用空间")
        val buffer = ByteArray(256 * 1024)
        val copies = mutableListOf<File>()
        var count = 0
        var imported = false
        try {
            var remaining = importCapacity(context, folder)
            fun copy(uri: Uri, name: String, dirs: List<String>) {
                control.check()
                val suffix = if ('.' in name) "." + name.substringAfterLast('.').lowercase() else ""
                if (suffix !in Core.extensions) return
                if (uri.scheme != ContentResolver.SCHEME_CONTENT) throw UserProblem("请选择系统文件提供的图片")
                val parent = dirs.fold(folder) { dir, part -> File(dir, part) }
                if (!parent.isDirectory && !parent.mkdirs()) throw UserProblem("无法创建子目录")
                val target = unique(parent, name)
                control.progress(count, request.uris.size, 0, "正在导入 · $name")
                val stream = resolver.openInputStream(uri) ?: throw UserProblem("无法读取选中的图片")
                stream.buffered().use { input ->
                    if (suffix in Core.cacheSuffixes && !looksLikeDocument(input)) return
                    remaining -= target.outputStream().use { output -> transfer(input, output, control, buffer, remaining) }
                }
                copies.add(target)
                count++
            }
            if (tree != null) walk(resolver, tree, request.recursive, control, ::copy)
            else request.uris.distinct().forEach { copy(it, displayName(resolver, it), emptyList()) }
            control.check()
            if (count == 0) throw UserProblem("未找到支持的图片或 PDF")
            // A mixed import can commit one book before the next file fails.
            // Never discard an import directory after handing it to the store.
            imported = true
            val args = json("folder" to folder.canonicalPath, "sid" to request.sid)
            val result = try {
                Core.call("import", args)
            } finally {
                // Drop only new, rejected copies. A failed DB lookup must preserve everything.
                runCatching {
                    val retained = Core.call("importedFiles", args).getJSONArray("files").strings().toSet()
                    for (file in copies) {
                        if (file.relativeTo(folder).invariantSeparatorsPath !in retained &&
                            file.canonicalFile == file) file.delete()
                    }
                    session.walkBottomUp().filter { it.isDirectory }.forEach { it.delete() }
                }
            }
            val pages = result.getJSONArray("ids").length()
            result.put("message", "已导入 ${result.array("packs").length()} 包 · $pages 页")
            if (request.run) {
                val done = Core.process(json("ids" to result.getJSONArray("ids"), "action" to "auto"), control)
                result.put("message", done.getString("message"))
                for (msg in done.array("warnings").strings()) result.array("warnings").put(msg)
            }
            return result
        } finally {
            // Clean only the unique, uncommitted staging area created by this call.
            if (!imported && session.canonicalFile.parentFile == File(context.filesDir, "imports").canonicalFile) {
                session.deleteRecursively()
            }
        }
    }

    fun export(context: Context, request: Request.Export, control: JobControl): JSONObject {
        if (request.pdf) {
            val response = Core.process(json("action" to "pdf", "ids" to request.ids,
                "keepOriginal" to request.keepOriginal), control)
            if (!response.has("path")) return response
            val temp = File(response.getString("path")).canonicalFile
            check(temp == File(context.filesDir, "pdf-transfer/output.pdf").canonicalFile)
            try {
                control.check()
                val sink = context.contentResolver.openOutputStream(request.uri, "wt")
                    ?: throw UserProblem("无法写入所选位置")
                sink.use { output ->
                    temp.inputStream().use { input -> transfer(input, output, control, ByteArray(256 * 1024)) }
                }
                return json("message" to "已导出 ${response.getInt("count")} 页 PDF")
            } finally { temp.delete() }
        }
        val manifest = request.loose?.let { Core.call("looseOutputs", it) }
            ?: Core.call("outputs", json("ids" to request.ids))
        val files = manifest.getJSONArray("outputs").objects()
        val buffer = ByteArray(256 * 1024)
        val sink = context.contentResolver.openOutputStream(request.uri, "wt")
            ?: throw UserProblem("无法写入所选位置")
        sink.buffered().use { output ->
            if (request.zip) {
                ZipOutputStream(output).use { zip ->
                    zip.setLevel(0)
                    for ((i, item) in files.withIndex()) {
                        control.progress(i, files.size, 0, "正在导出 · ${i + 1} / ${files.size}")
                        zip.putNextEntry(ZipEntry(item.getString("rel")))
                        File(item.getString("path")).inputStream().use { transfer(it, zip, control, buffer) }
                        zip.closeEntry()
                    }
                }
            } else {
                require(files.size == 1)
                File(files.single().getString("path")).inputStream().use { transfer(it, output, control, buffer) }
            }
        }
        return json("message" to "已导出 ${files.size} 个文件")
    }

    /** Only the user-selected read grant is used. Never pass the original URI to Python. */
    fun importRevision(context: Context, uri: Uri, target: JSONObject) {
        if (uri.scheme != ContentResolver.SCHEME_CONTENT) throw UserProblem("无效的文件来源")
        val folder = context.cacheDir
        // The disposable copy and the final output can coexist until the library commit.
        val capacity = importCapacity(context, folder) / 2
        val file = File.createTempFile("cc-edit-", ".part", folder)
        try {
            val stream = context.contentResolver.openInputStream(uri) ?: throw UserProblem("无法读取所选图片")
            stream.use { input ->
                file.outputStream().buffered().use { out ->
                    transfer(input, out, JobControl("导入修订图") {}, ByteArray(128 * 1024), capacity)
                }
            }
            Core.call("importEdition", target.copyJson().put("temp", file.name))
        } finally {
            file.delete()
        }
    }

    fun importEnv(context: Context, uri: Uri): JSONObject {
        val out = ByteArrayOutputStream()
        val stream = context.contentResolver.openInputStream(uri) ?: throw UserProblem("无法读取配置文件")
        stream.use { input ->
            val buffer = ByteArray(4096)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                if (out.size() + n > 256 * 1024) throw UserProblem("请选择小于 256 KB 的 .env 文件")
                out.write(buffer, 0, n)
            }
        }
        val text = try {
            Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(out.toByteArray())).toString()
        } catch (_: java.nio.charset.CharacterCodingException) {
            throw UserProblem("请选择 UTF-8 编码的 .env 文件")
        }
        return Core.call("env", json("text" to text))
    }
}
