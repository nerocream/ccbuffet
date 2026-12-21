package app.ccbuffet.mobile

import android.content.Context
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.edit
import kotlin.math.roundToInt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

internal val readingModes = listOf("上下滚动", "从左到右", "从右到左")

internal data class ReaderOptions(
    val mode: Int, val preload: Int, val awake: Boolean, val volume: Boolean,
    val crop: Boolean, val gap: Boolean, val concurrency: Int, val prime: Boolean,
) {
    companion object {
        fun load(context: Context, legacyBook: String? = null): ReaderOptions {
            val prefs = context.getSharedPreferences("park-reader", 0)
            // A deliberate selection always wins over all legacy per-work overrides.
            val legacy = if (prefs.contains("mode")) null else {
                legacyBook?.takeIf { prefs.contains(it) }?.let { prefs.getInt(it, 1) }
                    ?: prefs.all.filterKeys { it.length == 64 }.values.filterIsInstance<Int>()
                        .filter { it in 0..2 }.distinct().singleOrNull()
            }
            val mode = prefs.getInt("mode", legacy ?: 1).coerceIn(0, 2)
            if (!prefs.contains("mode") && legacy != null) prefs.edit { putInt("mode", mode) }
            return ReaderOptions(mode, prefs.getInt("preload", 4).coerceIn(0, 10),
                prefs.getBoolean("awake", false), prefs.getBoolean("volume", false),
                prefs.getBoolean("crop", false), prefs.getBoolean("gap", false),
                prefs.getInt("concurrency", 6).coerceIn(2, 12), prefs.getBoolean("prime", false))
        }
    }

    fun save(context: Context) {
        context.getSharedPreferences("park-reader", 0).edit {
            putInt("mode", mode)
            putInt("preload", preload)
            putBoolean("awake", awake)
            putBoolean("volume", volume)
            putBoolean("crop", crop)
            putBoolean("gap", gap)
            putInt("concurrency", concurrency)
            putBoolean("prime", prime)
        }
    }
}

@Composable internal fun ReaderSettingsDialog(
    current: ReaderOptions? = null, changed: (ReaderOptions) -> Unit = {}, close: () -> Unit,
) {
    val context = LocalContext.current
    var baseline by remember { mutableStateOf(current ?: ReaderOptions.load(context)) }
    var value by remember { mutableStateOf(baseline) }
    var savedOnce by remember { mutableStateOf(false) }
    val saved = savedOnce && value == baseline
    val scope = rememberCoroutineScope()
    var saving by remember { mutableStateOf(false) }
    var failure by remember { mutableStateOf(false) }
    AlertDialog(onDismissRequest = { if (!saving) close() }, title = { ParkHeading("漫画阅读器") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("阅读方式", style = MaterialTheme.typography.titleSmall)
            Segments(readingModes, value.mode, Modifier.fillMaxWidth()) { value = value.copy(mode = it) }
            ParkHint("所有在线作品和本地漫画共用，页码按章节分别保存。", lines = 3)
            HorizontalDivider(color = colors.outlineVariant)
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("在线预加载", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                Text(if (value.preload == 0) "关闭" else "${value.preload} 页", color = accent)
            }
            Slider(value.preload.toFloat(), { value = value.copy(preload = it.roundToInt()) },
                valueRange = 0f..10f, steps = 9)
            ParkHint("当前页显示后再加载后续图片，会消耗流量。调到 0 可关闭预读。", lines = 4)
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("单站图片并发上限", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                Text(value.concurrency.toString(), color = accent)
            }
            Slider(value.concurrency.toFloat(), { value = value.copy(concurrency = it.roundToInt()) },
                valueRange = 2f..12f, steps = 9)
            ParkHint("默认 6。与封面、在线阅读和站点下载共用，网络不稳时可以调低。", lines = 4)
            Option("打开详情时预载首图", value.prime && value.preload > 0,
                "提前读取起始页或上次读到的那一页，可能消耗流量和站点额度。预加载为 0 时停用。",
                enabled = value.preload > 0) { value = value.copy(prime = it) }
            if (failure) Text("并发设置保存失败，请重试。", color = colors.error)
            Option("阅读时保持屏幕常亮", value.awake) { value = value.copy(awake = it) }
            Option("音量键翻页", value.volume, "音量下键前进，上键后退") { value = value.copy(volume = it) }
            Option("在线阅读裁切白边", value.crop, "仅改变显示，导入仍保留原图") { value = value.copy(crop = it) }
            Option("滚动阅读时留出页间距", value.gap) { value = value.copy(gap = it) }
        }
    }, confirmButton = {
        TextButton(enabled = !saving && !saved, onClick = {
            val chosen = value
            saving = true
            failure = false
            scope.launch {
                try {
                    if (chosen.concurrency != baseline.concurrency) withContext(Dispatchers.IO) {
                        ParkSources.setImageConcurrency(chosen.concurrency)
                    }
                    chosen.save(context)
                    baseline = chosen
                    savedOnce = true
                    changed(chosen)
                } catch (e: CancellationException) { throw e }
                catch (_: Exception) { failure = true }
                finally { saving = false }
            }
        }) { Text(if (saving) "保存中…" else if (saved) "已保存" else "保存") }
    }, dismissButton = { TextButton(enabled = !saving, onClick = close) {
        Text(if (value == baseline) "关闭" else "取消")
    } })
}
