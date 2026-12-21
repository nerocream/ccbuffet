// Adapted from Hentai-Park clients/android/.../ChapterReader.kt (AGPL-3.0).
// Native chapter leases, image decoding, gesture math, taps, system bars and overlay
// presentation follow upstream. ccbuffet supplies chapter IDs, progress and imports.
package app.ccbuffet.mobile

import androidx.activity.compose.LocalActivity
import android.graphics.Bitmap
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import kotlinx.coroutines.*
import java.io.IOException
import kotlin.math.abs

@Composable internal fun ChapterReader(vm: Workbench, model: ParkModel, book: ParkBook, chapter: ParkChapter) {
    val part = remember(book, chapter) {
        ReadingPart(book.ref.chapterKey(chapter.id), book.title, chapter.title,
            book.chapters.indexOf(chapter), book.chapters.size, model.readPage(book, chapter),
            load = {
                val key = book.ref.chapterKey(chapter.id)
                val local = vm.lib.raw.array("parkOrigins").objects().firstOrNull {
                    it.optString("work") == book.ref.key && it.optString("identity") == key &&
                        it.optInt("archived") == 0
                }
                model.chapterPages(book, chapter, local)
            },
            save = { model.rememberPage(book, chapter, it) },
            turn = { model.chapter = book.chapters[it] }, back = { model.chapter = null },
            remote = OnlinePart(model, book, chapter))
    }
    ComicReader(vm, part)
}

@Composable internal fun ComicReader(vm: Workbench, part: ReadingPart) {
    val context = LocalContext.current
    var overlay by rememberSaveable { mutableStateOf(true) }
    var options by remember { mutableStateOf(ReaderOptions.load(context, part.remote?.book?.ref?.key)) }
    var dialog by remember { mutableStateOf(false) }
    var edition by rememberSaveable { mutableStateOf(part.remote == null) }
    if (dialog) ReaderSettingsDialog(options, { options = it }) { dialog = false }
    val view = androidx.compose.ui.platform.LocalView.current
    DisposableEffect(view, options.awake) {
        val previous = view.keepScreenOn
        if (options.awake) view.keepScreenOn = true
        onDispose { view.keepScreenOn = previous }
    }
    val activity = LocalActivity.current
    DisposableEffect(activity,overlay) {
        val bars=activity?.let{androidx.core.view.WindowCompat.getInsetsController(it.window,it.window.decorView)}
        val types=androidx.core.view.WindowInsetsCompat.Type.systemBars()
        val previous=bars?.systemBarsBehavior
        if(overlay) bars?.show(types) else {
            bars?.systemBarsBehavior=androidx.core.view.WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            bars?.hide(types)
        }
        onDispose{bars?.show(types); if(previous!=null) bars.systemBarsBehavior=previous}
    }
    key(part.key) {
        ComicChapterContent(vm, part, overlay, { overlay = it }, options,
            selectMode = {
                options = options.copy(mode = it)
                options.save(context)
            }, settings = { dialog = true }, edition = edition, selectEdition = { edition = it },
            keys = options.volume && !dialog && vm.question == null && vm.alert.isBlank())
    }
}

