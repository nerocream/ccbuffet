package app.ccbuffet.mobile

import android.graphics.BitmapFactory
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.geometry.center
import androidx.compose.ui.geometry.isSpecified
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.input.pointer.*
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.*
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.*

private val previews = Dispatchers.IO.limitedParallelism(1)
private data class Loaded(val left: ImageBitmap? = null, val right: ImageBitmap? = null, val failed: Boolean = false)
data class Markings(
    val w: Int, val h: Int, val items: List<JSONObject>, val selected: Int, val tool: Int,
    val choose: (Int) -> Unit, val draw: (List<Int>) -> Unit
)

@Composable fun Reader(vm: Workbench, page: Page, modifier: Modifier, marks: Markings? = null, edition: String = "") {
    val mode = when {
        edition.isNotEmpty() -> 2
        marks == null && page.ready -> vm.previewMode
        else -> 0
    }
    var retry by remember { mutableIntStateOf(0) }
    key(page, edition) {
        var data by remember { mutableStateOf(Loaded()) }
        LaunchedEffect(page, mode, retry) {
            try {
                val stored = data
                val next = withContext(previews) {
                    fun decode(output: Boolean): ImageBitmap {
                        val bytes = Core.preview(page.id, output, 2304, edition)
                        return requireNotNull(BitmapFactory.decodeByteArray(bytes, 0, bytes.size)).asImageBitmap()
                    }
                    val src = stored.left ?: if (mode != 1) decode(false) else null
                    ensureActive()
                    val dst = stored.right ?: if (mode != 0) decode(true) else null
                    Loaded(src, dst)
                }
                data = next
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                data = Loaded(failed = true)
            }
        }
        val image = if (mode == 1) data.right else data.left
        Box(modifier.clipToBounds(), contentAlignment = Alignment.Center) {
            when {
                data.failed -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    SmallText("预览失败，请检查图片格式、大小或文件完整性。", Modifier.padding(14.dp), color = colors.error)
                    TextButton({ retry++ }) { Text("重新加载") }
                }
                image == null || (mode == 2 && data.right == null) ->
                    CircularProgressIndicator(Modifier.size(28.dp), strokeWidth = 2.dp)
                else -> PictureCanvas(image, if (mode == 2) data.right else null, marks, page.name) { delta ->
                    val visible = vm.visible
                    val index = visible.indexOf(page)
                    visible.getOrNull(index + delta)?.let { vm.choose(it.id) }
                }
            }
        }
    }
}

private fun JSONArray.rect() = Rect(getInt(0).toFloat(), getInt(1).toFloat(), getInt(2).toFloat(), getInt(3).toFloat())

private data class Placement(val frame: Size, val source: Size, val zoom: Float, val pan: Offset) {
    val factor = zoom * min(frame.width / source.width, frame.height / source.height)
    val extent = source * factor
    val origin = frame.center - extent.center + pan
    fun picture(point: Offset) = (point - origin) / factor
    fun screen(point: Offset) = origin + point * factor
    fun clamp(next: Offset): Offset {
        val dx = max(0f, (extent.width - frame.width) * .5f)
        val dy = max(0f, (extent.height - frame.height) * .5f)
        return Offset(next.x.coerceIn(-dx, dx), next.y.coerceIn(-dy, dy))
    }
    fun box(a: Offset, b: Offset): List<Int> {
        val start = picture(a)
        val end = picture(b)
        fun x(value: Float) = value.roundToInt().coerceIn(0, source.width.toInt())
        fun y(value: Float) = value.roundToInt().coerceIn(0, source.height.toInt())
        return listOf(x(min(start.x, end.x)), y(min(start.y, end.y)), x(max(start.x, end.x)), y(max(start.y, end.y)))
    }
}

