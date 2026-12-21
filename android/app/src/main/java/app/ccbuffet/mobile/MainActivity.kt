package app.ccbuffet.mobile

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.edit
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import org.json.JSONObject

class MainActivity : ComponentActivity() {
    internal var readerVolume: ((Int) -> Unit)? = null

    private val readingKeys = mutableSetOf<Int>()

    override fun onKeyDown(keyCode: Int, event: android.view.KeyEvent): Boolean {
        val turn = readerVolume
        val delta = when (keyCode) {
            android.view.KeyEvent.KEYCODE_VOLUME_DOWN -> 1
            android.view.KeyEvent.KEYCODE_VOLUME_UP -> -1
            else -> 0
        }
        if (turn != null && delta != 0) {
            readingKeys.add(keyCode)
            if (event.repeatCount == 0) turn(delta)
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onKeyUp(keyCode: Int, event: android.view.KeyEvent): Boolean =
        readingKeys.remove(keyCode) || super.onKeyUp(keyCode, event)

    private var pendingShare by mutableStateOf<Boolean?>(null)

    private fun receiveLaunch(intent: Intent) {
        if (intent.action == ParkShareActivity.PARK_INBOX) {
            pendingShare = intent.getBooleanExtra("saved", false)
            intent.action = Intent.ACTION_MAIN
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        receiveLaunch(intent)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        receiveLaunch(intent)
        setContent { MobileApp(pendingShare = pendingShare, consumed = { pendingShare = null }) }
    }
}

class Pickers(
    val images: () -> Unit, val folder: () -> Unit, val env: () -> Unit,
    val revision: (String) -> Unit, val save: (SaveTarget, String) -> Unit
)

@Composable private fun pickers(vm: Workbench): Pickers {
    val files = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) {
        vm.importFiles(null, it)
    }
    val folder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) {
        vm.importFiles(it, emptyList())
    }
    val env = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { vm.importEnv(it) }
    var revisionTarget by rememberSaveable { mutableStateOf<String?>(null) }
    val revision = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val pending = revisionTarget
        revisionTarget = null
        if (uri != null && pending != null) vm.confirmRevision(pending, uri)
    }
    val save = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        vm.exportTo(if (it.resultCode == android.app.Activity.RESULT_OK) it.data?.data else null)
    }
    return Pickers(
        images = { vm.overlay = ""; files.launch(arrayOf("*/*")) },
        folder = { vm.overlay = ""; folder.launch(null) },
        env = { env.launch(arrayOf("*/*")) },
        revision = { request ->
            revisionTarget = request
            try {
                revision.launch(arrayOf("image/png", "image/jpeg", "image/webp"))
            } catch (_: android.content.ActivityNotFoundException) {
                revisionTarget = null
                vm.alert = "未找到可用的系统文件选择器"
            }
        },
        save = { target, name ->
            vm.overlay = ""
            vm.saveTarget = target
            val mime = when {
                target.zip -> "application/zip"
                target.pdf -> "application/pdf"
                name.endsWith(".jpg", true) -> "image/jpeg"
                name.endsWith(".webp", true) -> "image/webp"
                else -> "image/png"
            }
            save.launch(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = mime
                putExtra(Intent.EXTRA_TITLE, name)
            })
        }
    )
}

