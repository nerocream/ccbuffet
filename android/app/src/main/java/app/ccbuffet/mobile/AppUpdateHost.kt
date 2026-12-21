package app.ccbuffet.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState

@Composable internal fun AppUpdateHost(vm: Workbench, reading: Boolean, u: AppUpdater = vm.updates) {
    val context = LocalContext.current
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val foreground = lifecycle.isAtLeast(Lifecycle.State.STARTED)
    val initialized = vm.library != null
    LaunchedEffect(u, initialized, foreground) {
        if (initialized && foreground) u.check(automatic = true)
    }
    val idle = !vm.busy && !vm.dirty
    val canPrompt = idle && !reading && lifecycle.isAtLeast(Lifecycle.State.RESUMED) &&
        vm.screen == Screen.WORK && vm.stack.size == 1 && !vm.fullScreen &&
        vm.question == null && vm.alert.isEmpty() && vm.overlay.isEmpty()
    LaunchedEffect(u.announce, canPrompt) {
        if (u.announce && canPrompt) {
            u.open = true
            u.announce = false
        }
    }
    if (!u.open) return
    val update = u.offer
    val resources = u.resources
    val verified = u.ready
    var address by remember { mutableStateOf(u.address) }
    var auto by remember { mutableStateOf(u.auto) }
    var settings by remember(update, resources, verified) { mutableStateOf(update == null && resources == null && verified == null) }
    var restore by remember { mutableStateOf(false) }
    val title = when {
        restore -> "恢复内置资源？"
        verified != null -> "准备安装更新"
        resources != null -> "发现资源更新"
        update != null -> "发现新版本"
        else -> "应用更新"
    }
    AlertDialog(onDismissRequest = { if (restore) restore = false else u.later() },
        title = { Title(title, size = 19) }, text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                if (restore) {
                    SmallText("将切回当前安装包内的字库和模型。不会删除漫画、校对或设置。")
                    return@Column
                }
                SmallText("当前 ${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）" +
                    if (u.resourceRevision > 0) " · 资源 ${u.resourceRevision}" else "")
                if (verified == null && resources != null) {
                    val cached = resources.downloads.isEmpty()
                    val amount = if (cached) "无需下载" else updateSize(resources.bytes)
                    Title("资源 ${resources.revision} · $amount", size = 16)
                    if (resources.notes.isNotBlank()) Text(resources.notes)
                    SmallText(when {
                        resources.files.length() == 0 -> "此修订将切回应用内置资源，保留漫画和校对记录。"
                        cached -> "所需资源已在本机，校验后即可应用。"
                        else -> "只下载有变动的资源。校验通过后自动应用，无需安装 APK。"
                    })
                    if (!u.busy) Action(if (cached) "应用更新" else "下载并应用",
                        Modifier.fillMaxWidth(), main = true, enabled = idle) {
                        u.changeData()
                    }
                } else if (verified == null && update != null) {
                    Title("ccbuffet ${update.version}（${update.code}）", size = 16)
                    if (update.notes.isNotBlank()) Text(update.notes)
                    if (!u.busy) {
                        val patch = update.patch
                        if (patch != null) {
                            Action("下载增量更新 · ${updateSize(patch.bytes)}", Modifier.fillMaxWidth(), main = true) {
                                u.download(true)
                            }
                            TextButton({ u.download(false) }) { Text("下载完整包 · ${updateSize(update.full.bytes)}") }
                        } else Action("下载更新 · ${updateSize(update.full.bytes)}", Modifier.fillMaxWidth(), main = true) {
                            u.download(false)
                        }
                    }
                    SmallText("此版包含程序变更，校验通过后由系统安装。请勿卸载当前应用。")
                }
                if (u.status.isNotEmpty()) SmallText(u.status, color = accent)
                if (u.busy) {
                    if (u.fraction >= 0f) LinearProgressIndicator(progress = { u.fraction.coerceIn(0f, 1f) },
                        modifier = Modifier.fillMaxWidth()) else LinearProgressIndicator(Modifier.fillMaxWidth())
                    if (!u.applying) TextButton({ u.cancel() }) { Text("取消操作") }
                } else if (verified != null) {
                    if (!idle) SmallText("请先完成当前任务并保存编辑")
                    Action("安装更新", Modifier.fillMaxWidth(), main = true, enabled = idle) { u.install(context, vm.busy || vm.dirty) }
                    TextButton({ u.discard() }) { Text("删除已下载的安装包") }
                } else {
                    if (update != null || resources != null)
                        TextButton({ settings = !settings }) { Text(if (settings) "收起更新设置" else "更新设置") }
                    if (settings) {
                        if (UpdateResources.recovered(context)) SmallText("上次更新资源不可用，已自动使用内置资源")
                        Field(address, "更新清单地址", placeholder = "https://…/update.json") { address = it }
                        Option("进入应用时检查更新", auto, "有新版本时提醒，下载前先征求确认。") { auto = it }
                        if (BuildConfig.UPDATE_INDEX.isNotEmpty() && address.trim() != BuildConfig.UPDATE_INDEX)
                            TextButton({ address = BuildConfig.UPDATE_INDEX }, enabled = !u.busy) { Text("恢复默认地址") }
                        if (effectiveUpdateIndex(address).isBlank()) SmallText("请填写更新清单地址后再检查更新。")
                        else {
                            if (address.isBlank()) SmallText("地址留空将恢复默认更新地址。")
                            Action("保存并检查更新", Modifier.fillMaxWidth(), main = true) {
                                if (u.configure(address, auto)) u.check()
                            }
                        }
                        if (u.resourceRevision != 0)
                            TextButton({ restore = true }, enabled = idle) { Text("恢复内置资源") }
                    }
                }
            }
        }, confirmButton = {
            if (restore) TextButton({ restore = false; u.changeData(true) }, enabled = idle) { Text("恢复") }
            else if (settings && (address.trim() != u.address || auto != u.auto) && !u.busy)
                TextButton({ u.configure(address, auto) }) { Text("保存") }
        }, dismissButton = {
            TextButton({ if (restore) restore = false else u.later() }) {
                Text(when {
                    restore -> "取消"
                    u.busy -> "隐藏"
                    update != null || resources != null || verified != null -> "稍后"
                    else -> "关闭"
                })
            }
        })
}