@Composable private fun PictureCanvas(
    original: ImageBitmap, result: ImageBitmap?, marks: Markings?, name: String, flip: (Int) -> Unit
) {
    val compare = result != null
    val current by rememberUpdatedState(marks)
    val turn by rememberUpdatedState(flip)
    val source = Size(marks?.w?.toFloat() ?: original.width.toFloat(), marks?.h?.toFloat() ?: original.height.toFloat())
    var zoom by remember { mutableFloatStateOf(1f) }
    var pan by remember { mutableStateOf(Offset.Zero) }
    var split by remember { mutableFloatStateOf(.5f) }
    var draft by remember { mutableStateOf<Pair<Offset, Offset>?>(null) }
    val highlight = accent
    val ink = colors.onPrimary
    fun position(frame: Size) = Placement(frame, source, zoom, pan).let { it.copy(pan = it.clamp(pan)) }
    fun transform(frame: Size, point: Offset, delta: Offset, nextZoom: Float) {
        val base = position(frame)
        val next = nextZoom.coerceIn(1f, 8f)
        val newPan = base.pan * (next / zoom) + (point - frame.center) * (1f - next / zoom) + delta
        pan = base.copy(zoom = next).clamp(newPan)
        zoom = next
    }
    Canvas(
        Modifier.fillMaxSize().semantics { contentDescription = name + if (compare) "，拖动分界线对照" else "，双击缩放" }
            .pointerInput(source, marks?.tool) {
                detectTapGestures(onDoubleTap = {
                    transform(size.toSize(), it, Offset.Zero, if (zoom <= 1.1f) 2.5f else 1f)
                }, onTap = { tap ->
                    val editor = current ?: return@detectTapGestures
                    if (editor.tool == 0) {
                        val pos = position(size.toSize())
                        val pt = pos.picture(tap)
                        val pad = 8.dp.toPx() / pos.factor
                        val hit = editor.items.indices.filter { index ->
                            editor.items[index].getJSONArray("box").rect().inflate(pad).contains(pt)
                        }.minByOrNull { index ->
                            (editor.items[index].getJSONArray("box").rect().center - pt).getDistanceSquared()
                        }
                        if (hit != null) editor.choose(hit)
                    }
                })
            }
            .pointerInput(source, compare, marks?.tool) {
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    val start = down.position
                    var old = start
                    var active = false
                    var multi = false
                    var draw = (current?.tool ?: 0) > 0
                    val divider = compare && (zoom <= 1.01f || abs(start.x - split * size.width) < 30.dp.toPx())
                    var aborted = false
                    do {
                        val event = awaitPointerEvent()
                        if (event.changes.size > 1) {
                            multi = true; draw = false; draft = null
                        }
                        val point = event.changes.first().position
                        if ((point - start).getDistance() > viewConfiguration.touchSlop || multi) active = true
                        if (active) {
                            when {
                                multi -> {
                                    val pivot = event.calculateCentroid(useCurrent = false)
                                    if (pivot.isSpecified) transform(size.toSize(), pivot, event.calculatePan(), zoom * event.calculateZoom())
                                }
                                draw -> draft = start to point
                                divider -> split = (point.x / size.width).coerceIn(.02f, .98f)
                                zoom > 1.01f -> transform(size.toSize(), point, point - old, zoom)
                            }
                            event.changes.forEach { it.consume() }
                        }
                        old = point
                        if (event.changes.any { it.isConsumed } && !active && event.changes.any { !it.pressed }) aborted = true
                    } while (event.changes.any { it.pressed })
                    draft = null
                    if (active && !multi && !aborted) {
                        if (draw) {
                            val rect = position(size.toSize()).box(start, old)
                            if (rect[2] - rect[0] >= 5 && rect[3] - rect[1] >= 5) current?.draw?.invoke(rect)
                        } else if (current == null && !divider && zoom <= 1.01f &&
                            abs(start.x - old.x) > 68.dp.toPx() && abs(start.x - old.x) > 1.5f * abs(start.y - old.y)) {
                            turn(if (old.x < start.x) 1 else -1)
                        }
                    }
                }
            }
    ) {
        val p = position(size)
        val dest = IntOffset(p.origin.x.roundToInt(), p.origin.y.roundToInt())
        val extent = IntSize(p.extent.width.roundToInt().coerceAtLeast(1), p.extent.height.roundToInt().coerceAtLeast(1))
        drawImage(original, dstOffset = dest, dstSize = extent, filterQuality = FilterQuality.Medium)
        if (result != null) {
            val x = split * size.width
            clipRect(left = x) { drawImage(result, dstOffset = dest, dstSize = extent, filterQuality = FilterQuality.Medium) }
            val top = max(0f, p.origin.y)
            val bottom = min(size.height, p.origin.y + p.extent.height)
            drawLine(ink.copy(.55f), Offset(x, top), Offset(x, bottom), 4.dp.toPx())
            drawLine(highlight, Offset(x, top), Offset(x, bottom), 2.dp.toPx())
            val knob = Offset(x, size.height / 2)
            drawCircle(highlight, 15.dp.toPx(), knob)
            for (dir in listOf(-1, 1)) {
                val tip = knob + Offset(dir * 8.dp.toPx(), 0f)
                for (dy in listOf(-1, 1)) drawLine(ink, tip, knob + Offset(dir * 4.dp.toPx(), dy * 4.dp.toPx()), 1.8.dp.toPx(), StrokeCap.Round)
            }
        }
        if (marks != null) drawMarks(p, marks, highlight, ink)
        draft?.let { (a, b) ->
            val at = Offset(min(a.x, b.x), min(a.y, b.y))
            val span = Size(abs(a.x - b.x), abs(a.y - b.y))
            drawRect(highlight.copy(.23f), at, span)
            drawRect(highlight, at, span, style = Stroke(2.dp.toPx()))
        }
    }
}

