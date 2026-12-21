package app.ccbuffet.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit

// Palette and type roles follow Hentai-Park's Android design guide.
private val parkNight = darkColorScheme(
    inverseSurface = Color(0xFFECE9E3), inverseOnSurface = Color(0xFF1F1E1C), inversePrimary = Color(0xFF9D4024),
    surfaceVariant = Color(0xFF312F2B), surfaceContainerLowest = Color(0xFF0B0A09),
    secondary = Color(0xFFF49D7D), tertiary = Color(0xFFE7BC86), background = Color(0xFF11100F), surface = Color(0xFF11100F),
    onBackground = Color(0xFFECE9E3), onSurface = Color(0xFFECE9E3),
    surfaceContainerLow = Color(0xFF181715), surfaceContainer = Color(0xFF1E1D1A),
    surfaceContainerHigh = Color(0xFF272522), surfaceContainerHighest = Color(0xFF312F2B),
    onSurfaceVariant = Color(0xFFA39E94), outlineVariant = Color(0xFF34322E), outline = Color(0xFF857F76),
    primary = Color(0xFFF49D7D), onPrimary = Color(0xFF421A0B), surfaceTint = Color(0xFFF49D7D),
    primaryContainer = Color(0xFF513025), onPrimaryContainer = Color(0xFFFFD6C4),
    secondaryContainer = Color(0xFF513025), onSecondaryContainer = Color(0xFFFFD6C4)
)
private val parkDay = lightColorScheme(
    inverseSurface = Color(0xFF1E1D1A), inverseOnSurface = Color(0xFFECE9E3), inversePrimary = Color(0xFFF49D7D),
    surfaceVariant = Color(0xFFE4E1DA), surfaceContainerLowest = Color(0xFFEFEDE8),
    secondary = Color(0xFF9D4024), tertiary = Color(0xFF865019), background = Color(0xFFF5F3EF), surface = Color(0xFFF5F3EF),
    onBackground = Color(0xFF1F1E1C), onSurface = Color(0xFF1F1E1C),
    surfaceContainerLow = Color(0xFFEFEDE8), surfaceContainer = Color(0xFFFFFFFF),
    surfaceContainerHigh = Color(0xFFE4E1DA), surfaceContainerHighest = Color(0xFFDCD8D0),
    onSurfaceVariant = Color(0xFF625E57), outlineVariant = Color(0xFFE0DCD4), outline = Color(0xFF79746E),
    primary = Color(0xFF9D4024), onPrimary = Color.White, surfaceTint = Color(0xFF9D4024),
    primaryContainer = Color(0xFFFFDBCD), onPrimaryContainer = Color(0xFF5B210F),
    secondaryContainer = Color(0xFFFFDBCD), onSecondaryContainer = Color(0xFF5B210F)
)

internal fun parkPalette(light: Boolean) = if (light) parkDay else parkNight

@Composable internal fun ParkScreen(vm: Workbench, model: ParkModel = viewModel()) {
    if (vm.screen == Screen.INBOX) ParkInboxScreen(vm, model)
    else {
        val ref = model.target
        if (ref != null) {
            val chapter = model.chapter
            val book = model.book
            if (chapter != null && book != null) {
                BackHandler { model.chapter = null }
                ChapterReader(vm, model, book, chapter)
            } else {
                BackHandler { model.returnFromDetail(vm) }
                ParkDetail(vm, model, ref)
            }
        } else if (model.browser != null) {
            val browser = checkNotNull(model.browser)
            BackHandler { if (!browser.back()) model.leaveSite() }
            SiteScreen(vm, model, browser)
        } else {
            BackHandler(model.query.isNotBlank()) { model.reset() }
            ParkDiscovery(vm, model)
        }
        model.accountSite?.let { ParkAccountDialog(model, it) }
    }
}

@Composable internal fun ParkHeader(
    title: String, back: (() -> Unit)? = null, trailing: @Composable RowScope.() -> Unit = {},
) {
    Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(start = if (back == null) 16.dp else 4.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (back != null) ParkIcon("back", "返回", click = back)
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.headlineSmall, fontFamily = FontFamily.Serif,
            fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
        trailing()
    }
}

@Composable internal fun ParkIcon(name: String, label: String, enabled: Boolean = true,
                                  color: Color = colors.onSurface, click: () -> Unit) {
    IconButton(onClick = click, enabled = enabled, modifier = Modifier.semantics { contentDescription = label }) {
        Glyph(name, 22, if (enabled) color else color.copy(alpha = .38f))
    }
}