@Composable fun MobileApp(vm: Workbench = viewModel(), pendingShare: Boolean? = null, consumed: () -> Unit = {}) {
    val context = LocalContext.current
    val pick = pickers(vm)
    val park: ParkModel = viewModel()
    val job by Jobs.progress.collectAsStateWithLifecycle()
    LaunchedEffect(pendingShare, vm.library != null) {
        if (pendingShare != null && vm.library != null) {
            val safe = park.chapter == null && !vm.busy && !vm.dirty && !vm.fullScreen && vm.question == null &&
                vm.stack.size == 1 && vm.overlay.isEmpty()
            if (safe) vm.home(Screen.INBOX)
            vm.toast = if (pendingShare) "已存入待汉化" else "待汉化中已有这项内容"
            consumed()
        }
    }
    val notify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(job != null) {
        if (job == null || Build.VERSION.SDK_INT < 33 ||
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
            return@LaunchedEffect
        val shown = context.getSharedPreferences("ui", 0)
        if (!shown.getBoolean("notify", false)) {
            shown.edit { putBoolean("notify", true) }
            notify.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    val snack = remember { SnackbarHostState() }
    LaunchedEffect(vm.toast) {
        if (vm.toast.isNotBlank()) {
            val message = vm.toast
            snack.showSnackbar(message, duration = SnackbarDuration.Short)
            if (vm.toast == message) vm.toast = ""
        }
    }
    BackHandler(vm.fullScreen || vm.screen != Screen.WORK || !vm.onShelf || vm.overlay.isNotEmpty()) { vm.back() }
    val inDiscovery = vm.screen == Screen.DISCOVER
    val reading = vm.screen == Screen.LOCAL_READER || (inDiscovery && park.chapter != null && park.book != null)
    val nested = inDiscovery && (park.target != null || park.browser != null)
    ParkTheme(vm.library?.isLight ?: false, immersive = reading) {
        AppUpdateHost(vm, reading)
        ParkUpdatePrompt(vm, park, !reading && !vm.updates.open && !vm.updates.announce &&
            !vm.updates.busy && !vm.busy && !vm.dirty && vm.question == null && vm.alert.isBlank() &&
            vm.library != null && vm.stack.size == 1 && !nested)
        BoxWithConstraints(Modifier.fillMaxSize().background(if (reading) Color.Black else colors.background)
            .then(if (reading) Modifier else Modifier.windowInsetsPadding(WindowInsets.safeDrawing))) {
            if (vm.library == null) {
                Column(Modifier.align(Alignment.Center).padding(28.dp),
                    horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(18.dp)) {
                    Logo(64)
                    Title("ccbuffet", size = 25)
                    if (vm.initialError.isEmpty()) {
                        CircularProgressIndicator(Modifier.size(26.dp), strokeWidth = 2.dp)
                        SmallText(if (job == null) "正在打开工作库" else "正在恢复任务")
                    } else {
                        SmallText(vm.initialError, color = colors.error)
                        Action("重新加载", icon = "refresh", main = true) { vm.initCore() }
                    }
                }
            } else {
                val rail = maxWidth >= 700.dp && maxWidth > maxHeight && vm.stack.size == 1 && !vm.fullScreen && !nested
                Row(Modifier.fillMaxSize()) {
                    if (rail) Tabs(vm, vertical = true)
                    Column(Modifier.weight(1f).fillMaxHeight()) {
                        Box(Modifier.weight(1f).fillMaxWidth()) {
                            when (vm.screen) {
                                Screen.WORK -> WorkScreen(vm, pick)
                                Screen.MY_COMICS -> MyComicsScreen(vm)
                                Screen.LOCAL_READER -> vm.localReading?.let { LocalChapterReader(vm, it) }
                                Screen.DISCOVER, Screen.INBOX -> ParkScreen(vm, park)
                                Screen.QUEUE -> QueueScreen(vm)
                                Screen.SPACES -> SpaceScreen(vm)
                                Screen.MEMORY -> MemoryScreen(vm)
                                Screen.REMOVE -> RemoveScreen(vm)
                                Screen.STORAGE -> StorageScreen(vm, pick)
                                Screen.BATCH -> BatchScreen(vm)
                                Screen.PROOF -> ProofScreen(vm)
                                Screen.COMPARE -> CompareScreen(vm)
                                Screen.SETTINGS -> SettingsScreen(vm)
                                Screen.TRANSLATION, Screen.LAYOUT, Screen.MODELS -> OptionsScreen(vm, pick)
                                Screen.USAGE -> UsageScreen(vm)
                                Screen.ABOUT, Screen.NOTICE -> AboutScreen(vm)
                            }
                        }
                        if (!vm.fullScreen && !reading) {
                            job?.let { JobPanel(it) }
                            if (!rail && !nested && vm.stack.size == 1) Tabs(vm)
                        }
                    }
                }
                if (vm.loading) LinearProgressIndicator(Modifier.fillMaxWidth().align(Alignment.TopCenter))
                if (vm.overlay.isNotEmpty()) Menus(vm, pick)
            }
            val reserve = when {
                reading -> 172.dp
                vm.screen == Screen.WORK && !vm.onShelf && !vm.fullScreen -> 166.dp
                vm.stack.size == 1 && !nested -> 76.dp
                else -> 20.dp
            }
            SnackbarHost(snack, Modifier.align(Alignment.BottomCenter).padding(bottom = reserve))
            if (vm.alert.isNotBlank()) {
                AlertDialog(onDismissRequest = { vm.alert = "" },
                    title = { Title("操作提示", size = 19) },
                    text = { Text(vm.alert, Modifier.verticalScroll(rememberScrollState()), lineHeight = 23.sp) },
                    confirmButton = { TextButton({ vm.alert = "" }) { Text("知道了") } })
            }
            vm.question?.let { q ->
                Confirm(q.title, q.text, q.yes, { vm.question = null }, q.danger) {
                    vm.question = null
                    q.confirm()
                }
            }
        }
    }
}

@Composable private fun Tabs(vm: Workbench, vertical: Boolean = false) {
    val destinations = listOf(Triple(Screen.WORK, "工作台", "work"),
        Triple(Screen.DISCOVER, "发现", "globe"), Triple(Screen.INBOX, "待汉化", "inbox"),
        Triple(Screen.SPACES, "空间", "library"), Triple(Screen.SETTINGS, "设置", "settings"))
    val tab: @Composable (Int, Modifier) -> Unit = { index, modifier ->
        val (screen, title, icon) = destinations[index]
        val active = vm.screen == screen
        val tone = if (active) accent else muted
        Column(modifier.clip(rounded)
            .clickable {
                if (!active) vm.home(screen)
                else if (screen == Screen.WORK && !vm.onShelf) vm.shelf()
            }.semantics { selected = active }
            .padding(vertical = if (vertical) 12.dp else 6.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Box(Modifier.size(54.dp, 30.dp).background(if (active) colors.primaryContainer else Color.Transparent,
                androidx.compose.foundation.shape.CircleShape), contentAlignment = Alignment.Center) {
                Glyph(icon, 21, if (active) colors.onPrimaryContainer else tone)
            }
            Text(title, color = tone, fontSize = 12.sp, fontWeight = if (active) FontWeight.Bold else FontWeight.Medium)
        }
    }
    if (vertical) {
        Column(Modifier.width(74.dp).fillMaxHeight().background(colors.surface)
            .verticalScroll(rememberScrollState()).padding(6.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterVertically)) {
            destinations.indices.forEach { tab(it, Modifier.fillMaxWidth()) }
        }
        VerticalDivider(color = colors.outlineVariant)
    } else {
        HorizontalDivider(color = colors.outlineVariant)
        Row(Modifier.fillMaxWidth().background(colors.surface).padding(horizontal = 10.dp, vertical = 4.dp)) {
            destinations.indices.forEach { tab(it, Modifier.weight(1f)) }
        }
    }
}

@Composable private fun JobPanel(job: Progress) {
    Column(Modifier.fillMaxWidth().background(colors.surface).padding(horizontal = 16.dp, vertical = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Title(when { job.cancelled -> "正在停止"; job.paused -> "已暂停"; else -> job.title } +
                    if (job.total > 0) "  ${job.pos} / ${job.total}" else "", size = 15)
                SmallText(if (job.cancelled) "等待当前步骤结束" else job.text.substringBefore(" · /data/"), lines = 2)
            }
            Tool(if (job.paused) "play" else "pause", if (job.paused) "继续" else "暂停", !job.cancelled, accent) {
                Jobs.control?.toggle(false)
            }
            Tool("stop", "停止任务", !job.cancelled, colors.error) { Jobs.control?.toggle(true) }
        }
        Spacer(Modifier.height(8.dp))
        if (job.total > 0) LinearProgressIndicator(progress = { (job.pos.toFloat() / job.total).coerceIn(0f, 1f) },
            modifier = Modifier.fillMaxWidth(), drawStopIndicator = {})
        else LinearProgressIndicator(Modifier.fillMaxWidth())
    }
}