private fun DrawScope.drawMarks(p: Placement, marks: Markings, highlight: Color, ink: Color) {
    for ((i, block) in marks.items.withIndex()) {
        val active = marks.selected == i
        val box = block.getJSONArray("box").rect()
        val at = p.screen(box.topLeft)
        val span = box.size * p.factor
        val tone = when { active -> highlight; block.optBoolean("skip") -> Color(0xFFBDCAD3); else -> Color(0xFFFFC477) }
        val poly = block.array("poly")
        if (active && poly.length() >= 3) {
            val outline = Path()
            for (n in 0 until poly.length()) {
                val pt = poly.getJSONArray(n)
                val coord = p.screen(Offset(pt.getInt(0).toFloat(), pt.getInt(1).toFloat()))
                if (n == 0) outline.moveTo(coord.x, coord.y) else outline.lineTo(coord.x, coord.y)
            }
            outline.close()
            drawPath(outline, highlight.copy(.16f))
            drawPath(outline, highlight, style = Stroke(1.dp.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(5.dp.toPx(), 4.dp.toPx()))))
        }
        drawRect(ink.copy(.8f), at, span, style = Stroke(if (active) 4.dp.toPx() else 2.5.dp.toPx()))
        drawRect(tone, at, span, style = Stroke(if (active) 2.5.dp.toPx() else 1.3.dp.toPx()))
        val center = Offset(at.x, at.y).let { Offset(max(it.x, 10.dp.toPx()), max(it.y, 10.dp.toPx())) }
        if (at.x < -8.dp.toPx() || at.y < -8.dp.toPx()) continue
        drawCircle(ink, 10.dp.toPx(), center)
        drawCircle(tone, 9.dp.toPx(), center)
        drawIntoCanvas {
            val paint = android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG).apply {
                textAlign = android.graphics.Paint.Align.CENTER
                color = ink.toArgb()
                isFakeBoldText = true
                textSize = 11.sp.toPx()
            }
            it.nativeCanvas.drawText((i + 1).toString(), center.x, center.y - (paint.ascent() + paint.descent()) / 2, paint)
        }
    }
}
