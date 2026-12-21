package app.ccbuffet.mobile

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import java.io.DataInput
import java.io.DataInputStream
import java.io.EOFException
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.io.RandomAccessFile
import java.nio.file.Files
import java.nio.file.StandardOpenOption
import java.security.DigestOutputStream
import java.security.MessageDigest
import java.util.Locale
import java.util.zip.Inflater
import java.util.zip.InflaterInputStream
import java.util.zip.ZipException

/** Blocking operations on private files. Always verify the reconstructed APK before installation. */
internal object AppUpdateFiles {
    private const val PACKAGE = "app.ccbuffet.park"
    // android/release-certificate.sha256. Never accept a new trust anchor from the download.
    private const val CERTIFICATE = "8cd62b3fb5dce5ecf6e4d03bf23a96e17b3f74bf09a05f73728ddb085bcd9bda"
    private const val MAX_BYTES = 512L * 1024 * 1024
    private const val MAX_RECORDS = 65_536
    private const val BUFFER = 128 * 1024
    private val magic = "CCBDLT01".toByteArray(Charsets.US_ASCII)

    private fun digest() = MessageDigest.getInstance("SHA-256")
    private fun ByteArray.hex() = joinToString("") { "%02x".format(Locale.ROOT, it) }

    private fun hash(input: RandomAccessFile): ByteArray {
        val sha = digest()
        val buffer = ByteArray(BUFFER)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            sha.update(buffer, 0, count)
        }
        return sha.digest()
    }

    fun sha256(file: File): String = RandomAccessFile(file, "r").use { hash(it).hex() }

    private fun invalid(): Nothing = throw UserProblem("更新补丁格式或长度异常，请重新下载")

    /** CCBDLT01, two raw SHA-256 digests and a signed big-endian target size, then one zlib stream. */
    fun applyPatch(base: File, patch: File, target: File, onProgress: (Long, Long) -> Unit = { _, _ -> }) {
        if (!base.isFile || base.length() !in 1L..MAX_BYTES) throw UserProblem("无法读取已安装的原版 APK")
        if (!patch.isFile || patch.length() !in 81L..MAX_BYTES) invalid()
        var created = false
        try {
            DataInputStream(patch.inputStream()).use { input ->
                if (!ByteArray(magic.size).also { input.readFully(it) }.contentEquals(magic)) invalid()
                val oldHash = ByteArray(32).also { input.readFully(it) }
                val newHash = ByteArray(32).also { input.readFully(it) }
                val size = input.readLong()
                if (size !in 1L..MAX_BYTES) invalid()
                onProgress(0L, size)
                RandomAccessFile(base, "r").use { original ->
                    if (!hash(original).contentEquals(oldHash))
                        throw UserProblem("补丁与已安装的版本不匹配，请使用完整更新包")
                    val sha = digest()
                    // CREATE_NEW also rejects existing files and symbolic links. Only remove our own file.
                    val out = Files.newOutputStream(target.toPath(), StandardOpenOption.CREATE_NEW)
                    created = true
                    DigestOutputStream(out.buffered(BUFFER), sha).use { output ->
                        val inflater = Inflater()
                        try {
                            val inflated = InflaterInputStream(input, inflater, BUFFER)
                            val records = DataInputStream(inflated.buffered())
                            restore(records, original, output, size, onProgress)
                            // Reject an unfinished checksum, extra records, padding and concatenated streams.
                            if (records.read() != -1 || !inflater.finished() || inflater.remaining != 0 ||
                                input.read() != -1) invalid()
                        } finally {
                            inflater.end()
                        }
                    }
                    if (target.length() != size || !sha.digest().contentEquals(newHash))
                        throw UserProblem("还原的安装包校验失败，请重新下载")
                    onProgress(size, size)
                }
            }
        } catch (error: Throwable) {
            if (created) {
                try {
                    Files.deleteIfExists(target.toPath())
                } catch (cleanup: IOException) {
                    error.addSuppressed(cleanup)
                }
            }
            if (error is EOFException || error is ZipException) invalid()
            throw error
        }
    }

    private fun restore(input: DataInputStream, base: RandomAccessFile, output: OutputStream, size: Long,
                        onProgress: (Long, Long) -> Unit) {
        val buffer = ByteArray(BUFFER)
        val baseSize = base.length()
        var written = 0L
        var records = 0
        while (true) {
            val opcode = input.readUnsignedByte()
            if (opcode == 0) break
            if (++records > MAX_RECORDS || opcode !in 1..2) invalid()
            val offset = if (opcode == 1) input.readLong() else 0L
            var left = input.readInt()
            if (left <= 0 || left > size - written) invalid()
            val source: DataInput = if (opcode == 1) {
                // Validate by subtraction so a crafted offset cannot wrap past the end of the base.
                if (offset < 0 || offset > baseSize - left) invalid()
                base.seek(offset)
                base
            } else input
            while (left > 0) {
                val count = minOf(buffer.size, left)
                source.readFully(buffer, 0, count)
                output.write(buffer, 0, count)
                written += count
                left -= count
                if (written < size) onProgress(written, size)
            }
        }
        if (written != size) invalid()
    }

    @Suppress("DEPRECATION") // Android 8 has only GET_SIGNATURES and the 32-bit versionCode.
    fun verify(context: Context, file: File, expectedCode: Int? = null, expectedSha256: String? = null): Int {
        if (!file.isFile || file.length() !in 1L..MAX_BYTES) throw UserProblem("安装包为空或超过 512 MiB")
        if (expectedSha256 != null && !sha256(file).equals(expectedSha256, ignoreCase = true))
            throw UserProblem("安装包校验失败，请重新下载")

        val flags = if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES
            else PackageManager.GET_SIGNATURES
        val info = context.packageManager.getPackageArchiveInfo(file.absolutePath, flags)
            ?: throw UserProblem("系统无法解析或验证安装包，请检查文件是否完整")
        if (info.packageName != PACKAGE) throw UserProblem("此安装包不属于 ccbuffet")
        val signer = if (Build.VERSION.SDK_INT >= 28) info.signingInfo?.apkContentsSigners?.singleOrNull()
            else info.signatures?.singleOrNull()
        if (signer == null || digest().digest(signer.toByteArray()).hex() != CERTIFICATE)
            throw UserProblem("安装包签名与 ccbuffet 正式版不一致")
        val code = if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()
        if (code <= BuildConfig.VERSION_CODE) throw UserProblem("请选择高于当前版本的安装包")
        if (code > Int.MAX_VALUE || (expectedCode != null && code != expectedCode.toLong()))
            throw UserProblem("安装包版本与更新清单不一致")
        return code.toInt()
    }
}