@Composable private fun ComicChapterContent(
    vm: Workbench, part: ReadingPart, overlay: Boolean, controls: (Boolean) -> Unit,
    options: ReaderOptions, selectMode: (Int) -> Unit, settings: () -> Unit,
    edition: Boolean, selectEdition: (Boolean) -> Unit, keys: Boolean,
) {
    val scope = rememberCoroutineScope()
    val mode = options.mode
    val chapterIndex = part.index
    val remote = part.remote
    val backLabel = if (remote == null) "退出阅读" else "返回作品详情"
    var chooseMode by remember { mutableStateOf(false) }
    var all by rememberSaveable { mutableStateOf(false) }
    var pages by remember { mutableStateOf<ReaderPages?>(null) }
    var count by remember { mutableIntStateOf(0) }
    var attempt by remember { mutableIntStateOf(0) }
    var chapterError by remember { mutableStateOf("") }
    var page by remember { mutableIntStateOf(part.initial) }
    var target by remember { mutableIntStateOf(page) }
    var image by remember { mutableStateOf<Bitmap?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var retry by remember { mutableIntStateOf(0) }
    var strip by remember { mutableStateOf<LazyListState?>(null) }
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val active = lifecycle.isAtLeast(Lifecycle.State.STARTED)
    // Keep the reading position but retire the pre-translation file list and bitmaps.
    LaunchedEffect(attempt, vm.editionRevision) {
        if (pages?.local == false && remote != null && chapterError.isEmpty() &&
            vm.lib.raw.array("parkOrigins").objects().none {
                it.optString("work") == remote.book.ref.key && it.optString("identity") == part.key &&
                    it.optInt("archived") == 0
            }) return@LaunchedEffect
        chapterError = ""
        try {
            val current = part.load()
            ensureActive()
            count = current.count
            page = page.coerceIn(0, count - 1)
            target = page
            pages = current
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { chapterError = e.parkMessage(); controls(true) }
    }
    val current = pages
    val crop = current?.local == false && options.crop
    val reader = remember(current, edition, crop, mode == 0, options.concurrency) {
        current?.let { ReaderWindow(it, scope, edition, crop, mode == 0, options.concurrency) }
    }
    var committed by remember(reader) { mutableIntStateOf(-1) }
    // A short strip can display the entire chapter. A layout pass is not a page turn.
    var anchor by remember(reader) { mutableStateOf<Int?>(page) }
    val ready = remember(reader) { mutableStateMapOf<Int, Boolean>() }
    fun commit(index: Int) {
        page = index
        target = index
        if (committed != index) {
            committed = index
            part.save(index)
        }
    }
    if (reader != null) {
        DisposableEffect(reader) { onDispose { reader.close() } }
        LaunchedEffect(reader, committed, options.preload, active) {
            if (!active || committed < 0) reader.pause() else reader.plan(committed, options.preload)
        }
        LaunchedEffect(reader, target, retry) {
            error = ""
            if (mode == 0 && committed >= 0) { loading = false; return@LaunchedEffect }
            val wanted = target
            if (committed < 0) image = null
            if (wanted < page || wanted > page + options.preload) reader.pause()
            loading = true
            try {
                val loaded = reader.read(wanted)
                ensureActive()
                image = if (mode == 0) null else loaded
                commit(wanted)
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                error = if (e is IOException) "图片加载失败" else e.parkMessage()
                controls(true)
            } finally { if (isActive) loading = false }
        }
    }
    fun jump(at: Int) {
        if (at !in 0 until count) return
        if (mode == 0) scope.launch {
            val scroll = strip ?: return@launch
            anchor = at
            scroll.scrollToItem(at)
            // Short chapters can fit entirely on the screen even after an explicit jump.
            if (scroll.layoutInfo.visibleItemsInfo.any { it.index == at } && mode == 0 && ready[at] == true)
                commit(at)
        }
        else { target = at; if (error.isNotEmpty()) retry++ }
    }
    fun changeChapter(delta: Int) {
        val next = chapterIndex + delta
        if (next in 0 until part.chapters) part.turn(next)
        else { controls(true); vm.toast = if (delta > 0) "已经是最后一页了" else "已经是第一页了" }
    }
    fun move(delta: Int) {
        if (loading || count == 0) return
        if (mode == 0) {
            val scroll = strip ?: return
            if (delta > 0 && !scroll.canScrollForward) changeChapter(1)
            else if (delta < 0 && !scroll.canScrollBackward) changeChapter(-1)
            else scope.launch {
                anchor = null
                val step = delta * (scroll.layoutInfo.viewportEndOffset - scroll.layoutInfo.viewportStartOffset) * .85f
                scroll.animateScrollBy(step)
            }
        } else if (page + delta !in 0 until count) changeChapter(delta) else jump(page + delta)
    }
    val activity = LocalActivity.current as? MainActivity
    val onVolume by rememberUpdatedState<(Int) -> Unit> { move(it) }
    DisposableEffect(activity, keys, chooseMode) {
        if (keys && !chooseMode) activity?.readerVolume = { onVolume(it) }
        onDispose { activity?.readerVolume = null }
    }
    val tap by rememberUpdatedState<(Float,Float) -> Unit> { x, y ->
        val axis = if (mode == 0) y else x
        val delta = if (overlay) 0 else when {
            axis < .3f -> if (mode == 2) 1 else -1
            axis > .7f -> if (mode == 2) -1 else 1
            else -> 0
        }
        if (delta == 0) controls(!overlay) else move(delta)
    }
    val screen = page
    var viewport by remember { mutableStateOf(IntSize.Zero) }
    val zoomState = remember(mode,if(mode==0) 0 else screen) { mutableFloatStateOf(1f) }
    var zoom by zoomState
    val zoomed by remember(zoomState) { derivedStateOf { zoomState.floatValue > 1f } }
    var offset by remember(mode,if(mode==0) 0 else screen) { mutableStateOf(Offset.Zero) }
    fun transform(target:Float,center:Offset,pan:Offset) {
        val scale=target.coerceIn(1f,4f)
        val delta=(offset-center)*(scale/zoom)+center+pan
        offset=Offset(delta.x.coerceIn(viewport.width*(1f-scale),0f),delta.y.coerceIn(viewport.height*(1f-scale),0f))
        zoom=scale
    }
    val gesture=rememberTransformableState { scale,pan,_ ->
        transform(zoom*scale,Offset(viewport.width*.5f,viewport.height*.5f),pan)
    }
    val doubleTap by rememberUpdatedState<(Offset)->Unit> { at ->
        transform(if (zoom > 1.01f) 1f else 2.5f, at, Offset.Zero)
    }
    val label = if (count > 0) "${page + 1} / $count" else ""
    Box(Modifier.fillMaxSize().background(Color.Black).onSizeChanged { viewport = it }.clipToBounds()) {
        Box(Modifier.fillMaxSize().pointerInput(Unit) {
            detectTapGestures(onTap = { tap(it.x / size.width.coerceAtLeast(1), it.y / size.height.coerceAtLeast(1)) },
                onDoubleTap = { doubleTap(it) })
        }.transformable(gesture, canPan = { zoom > 1f }).graphicsLayer {
            transformOrigin = TransformOrigin(0f, 0f)
            scaleX = zoom
            scaleY = zoom
            translationX = offset.x
            translationY = offset.y
        }) {
            if (mode == 0 && current != null && reader != null && committed >= 0) {
                val scroll = rememberLazyListState(initialFirstVisibleItemIndex = page)
                DisposableEffect(scroll) { strip = scroll; onDispose { strip = null } }
                LaunchedEffect(scroll) {
                    scroll.interactionSource.interactions.collect { interaction ->
                        if (interaction is androidx.compose.foundation.interaction.DragInteraction.Start) anchor = null
                    }
                }
                LaunchedEffect(scroll, reader) {
                    snapshotFlow {
                        val layout = scroll.layoutInfo
                        val margin = (layout.viewportEndOffset - layout.viewportStartOffset) * .1f
                        val visible = anchor ?: layout.visibleItemsInfo.firstOrNull {
                            it.offset + it.size > layout.viewportStartOffset + margin &&
                                it.offset < layout.viewportEndOffset - margin
                        }?.index
                        visible?.takeIf { ready[it] == true }
                    }.collect { visible -> if (visible != null) commit(visible) }
                }
                LazyColumn(Modifier.fillMaxSize(), state = scroll, userScrollEnabled = !zoomed,
                    verticalArrangement = Arrangement.spacedBy(if (options.gap) 8.dp else 0.dp)) {
                    items(count, key = { it }) { index ->
                        StripPage(reader, index, current.aspects.getOrNull(index),
                            current.local && edition && current.hasResults && !current.translated(index)) { success ->
                            if (success) ready[index] = true else ready.remove(index)
                        }
                    }
                    item {
                        Box(Modifier.fillMaxWidth().padding(vertical = 48.dp), contentAlignment = Alignment.Center) {
                            TextButton(onClick = {
                                if (chapterIndex < part.chapters - 1) changeChapter(1) else part.back()
                            }) { Text(if (chapterIndex < part.chapters - 1) "下一章" else backLabel, color = Color.White) }
                        }
                    }
                }
            } else image?.let { bitmap ->
                Image(bitmap.asImageBitmap(), "第 ${page + 1} 页", Modifier.fillMaxSize().semantics {
                    customActions = buildList {
                        if (page > 0) add(CustomAccessibilityAction("上一页") { move(-1); true })
                        if (page < count - 1) add(CustomAccessibilityAction("下一页") { move(1); true })
                    }
                }.pointerInput(mode, screen, loading, zoomed) {
                    if (zoom > 1f) return@pointerInput
                    var distance = 0f
                    detectHorizontalDragGestures(onDragStart = { distance = 0f }, onDragEnd = {
                        if (abs(distance) >= 48.dp.toPx()) {
                            val next = (distance < 0) != (mode == 2)
                            move(if (next) 1 else -1)
                        }
                    }) { change, delta -> change.consume(); distance += delta }
                }, contentScale = ContentScale.Fit)
            }
        }
        if ((current == null && chapterError.isEmpty()) || loading) {
            var explain by remember(current, target) { mutableStateOf(false) }
            LaunchedEffect(current, target) { delay(1200); explain = true }
            Column(Modifier.align(Alignment.Center).background(Color.Black.copy(.64f), tile).padding(12.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                CircularProgressIndicator(Modifier.size(30.dp), strokeWidth = 2.dp)
                if (explain) {
                    Spacer(Modifier.height(8.dp))
                    Text(when {
                        current != null -> "正在加载第 ${target + 1} 页"
                        remote == null -> "正在打开本地漫画"
                        else -> "正在获取章节目录"
                    }, style = MaterialTheme.typography.bodySmall, color = Color.White)
                }
            }
        }
        if (chapterError.isNotBlank() || error.isNotBlank()) {
            Surface(Modifier.align(Alignment.Center).padding(24.dp), shape = tile, color = colors.surfaceContainer) {
                Column(Modifier.padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(chapterError.ifBlank { error })
                    TextButton(onClick = { if (current == null) attempt++ else retry++ }) { Text("重试") }
                    if (current != null && remote != null && !current.local) TextButton(onClick = {
                        // Re-resolve expired source URLs rather than replaying a stale manifest.
                        reader?.close()
                        remote.model.releasePages()
                        image = null
                        pages = null
                        count = 0
                        page = target
                        error = ""
                        attempt++
                    }) { Text("刷新章节目录") }
                }
            }
        }
        if (overlay) {
            Surface(Modifier.align(Alignment.TopCenter).fillMaxWidth(), color = Color.Black.copy(.82f), contentColor = Color.White) {
                Row(Modifier.windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal)),
                    verticalAlignment = Alignment.CenterVertically) {
                    ParkIcon("back", backLabel, color = Color.White, click = part.back)
                    Column(Modifier.weight(1f)) {
                        Text(part.title, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        val prefix = if (remote != null && current?.local == true) "已导入 · " else ""
                        Text(prefix + part.subtitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.labelMedium)
                    }
                    ParkIcon("settings", "阅读设置", color = Color.White, click = settings)
                    Box {
                        ParkIcon("list", "阅读模式", color = Color.White) { chooseMode = true }
                        DropdownMenu(chooseMode, { chooseMode = false }) {
                            readingModes.forEachIndexed { i, title ->
                                DropdownMenuItem(text = { Text(title) },
                                    modifier = Modifier.semantics { selected = i == mode }
                                        .then(if (i == mode) Modifier.background(colors.secondaryContainer) else Modifier),
                                    onClick = { chooseMode = false; target = page; selectMode(i) })
                            }
                        }
                    }
                }
            }
            Surface(Modifier.align(Alignment.BottomCenter)
                .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal))
                .padding(12.dp)
                .widthIn(max = 600.dp).fillMaxWidth(), shape = tile, color = colors.surfaceContainer,
                contentColor = colors.onSurface, shadowElevation = 5.dp, border = BorderStroke(.5.dp, colors.outlineVariant)) {
                Column(Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                    if (count > 0) Row(verticalAlignment = Alignment.CenterVertically) {
                        var drag by remember { mutableStateOf<Float?>(null) }
                        ParkIcon("left", "上一页", page > 0 && !loading) { jump(page - 1) }
                        Slider(value = drag ?: page.toFloat(), onValueChange = { drag = it },
                            onValueChangeFinished = { drag?.let { jump(kotlin.math.round(it).toInt()) }; drag = null },
                            enabled = count > 1, modifier = Modifier.weight(1f),
                            valueRange = 0f..maxOf(1, count - 1).toFloat())
                        Text(drag?.let { "${kotlin.math.round(it).toInt() + 1} / $count" } ?: label,
                            modifier = Modifier.padding(start = 6.dp), style = MaterialTheme.typography.labelMedium)
                        ParkIcon("right", "下一页", page < count - 1 && !loading) { jump(page + 1) }
                    }
                    if (part.chapters > 1) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween) {
                        TextButton(enabled = chapterIndex > 0, onClick = { changeChapter(-1) }, contentPadding = PaddingValues(4.dp)) { Text("上一章") }
                        Box(Modifier.weight(1f).padding(horizontal = 4.dp)) {
                            if (remote != null)
                                Segments(listOf("本章", "整部"), if (all) 1 else 0, Modifier.fillMaxWidth()) { all = it == 1 }
                            else Text("第 ${part.index + 1} / ${part.chapters} 章", Modifier.align(Alignment.Center))
                        }
                        TextButton(enabled = chapterIndex < part.chapters - 1, onClick = { changeChapter(1) },
                            contentPadding = PaddingValues(4.dp)) { Text("下一章") }
                    }
                    if (remote != null) {
                        val selection = if (all) remote.book.chapters.map { it.id } else listOf(remote.chapter.id)
                        ParkImportButtons(vm, remote.model, remote.book.entry(selection), true)
                    }
                    if (current?.local == true) {
                        if (current.hasResults) {
                            Segments(listOf("原图", "汉化版"), if (edition) 1 else 0, Modifier.fillMaxWidth()) {
                                target = page
                                selectEdition(it == 1)
                            }
                            if (edition && !current.translated(page)) ParkHint("本页尚无成品，显示原图")
                            else if (edition && current.editionNote(page).isNotBlank()) ParkHint(current.editionNote(page))
                        } else if (remote == null) ParkHint("本章暂无成品，正在阅读原图")
                    }
                }
            }
        } else if (count > 0) {
            Surface(Modifier.align(Alignment.BottomEnd).padding(12.dp), color = Color.Black.copy(.7f), shape = small) {
                val original = current?.local == true && edition && !current.translated(page)
                Text(if (original) "原图 · $label" else label,
                    Modifier.padding(horizontal = 12.dp, vertical = 6.dp), color = Color.White)
            }
        }
    }
}

