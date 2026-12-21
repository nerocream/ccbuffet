package app.ccbuffet.mobile

import android.app.Activity
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import androidx.core.view.WindowCompat
import org.json.JSONObject

val colors: ColorScheme @Composable get() = MaterialTheme.colorScheme
val muted: Color @Composable get() = colors.onSurfaceVariant
val accent: Color @Composable get() = colors.primary
val tile = RoundedCornerShape(16.dp)
val rounded = RoundedCornerShape(12.dp)
val small = RoundedCornerShape(8.dp)

private val LocalIconPaths = staticCompositionLocalOf { JSONObject() }
private val extra = mapOf(
    "toTop" to "M5 4h14 M6 13l6-6 6 6 M12 7v14",
    "tune" to "M3 7h4 M11 7h10 M3 17h10 M17 17h4 M11 7a2 2 0 1 1-4 0a2 2 0 1 1 4 0 M17 17a2 2 0 1 1-4 0a2 2 0 1 1 4 0",
    "inbox" to "M3 14l3-10h12l3 10v6H3z M3 14h5l2 3h4l2-3h5 M12 7v6 M9 10l3 3 3-3",
    "grid" to "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "gallery" to "M3 4h18v16H3z M3 16l5-5 3 3 4-4 6 6 M9 8a1 1 0 1 0-2 0 1 1 0 1 0 2 0",
    "work" to "M3 4h18v16H3z M3 9h18 M9 9v11",
    "library" to "M4 4v16 M8 4h4v16H8z M16 5l4 14",
    "list" to "M4 6h1M9 6h11M4 12h1M9 12h11M4 18h1M9 18h11",
    "search" to "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
    "share" to "M4 12v8h16v-8 M12 15V3 M7 8l5-5 5 5",
    "download" to "M4 16v4h16v-4 M12 15V3 M7 10l5 5 5-5",
    "trash" to "M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7",
    "globe" to "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0 M3 12h18 M12 3q-8 9 0 18 8-9 0-18z",
    "key" to "M14 10a6 6 0 1 0-4 4l1-1 3 3h3v3h3v-4z M8 8h.5",
    "app" to "M4 5h16v12H9l-4 4v-4H4Z M8 9h8 M8 13h5",
    "checklist" to "M3 6l2 2 4-4M12 6h9M3 17l2 2 4-4M12 17h9",
    "lock" to "M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3",
    "info" to "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0 M12 11v5 M12 7v.5",
    "crop" to "M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6",
    "split" to "M8 4H3v16h5M16 4h5v16h-5M12 2v20",
    "font" to "M4 8V4h16v4 M12 4v16M8 20h8",
    "palette" to "M12 3a9 9 0 0 0 0 18q2 0 1-3t3-3q5 0 5-4a9 9 0 0 0-9-8 M7 11v1 M11 7v1 M16 8v1",
    "copy" to "M9 8h12v13H9zM5 16H3V3h12v2",
    "history" to "M4 10a8 8 0 1 1 1 7 M4 4v6h6 M12 8v5l3 2"
)

@Composable fun ParkTheme(isLight: Boolean, immersive: Boolean = false, content: @Composable () -> Unit) {
    val context = LocalContext.current
    val icons = remember { context.assets.open("icons.json").bufferedReader().use { JSONObject(it.readText()) } }
    SideEffect {
        (context as? Activity)?.window?.let {
            val controller = WindowCompat.getInsetsController(it, it.decorView)
            controller.isAppearanceLightStatusBars = isLight && !immersive
            controller.isAppearanceLightNavigationBars = isLight && !immersive
        }
    }
    MaterialTheme(colorScheme = parkPalette(isLight)) {
        CompositionLocalProvider(LocalIconPaths provides icons, LocalContentColor provides colors.onSurface) { content() }
    }
}

