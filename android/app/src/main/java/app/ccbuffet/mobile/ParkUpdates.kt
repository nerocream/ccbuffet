package app.ccbuffet.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.CancellationException
import org.json.JSONObject
import uniffi.park_ffi.RecoveryBrowser
import uniffi.park_ffi.SourceFailure
import uniffi.park_ffi.Request as SourceRequest

internal const val PARK_CORE_VERSION = "0.17.2"
private const val REPOSITORY = "https://raw.githubusercontent.com/twobirdsfly/Hentai-Park/"

internal data class ParkChange(
    val site: Site, val from: String, val version: String, val minimum: String, val url: String, val hash: String,
) {
    val compatible get() = versionCode(minimum) in 0..versionCode(PARK_CORE_VERSION)

    companion object {
        private fun versionCode(value: String): Long {
            val parts = value.split(".")
            if (parts.size != 3) return -1
            var result = 0L
            for (item in parts) {
                val n = item.toLongOrNull()?.takeIf { it in 0L..99999L } ?: return -1
                result = result * 100000 + n
            }
            return result
        }
        fun parse(row: JSONObject): ParkChange? {
            val old = row.optJSONObject("existing") ?: return null
            val entry = row.optJSONObject("entry") ?: return null
            val site = Site.named(old.clean("key")) ?: return null
            if (old.clean("origin") !in setOf("builtin", "official") || entry.clean("key") != site.key) return null
            val url = entry.clean("url")
            val digest = entry.clean("sha256").lowercase()
            if (!url.startsWith(REPOSITORY) || !Regex("[0-9a-fA-F]{40}/assets/sources/" + site.key + "\\.js")
                    .matches(url.removePrefix(REPOSITORY)) || !Regex("[0-9a-f]{64}").matches(digest)) return null
            val version = entry.clean("version")
            if (versionCode(version) <= versionCode(old.clean("version"))) return null
            return ParkChange(site, old.clean("version"), version, entry.clean("minAppVersion"), url, digest)
        }
    }
}

internal data class ParkCatalog(
    val changes: List<ParkChange>,
    val incomplete: Boolean = false,
    val installed: List<Site> = emptyList(),
    val problems: List<String> = emptyList(),
)

/** An empty confirmation reads only official indexes. Never retain native offers across UI events. */
internal fun ParkSources.officialUpdates(
    request: SourceRequest, confirmed: List<ParkChange> = emptyList(), allowed: (Site) -> Boolean = { true },
): ParkCatalog {
    val changes = mutableListOf<ParkChange>()
    val installed = mutableListOf<Site>()
    val problems = mutableListOf<String>()
    val pending = confirmed.associateBy { it.site }.toMutableMap()
    service.checkPluginUpdates(request).use { result ->
        val handles = result.items()
        try {
            for (handle in handles) {
                val change = ParkChange.parse(JSONObject(handle.description())) ?: continue
                val site = change.site
                if (!allowed(site)) continue
                if (pending[site] != change) {
                    changes.add(change)
                    continue
                }
                pending.remove(site)
                try {
                    if (!change.compatible) throw UserProblem("此版本需要更新站点组件")
                    service.previewPluginChange(handle, PARK_CORE_VERSION, request).use { offer ->
                        val info = JSONObject(offer.description())
                        val manifest = info.getJSONObject("manifest")
                        if (info.clean("origin") != "official" || info.clean("url") != change.url ||
                            !info.clean("sha256").equals(change.hash, true) || manifest.clean("key") != site.key ||
                            manifest.clean("type") != "comic" || manifest.clean("version") != change.version ||
                            manifest.clean("minAppVersion") != change.minimum ||
                            manifest.optJSONObject("capabilities")?.optBoolean("chapter") != true)
                            throw UserProblem("插件与已确认的版本或类型不符")
                        if (!allowed(site)) throw UserProblem("站点已停用或正在使用，请稍后重试")
                        service.confirmPlugin(offer, object : RecoveryBrowser {
                            // There is no WebView profile in the native-only edition.
                            override fun setCookie(source: String, url: String, header: String) = false
                            override fun flush() = true
                        }, request)
                        installed.add(site)
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: SourceFailure.Cancelled) {
                    throw e
                } catch (e: Exception) {
                    changes.add(change)
                    problems.add("${site.title} · ${e.parkMessage()}")
                }
            }
        } finally { handles.forEach { it.close() } }
        for (site in pending.keys) {
            problems.add(site.title + if (allowed(site)) " · 无法核对已确认的版本，请重新检查"
                else " · 已停用或正在使用，请稍后重试")
        }
        return ParkCatalog(changes, result.incomplete(), installed, problems)
    }
}

@Composable internal fun ParkUpdates(vm: Workbench, model: ParkModel, close: () -> Unit) {
    val session: ParkUpdateSession = viewModel()
    LaunchedEffect(session) { session.later() }
    var selected by remember { mutableStateOf<ParkChange?>(null) }
    val preview = selected?.takeIf { it in session.changes && it.site in model.enabled }
    val idle = session.canUpdate(vm, model)
    AlertDialog(onDismissRequest = { if (!session.installing) close() },
        title = { ParkHeading(if (preview == null) "官方插件更新" else "确认更新 ${preview.site.title}？") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (preview == null) {
                    Option("启动时检查插件更新", session.enabled,
                        "只读取 Hentai-Park 官方清单，不上传作品或账号。确认后才下载已启用站点的新版插件。",
                        enabled = !session.installing, change = session::setAutomatic)
                }
                if (session.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                Text(when {
                    session.busy -> session.status
                    model.enabled.isEmpty() -> "请先在站点管理启用要使用的站点。"
                    !idle -> "请在任务完成、退出阅读或登录后再更新。"
                    else -> session.status
                }, style = MaterialTheme.typography.bodyMedium)
                if (!session.busy && preview != null) {
                    Text("${preview.from} → ${preview.version}")
                    ParkPluginSource(preview)
                    ParkHint("插件会运行站点脚本，并使用这个站点的登录会话。仅在信任此来源时安装。", lines = 4)
                } else if (!session.busy) {
                    for (change in session.changes.filter { it.site in model.enabled }) {
                        TextButton(onClick = { selected = change }, enabled = change.compatible) {
                            Text(change.site.title + "  " + change.from + " → " + change.version +
                                if (!change.compatible) "（需核心 ${change.minimum}）" else "")
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !session.busy && idle && model.enabled.isNotEmpty(), onClick = {
                if (preview == null) session.check(vm, model)
                else {
                    selected = null
                    session.install(vm, model, listOf(preview), automatic = false)
                }
            }) { Text(if (preview == null) "检查更新" else "确认安装") }
        },
        dismissButton = {
            TextButton(onClick = { if (preview != null) selected = null else close() }, enabled = !session.installing) {
                Text(if (preview == null) "关闭" else "返回")
            }
        })
}

@Composable internal fun ParkPluginSource(change: ParkChange) {
    Text("来源  twobirdsfly/Hentai-Park\n提交  ${change.url.removePrefix(REPOSITORY).take(12)}\nSHA-256  ${change.hash}",
        style = MaterialTheme.typography.bodySmall)
}
