package app.ccbuffet.mobile

import android.content.Context
import android.util.Base64
import com.chaquo.python.PyObject
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.security.Signature
import java.security.cert.CertificateFactory
import java.util.Locale
import java.net.URL

internal data class ResourceOffer(val envelope: JSONObject, val files: JSONArray, val revision: Int,
                                  val notes: String, val downloads: List<UpdateAsset>) {
    val bytes get() = downloads.sumOf { it.bytes }
}

/** Only replacements of named built-in data files are accepted. No new executable modules. */
internal object UpdateResources {
    private val hex = Regex("[a-f0-9]{64}")
    private const val MAX = 512L * 1024 * 1024
    private fun prefs(c: Context) = c.getSharedPreferences("resource-index", 0)
    private fun root(c: Context) = File(c.filesDir, "ccbuffet-data")
    private fun fail(): Nothing = throw UserProblem("资源清单签名或内容校验失败")
    private fun validate(c: Context, signed: JSONObject): JSONObject {
        fun bytes(key: String) = Base64.decode(signed.getString(key), Base64.DEFAULT)
        val payload = bytes("payload")
        val certificate = bytes("certificate")
        val fingerprint = MessageDigest.getInstance("SHA-256").digest(certificate)
            .joinToString("") { "%02x".format(Locale.ROOT, it) }
        if (fingerprint != PIN) fail()
        val cert = CertificateFactory.getInstance("X.509").generateCertificate(certificate.inputStream())
        val verifier = Signature.getInstance("SHA256withRSA")
        verifier.initVerify(cert.publicKey)
        verifier.update(payload)
        if (!verifier.verify(bytes("signature"))) fail()
        val data = JSONObject(String(payload, Charsets.UTF_8))
        if (data.getString("kind") != "ccbuffet-resources-v1" ||
            data.getString("package") != "app.ccbuffet.park" ||
            data.getLong("appCode") != BuildConfig.VERSION_CODE.toLong() ||
            data.getLong("revision") !in 1..Int.MAX_VALUE.toLong()) fail()
        val builtins = c.assets.open("runtime/manifest.json").use(::readIndex)
        val rows = data.getJSONArray("files")
        if (rows.length() > 16) fail()
        val seen = mutableSetOf<String>()
        var expanded = 0L
        for (i in 0 until rows.length()) {
            val f = rows.getJSONObject(i)
            val name = f.getString("name")
            val hash = f.getString("sha256")
            val meta = f.getJSONObject("meta")
            if (!builtins.has(name) || !seen.add(name) || !hex.matches(hash) ||
                f.getString("file") != "$hash.ccb" || f.getLong("bytes") !in 1..MAX ||
                meta.getLong("bytes") !in 1..MAX || !hex.matches(meta.getString("hash")) ||
                meta.getString("codec") !in listOf("weights", "xz", "copy")) fail()
            expanded += meta.getLong("bytes")
        }
        if (expanded > 3 * MAX) fail()
        return data
    }

    fun revision(c: Context): Int = prefs(c).let {
        if (it.getInt("appCode", 0) == BuildConfig.VERSION_CODE) it.getInt("revision", 0) else 0
    }

    fun find(c: Context, index: URL, envelope: JSONObject?): ResourceOffer? {
        if (envelope == null) return null
        val data = validate(c, envelope)
        val rev = data.getInt("revision")
        if (rev <= revision(c)) return null
        val rows = data.getJSONArray("files")
        val missing = rows.objects().mapNotNull { row ->
            val filename = row.getString("file")
            val size = row.getLong("bytes")
            val hash = row.getString("sha256")
            val file = File(root(c), filename)
            if (file.isFile && file.length() == size && AppUpdateFiles.sha256(file) == hash) null
            else UpdateAsset(URL(index, filename), size, hash)
        }.distinctBy { it.sha }
        return ResourceOffer(envelope, rows, rev, data.optString("notes").take(900), missing)
    }

    fun store(c: Context, asset: UpdateAsset, temp: File) {
        if (temp.length() != asset.bytes || AppUpdateFiles.sha256(temp) != asset.sha) fail()
        root(c).mkdirs()
        if (!temp.renameTo(File(root(c), asset.sha + ".ccb"))) throw UserProblem("无法保存更新资源")
    }

    fun restore(c: Context, module: PyObject) {
        val saved = prefs(c).getString("active", null) ?: return
        if (prefs(c).getInt("appCode", 0) != BuildConfig.VERSION_CODE) {
            // A new application code ships a full fresh base. Expire the old
            // overlay without reporting a false corruption warning.
            prefs(c).edit().clear().apply()
            prune(c, emptySet())
            return
        }
        try {
            val data = validate(c, JSONObject(saved))
            if (!module.callAttr("activate_resources", data.getJSONArray("files").toString()).toBoolean()) fail()
        } catch (_: Exception) {
            // initialize() has already mounted the built-ins. Do not break startup on bad cache.
            prefs(c).edit().clear().putBoolean("recovered", true).apply()
        }
    }

    fun recovered(c: Context) = prefs(c).getBoolean("recovered", false)

    @Synchronized fun activate(c: Context, offer: ResourceOffer?) {
        val data = offer?.let { validate(c, it.envelope) }
        val rows = data?.getJSONArray("files") ?: JSONArray()
        if (offer != null && (data?.getInt("revision") != offer.revision || offer.revision <= revision(c)))
            throw UserProblem("此资源修订已失效，请重新检查更新")
        if (Jobs.progress.value != null || !Core.changeResources(rows.toString()))
            throw UserProblem("请在当前任务结束后再应用资源")
        val p = prefs(c).edit().clear()
        if (offer != null) p.putInt("appCode", BuildConfig.VERSION_CODE).putInt("revision", offer.revision)
            .putString("active", offer.envelope.toString())
        // The caller is off the UI thread. Persist the new snapshot before
        // retiring any files required to start with the previous one.
        if (!p.commit()) throw UserProblem("资源已切换，未能保存更新记录，请检查剩余空间")
        val keep = rows.objects().map { it.getString("sha256") }.toSet()
        prune(c, keep)
    }

    private fun prune(c: Context, keep: Set<String>) {
        root(c).listFiles()?.filter { it.isFile && it.extension == "ccb" && hex.matches(it.nameWithoutExtension)
            && it.nameWithoutExtension !in keep }?.forEach { it.delete() }
        val unpacked = File(c.filesDir, "resources/updated")
        unpacked.listFiles()?.filter { it.isDirectory && hex.matches(it.name) && it.name !in keep }?.forEach { dir ->
            dir.listFiles()?.filter { it.isFile }?.forEach { it.delete() }
            dir.delete()
        }
    }
}
