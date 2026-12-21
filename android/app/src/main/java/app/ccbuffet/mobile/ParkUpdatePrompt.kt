package app.ccbuffet.mobile

import android.app.Application
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.edit
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull

// Hentai-Park shares one staging area across plugins. Serialize both entry points,
// including a second activity, and always check the live registry under this lock.
private val pluginGate = Mutex()

internal class ParkUpdateSession(
    app: Application,
    private val fetch: suspend (List<ParkChange>, (Site) -> Boolean) -> ParkCatalog,
) : AndroidViewModel(app) {
    constructor(app: Application) : this(app, { confirmed, allowed ->
        parkCall(app) { backend, request -> (backend as ParkSources).officialUpdates(request, confirmed, allowed) }
    })

    private val prefs = app.getSharedPreferences("park-ui", 0)
    private var started = false
    private var dismissed = false
    private var startupCheck: Job? = null
    var enabled by mutableStateOf(prefs.getBoolean("autoPluginUpdates", true))
        private set
    var announcing by mutableStateOf(false)
        private set
    var changes by mutableStateOf(emptyList<ParkChange>())
        private set
    var status by mutableStateOf("可随时手动检查。")
        private set
    var checking by mutableStateOf(false)
        private set
    var installing by mutableStateOf(false)
        private set
    val busy get() = checking || installing

    fun setAutomatic(value: Boolean) {
        enabled = value
        prefs.edit { putBoolean("autoPluginUpdates", value) }
        if (!value) {
            later()
            startupCheck?.cancel()
        }
    }

    // This dismissal lives only in the activity's ViewModel, including through rotation.
    fun later() {
        started = true
        dismissed = true
        announcing = false
    }

    fun canUpdate(vm: Workbench, model: ParkModel) =
        !vm.busy && Jobs.progress.value == null && vm.localReading == null &&
            model.chapter == null && model.target == null && model.browser == null &&
            model.accountSite == null && !model.loginBusy

    fun startup(vm: Workbench, model: ParkModel) {
        if (started || !enabled) return
        check(vm, model, automatic = true)
    }

    fun check(vm: Workbench, model: ParkModel, automatic: Boolean = false) {
        if (busy || model.enabled.isEmpty() || !canUpdate(vm, model)) return
        if (automatic) {
            if (started || !enabled) return
            started = true
        } else later()
        checking = true
        status = "正在读取官方清单…"
        val job = viewModelScope.launch {
            try {
                suspend fun read() = pluginGate.withLock {
                    fetch(emptyList()) { it in model.enabled }
                }
                val data = if (automatic) withTimeoutOrNull(35_000L) { read() } else read()
                changes = data?.changes.orEmpty().filter { it.site in model.enabled }.distinctBy { it.site }
                status = when {
                    data == null -> "检查超时，请稍后重试。"
                    data.incomplete -> "部分清单无法读取，稍后可以再检查。"
                    changes.isEmpty() -> "没有可用的新版漫画插件。"
                    else -> "选择一个插件查看版本和来源。"
                }
                announcing = automatic && enabled && !dismissed && changes.any { it.compatible }
            } catch (e: CancellationException) {
                status = "已停止检查。"
                throw e
            } catch (e: Exception) {
                changes = emptyList()
                status = e.parkMessage()
            } finally {
                checking = false
            }
        }
        if (automatic) startupCheck = job
    }

    fun install(vm: Workbench, model: ParkModel, selected: List<ParkChange>, automatic: Boolean) {
        if (busy || selected.isEmpty() || !canUpdate(vm, model)) return
        if (automatic && (!announcing || !enabled)) return
        val confirmed = selected.distinctBy { it.site }
        if (confirmed.any { it !in changes || !it.compatible || it.site !in model.enabled }) return
        installing = true
        status = "正在核对版本、下载并校验插件…"
        viewModelScope.launch {
            try {
                val data = pluginGate.withLock {
                    fetch(confirmed) { site -> site in model.enabled && canUpdate(vm, model) }
                }
                changes = data.changes.filter { it.site in model.enabled && it.site !in data.installed }
                if (data.installed.isNotEmpty()) {
                    val draft = model.input
                    val scope = model.scope
                    model.invalidateSites()
                    model.input = draft
                    model.scope = scope?.takeIf { it in model.enabled }
                }
                status = buildList {
                    if (data.installed.isNotEmpty()) add("已更新 " + data.installed.joinToString("、") { it.title })
                    addAll(data.problems)
                    if (data.incomplete) add("部分清单无法读取。")
                    if (isEmpty()) add("官方版本已变化，请重新检查后确认。")
                }.joinToString("\n")
                if (automatic) {
                    if (data.problems.isEmpty() && confirmed.all { it.site in data.installed }) vm.toast = status
                    else vm.alert = status
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                status = e.parkMessage()
                if (automatic) vm.alert = status
            } finally {
                installing = false
                later()
            }
        }
    }
}

@Composable internal fun ParkUpdatePrompt(
    vm: Workbench, model: ParkModel, allowed: Boolean, session: ParkUpdateSession = viewModel(),
) {
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val available = allowed && lifecycle.isAtLeast(Lifecycle.State.RESUMED) &&
        vm.screen == Screen.WORK && !vm.fullScreen && vm.overlay.isBlank() && session.canUpdate(vm, model)
    LaunchedEffect(session, available) {
        if (available) session.startup(vm, model)
    }
    if (!available || !session.announcing) return
    val rows = session.changes.filter { it.compatible && it.site in model.enabled }
    if (rows.isEmpty()) return
    var selected by remember(rows) { mutableStateOf(rows.toSet()) }
    var details by remember { mutableStateOf(false) }
    AlertDialog(onDismissRequest = { if (!session.installing) session.later() },
        title = { ParkHeading("发现 ${rows.size} 个站点插件更新") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                for (row in rows) {
                    Option(row.site.title, row in selected, "${row.from} → ${row.version}",
                        enabled = !session.installing) { checked ->
                        selected = if (checked) selected + row else selected - row
                    }
                    if (details) ParkPluginSource(row)
                }
                if (session.installing) {
                    LinearProgressIndicator(Modifier.fillMaxWidth())
                    Text(session.status)
                } else {
                    Text("只下载选中的 Hentai-Park 官方插件，校验后直接应用，无需安装 APK。插件会使用对应站点的登录会话。",
                        style = MaterialTheme.typography.bodyMedium)
                    TextButton(onClick = { details = !details }) {
                        Text(if (details) "收起来源" else "查看来源和校验值")
                    }
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !session.busy && selected.isNotEmpty(), onClick = {
                session.install(vm, model, rows.filter { it in selected }, automatic = true)
            }) {
                Text(if (session.installing) "更新中" else "下载并更新（${selected.size}）")
            }
        },
        dismissButton = {
            TextButton(enabled = !session.busy, onClick = session::later) { Text("稍后") }
        })
}