@Composable internal fun ParkMark(site: Site, size: Int = 40) {
    val tone = Color(site.hue)
    Box(Modifier.size(size.dp).background(tone, CircleShape), contentAlignment = Alignment.Center) {
        Text(site.monogram, color = if (tone.luminance() > .23f) Color(0xFF271604) else Color.White,
            style = if (size >= 40) MaterialTheme.typography.titleMedium else MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold, fontFamily = FontFamily.Serif)
    }
}

@Composable internal fun ParkHeading(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
        fontFamily = FontFamily.Serif, maxLines = 2, overflow = TextOverflow.Ellipsis)
}
@Composable internal fun ParkHint(text: String, modifier: Modifier = Modifier, lines: Int = 2) {
    Text(text, modifier, color = muted, style = MaterialTheme.typography.bodySmall, maxLines = lines,
        overflow = TextOverflow.Ellipsis)
}
@Composable internal fun ParkTabs(titles: List<String>, active: Int, divider: Boolean = true, click: (Int) -> Unit) {
    val state = rememberLazyListState()
    LaunchedEffect(active) {
        if (active >= 0 && state.layoutInfo.visibleItemsInfo.none {
                it.index == active && it.offset >= 0 && it.offset + it.size <= state.layoutInfo.viewportEndOffset
            })
            state.animateScrollToItem(active)
    }
    LazyRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp), state = state,
        horizontalArrangement = Arrangement.spacedBy(if (titles.size > 4) 14.dp else 22.dp)) {
        itemsIndexed(titles) { i, title ->
            val chosen = i == active
            Box(Modifier.height(48.dp).semantics { selected = chosen }.clickable { click(i) },
                contentAlignment = Alignment.Center) {
                Text(title, color = if (chosen) accent else muted, style = MaterialTheme.typography.titleSmall,
                    fontWeight = if (chosen) FontWeight.SemiBold else FontWeight.Normal)
                if (chosen) Box(Modifier.align(Alignment.BottomCenter).size(22.dp, 3.dp).background(accent, CircleShape))
            }
        }
    }
    if (divider) HorizontalDivider(color = colors.outlineVariant, thickness = .5.dp)
}

@Composable internal fun ParkEmpty(icon: String, title: String, message: String,
                                   action: @Composable () -> Unit = {}) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 26.dp, vertical = 32.dp),
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Box(Modifier.size(68.dp).background(colors.secondaryContainer, CircleShape), contentAlignment = Alignment.Center) {
            Glyph(icon, 32, colors.onSecondaryContainer)
        }
        ParkHeading(title)
        Text(message, style = MaterialTheme.typography.bodyMedium, textAlign = TextAlign.Center, color = muted)
        action()
    }
}

private val coverSlots = Semaphore(3)

@Composable internal fun ParkCover(book: ParkBook, modifier: Modifier, fit: Boolean = false) {
    val context = LocalContext.current.applicationContext
    var loading by remember(book.ref, book.cover) { mutableStateOf(book.cover.isNotBlank()) }
    val bitmap by key(book.ref, book.cover) {
        produceState<android.graphics.Bitmap?>(null) {
            if (book.cover.isNotBlank()) try {
                value = coverSlots.withPermit { parkCall(context) { service, r -> service.cover(book, r) } }
            } catch (e: CancellationException) { throw e } catch (_: Exception) { value = null }
            finally { loading = false }
        }
    }
    val shape = RoundedCornerShape(10.dp)
    Box(modifier.aspectRatio(.715f).clip(shape).background(colors.surfaceContainerHigh)
        .border(.5.dp, colors.outlineVariant, shape), contentAlignment = Alignment.Center) {
        val image = bitmap
        if (image != null) Image(image.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = if (fit) ContentScale.Fit else ContentScale.Crop)
        else if (!loading) Glyph("book", 26, muted)
        if (book.pages > 0) {
            Text("${book.pages} 页", color = Color.White, style = MaterialTheme.typography.labelSmall,
                modifier = Modifier.align(Alignment.BottomEnd).padding(6.dp)
                    .background(Color.Black.copy(.68f), RoundedCornerShape(6.dp)).padding(horizontal = 6.dp, vertical = 2.dp))
        }
    }
}