@Composable fun Glyph(name: String, size: Int = 21, color: Color = LocalContentColor.current, label: String = "") {
    val icons = LocalIconPaths.current
    val path = remember(name) { PathParser().parsePathString(extra[name] ?: icons.getString(name)).toPath() }
    Canvas(Modifier.size(size.dp).then(if (label.isEmpty()) Modifier else Modifier.semantics { contentDescription = label })) {
        scale(this.size.width / 24f, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(path, color, style = Stroke(if (name == "more") 3f else 1.85f, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

@Composable fun Logo(size: Int = 32) {
    Image(painterResource(R.drawable.logo), null, Modifier.size(size.dp))
}

@Composable fun Tool(icon: String, label: String, enabled: Boolean = true,
                     color: Color = colors.onSurface, onClick: () -> Unit) {
    IconButton(onClick, enabled = enabled, modifier = Modifier.size(44.dp)) {
        Glyph(icon, 22, if (enabled) color else muted.copy(alpha = .35f), label)
    }
}

@Composable fun Action(label: String, modifier: Modifier = Modifier, icon: String? = null,
                       main: Boolean = false, enabled: Boolean = true, danger: Boolean = false,
                       onClick: () -> Unit) {
    val base = when { danger -> colors.error; main -> accent; else -> colors.surfaceVariant }
    val text = when { danger -> colors.onError; main -> colors.onPrimary; else -> colors.onSurface }
    Button(onClick, modifier.heightIn(min = 48.dp), enabled = enabled, shape = CircleShape,
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 11.dp),
        colors = ButtonDefaults.buttonColors(containerColor = base, contentColor = text),
        border = null
    ) {
        if (icon != null) {
            Glyph(icon, 19)
            Spacer(Modifier.width(7.dp))
        }
        Text(label, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable fun SmallText(text: String, modifier: Modifier = Modifier, color: Color = muted,
                          lines: Int = Int.MAX_VALUE, bold: Boolean = false) {
    Text(text, modifier, color, fontSize = 13.sp, lineHeight = 20.sp, maxLines = lines, overflow = TextOverflow.Ellipsis,
        fontWeight = if (bold) FontWeight.SemiBold else FontWeight.Normal)
}

@Composable fun Title(text: String, modifier: Modifier = Modifier, size: Int = 20, lines: Int = 1) {
    Text(text, modifier, fontFamily = androidx.compose.ui.text.font.FontFamily.Serif, fontWeight = FontWeight.SemiBold, fontSize = size.sp, lineHeight = (size + 7).sp,
        maxLines = lines, overflow = TextOverflow.Ellipsis)
}

@Composable fun Tag(text: String, tone: Color = accent) {
    Text(text, Modifier.background(tone.copy(.12f), small).padding(horizontal = 9.dp, vertical = 4.dp),
        tone, fontSize = 12.sp, fontWeight = FontWeight.Medium, lineHeight = 16.sp, maxLines = 1,
        overflow = TextOverflow.Ellipsis)
}

@Composable fun Panel(modifier: Modifier = Modifier, pad: Int = 16, onClick: (() -> Unit)? = null,
                      content: @Composable ColumnScope.() -> Unit) {
    Column(modifier.fillMaxWidth().clip(tile).background(colors.surfaceContainer)
        .then(if (onClick == null) Modifier else Modifier.clickable(onClick = onClick)).padding(pad.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp), content = content)
}

@Composable fun Heading(text: String, trailing: String = "") {
    Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Title(text, Modifier.weight(1f), 16)
        if (trailing.isNotEmpty()) SmallText(trailing)
    }
}

@Composable fun Line(icon: String, title: String, sub: String = "", tint: Color = colors.onSurface,
                    trailing: String = "right", onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clip(rounded).clickable(onClick = onClick)
        .padding(horizontal = 12.dp, vertical = 12.dp).heightIn(min = 30.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        Box(Modifier.size(38.dp).background(if (tint == colors.onSurface) colors.primaryContainer else tint.copy(.10f), rounded),
            contentAlignment = Alignment.Center) {
            Glyph(icon, 20, if (tint == colors.onSurface) colors.onPrimaryContainer else tint)
        }
        Column(Modifier.weight(1f)) {
            Text(title, color = tint, fontSize = 15.sp, fontWeight = FontWeight.Medium)
            if (sub.isNotEmpty()) SmallText(sub, lines = 3)
        }
        if (trailing.isNotEmpty()) Glyph(trailing, 18, muted)
    }
}

@Composable fun Header(title: String, onBack: (() -> Unit)? = null, subtitle: String = "",
                       actions: @Composable RowScope.() -> Unit = {}) {
    if (subtitle.isBlank()) {
        ParkHeader(title, onBack, actions)
        return
    }
    Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(start = if (onBack == null) 16.dp else 5.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (onBack != null) Tool("back", "返回", onClick = onBack)
        Column(Modifier.weight(1f)) {
            Title(title, size = if (onBack == null) 23 else 19)
            if (subtitle.isNotEmpty()) SmallText(subtitle, lines = 1)
        }
        actions()
    }
}

@Composable fun Segments(labels: List<String>, selected: Int, modifier: Modifier = Modifier,
                         enabled: (Int) -> Boolean = { true }, onSelect: (Int) -> Unit) {
    Row(modifier.clip(CircleShape).background(colors.surfaceVariant).padding(4.dp), verticalAlignment = Alignment.CenterVertically) {
        labels.forEachIndexed { i, label ->
            val active = i == selected
            val allowed = enabled(i)
            Box(Modifier.weight(1f).clip(CircleShape).background(if (active) colors.primaryContainer else Color.Transparent)
                .clickable(enabled = allowed) { onSelect(i) }.heightIn(min = 36.dp).padding(horizontal = 3.dp, vertical = 5.dp),
                contentAlignment = Alignment.Center) {
                Text(label, color = if (active) colors.onPrimaryContainer else if (allowed) muted else muted.copy(.45f),
                    fontSize = 14.sp, fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

@Composable fun Field(value: String, label: String, modifier: Modifier = Modifier, lines: Int = 1,
                      secret: Boolean = false, numeric: Boolean = false, placeholder: String = "",
                      enabled: Boolean = true, onChange: (String) -> Unit) {
    OutlinedTextField(value, onChange, modifier.fillMaxWidth(), enabled = enabled,
        label = { Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
        placeholder = { if (placeholder.isNotEmpty()) Text(placeholder, color = muted) },
        shape = rounded, singleLine = lines == 1, minLines = lines, maxLines = if (lines == 1) 1 else 9,
        visualTransformation = if (secret) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = when {
            secret -> KeyboardType.Password; numeric -> KeyboardType.Decimal; else -> KeyboardType.Text
        }, autoCorrectEnabled = if (secret) false else null),
        textStyle = LocalTextStyle.current.copy(fontSize = 15.sp, lineHeight = 22.sp),
        colors = OutlinedTextFieldDefaults.colors(unfocusedLabelColor = muted, unfocusedBorderColor = colors.outline))
}

@Composable fun Option(title: String, checked: Boolean, sub: String = "", enabled: Boolean = true, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().clip(small).clickable(enabled = enabled) { change(!checked) }
        .heightIn(min = 46.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Column(Modifier.weight(1f)) {
            Text(title, fontSize = 15.sp, color = if (enabled) colors.onSurface else muted)
            if (sub.isNotEmpty()) SmallText(sub)
        }
        Switch(checked, null, enabled = enabled)
    }
}

@Composable fun Confirm(title: String, text: String, ok: String, dismiss: () -> Unit, danger: Boolean = false,
                        confirm: () -> Unit) {
    AlertDialog(onDismissRequest = dismiss, title = { Title(title, size = 19, lines = 3) },
        text = { Text(text, Modifier.verticalScroll(rememberScrollState()), lineHeight = 23.sp) },
        confirmButton = { TextButton(confirm) { Text(ok, color = if (danger) colors.error else accent) } },
        dismissButton = { TextButton(dismiss) { Text("取消", color = muted) } })
}