@Composable private fun StripPage(
    reader: ReaderWindow, index: Int, aspect: Double?, original: Boolean, ready: (Boolean) -> Unit,
) {
    var attempt by remember { mutableIntStateOf(0) }
    var bitmap by remember(reader, index) { mutableStateOf<Bitmap?>(null) }
    var error by remember(reader, index) { mutableStateOf("") }
    LaunchedEffect(reader, index, attempt) {
        error = ""
        try {
            bitmap = reader.read(index)
            ensureActive()
            ready(true)
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { error = if (e is IOException) "图片加载失败" else e.parkMessage() }
    }
    DisposableEffect(reader, index) { onDispose { ready(false) } }
    val loaded = bitmap
    if (loaded != null) Box {
        Image(loaded.asImageBitmap(), "第 ${index + 1} 页",
            modifier = Modifier.fillMaxWidth().aspectRatio(loaded.width.toFloat() / loaded.height),
            contentScale = ContentScale.FillWidth)
        if (original) Text("原图", Modifier.align(Alignment.TopEnd).background(Color.Black.copy(.72f)).padding(6.dp),
            color = Color.White, style = MaterialTheme.typography.labelSmall)
    } else Box(Modifier.fillMaxWidth().aspectRatio(aspect?.takeIf { it.isFinite() && it > 0 }?.toFloat() ?: .72f),
        contentAlignment = Alignment.Center) {
        if (error.isEmpty()) CircularProgressIndicator(Modifier.size(26.dp), strokeWidth = 2.dp)
        else TextButton(onClick = { attempt++ }) { Text("第 ${index + 1} 页 · $error · 重试", color = Color.White) }
    }
}
