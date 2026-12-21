package app.ccbuffet.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.round

internal data class SiteFilters(
    val options: Map<String, Any> = emptyMap(),
    val common: Map<String, Map<String, Int>> = emptyMap(),
) {
    val count get() = options.size + common.size
}

internal data class SiteOption(
    val key: String, val label: String, val initial: Any, val values: List<Pair<String,String>>,
    val type: String, val min: Double?, val max: Double?, val step: Double?,
)

internal data class FilterSpec(
    val options: List<SiteOption> = emptyList(),
    val ranges: List<Pair<String, String>> = emptyList(),
) {
    val available get() = options.isNotEmpty() || ranges.isNotEmpty()

    /** Validate the complete draft before committing either the local or common part. */
    fun selection(draft: Map<String, Any>, limits: Map<String, String>): SiteFilters {
        val chosen = mutableMapOf<String, Any>()
        for (option in options) {
            val raw = draft[option.key] ?: continue
            val value: Any = when (option.type) {
                "number" -> {
                    val text = raw.toString().trim()
                    if (text.isBlank()) continue
                    val number = text.toDoubleOrNull()
                    require(number != null && number.isFinite()) { "请填写有效的${option.label}" }
                    option.min?.let { require(number >= it) { "${option.label}不能低于 $it" } }
                    option.max?.let { require(number <= it) { "${option.label}不能高于 $it" } }
                    option.step?.takeIf { it > 0 }?.let {
                        val steps = (number - (option.min ?: 0.0)) / it
                        require(abs(steps - round(steps)) < 1e-6) { "${option.label}的步长为 $it" }
                    }
                    number
                }
                "text" -> raw.toString().trim()
                "switch" -> raw == true
                "multi" -> option.values.map { it.first }.filter { it in (raw as? List<*>).orEmpty() }
                else -> raw.toString().takeIf { s -> option.values.any { it.first == s } } ?: continue
            }
            if (value != option.initial) chosen[option.key] = value
        }
        val common = mutableMapOf<String, Map<String,Int>>()
        for ((key, title) in ranges) {
            val bounds = mutableMapOf<String, Int>()
            for (bound in listOf("min", "max")) {
                val text = limits["$key.$bound"].orEmpty().trim()
                if (text.isEmpty()) continue
                val value = text.toIntOrNull()
                require(value != null && value >= 0) { "${title}请填写非负整数" }
                bounds[bound] = value
            }
            require((bounds["min"] ?: 0) <= (bounds["max"] ?: Int.MAX_VALUE)) {
                "${title}的下限不能超过上限"
            }
            if (bounds.isNotEmpty()) common[key] = bounds
        }
        return SiteFilters(chosen, common)
    }

    companion object {
        fun parse(data: JSONObject, search: Boolean = false): FilterSpec {
            val common = data.optJSONObject(if (search) "searchCommonFilters" else "commonFilters")
            val ranges = listOf("pages" to "页数", "favorites" to "收藏数").filter {
                common?.optJSONObject(it.first)?.optBoolean("range") == true
            }
            val options = data.array(if (search) "searchFilters" else "options").objects().mapNotNull { spec ->
                val name = spec.clean("key")
                if (name.isEmpty() || spec.optBoolean("dynamic")) return@mapNotNull null
                val raw = spec.array("values")
                val pairs = (0 until raw.length()).mapNotNull { i ->
                    when (val obj = raw.opt(i)) {
                        is String -> obj to obj
                        is JSONObject -> if (obj.has("value")) obj.optString("value") to
                            obj.clean("label").ifBlank { obj.optString("value") } else null
                        else -> null
                    }
                }.distinctBy { it.first }
                val type = if (spec.optBoolean("multiple")) "multi" else spec.clean("type")
                val initial: Any = when (type) {
                    "text" -> spec.clean("default")
                    "number" -> spec.optDouble("default", 0.0)
                    "switch" -> spec.optBoolean("default")
                    "multi" -> {
                        if (pairs.isEmpty()) return@mapNotNull null
                        val defaults = spec.array("default").strings()
                        pairs.map { it.first }.filter { it in defaults }
                    }
                    else -> {
                        if (pairs.isEmpty()) return@mapNotNull null
                        pairs.find { it.first == spec.clean("default") }?.first ?: pairs.first().first
                    }
                }
                SiteOption(name, spec.clean("label").ifBlank { name }, initial, pairs, type,
                    spec.clean("min").toDoubleOrNull(), spec.clean("max").toDoubleOrNull(),
                    spec.clean("step").toDoubleOrNull())
            }.distinctBy { it.key }
            return FilterSpec(options, ranges)
        }
    }
}

internal data class SiteChannel(val key: String, val label: String, val spec: FilterSpec) {
    val options get() = spec.options
}

internal data class SiteCatalog(val feeds: List<SiteChannel>, val initial: String, val search: FilterSpec) {
    companion object {
        fun parse(data: JSONObject): SiteCatalog {
            val feeds = data.array("feeds").objects().mapNotNull { feed ->
                val id = feed.clean("key").ifBlank { return@mapNotNull null }
                SiteChannel(id, feed.clean("label").ifBlank { id }, FilterSpec.parse(feed))
            }.distinctBy { it.key }
            if (feeds.isEmpty()) throw UserProblem("当前插件未提供浏览栏目，请尝试站内搜索或更新插件")
            return SiteCatalog(feeds, feeds.find { it.key == data.clean("defaultFeed") }?.key ?: feeds.first().key,
                FilterSpec.parse(data, search = true))
        }
    }
}

@Composable private fun FilterChoice(label: String, chosen: Boolean, click: () -> Unit) {
    FilterChip(selected = chosen, onClick = click, shape = CircleShape, border = null,
        colors = FilterChipDefaults.filterChipColors(containerColor = colors.surfaceVariant,
            selectedContainerColor = colors.secondaryContainer, selectedLabelColor = colors.onSecondaryContainer),
        label = { Text(label.ifEmpty { "不限" }) })
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable internal fun SiteFilterSheet(
    name: String, spec: FilterSpec, current: SiteFilters, close: () -> Unit, apply: (SiteFilters) -> Unit,
) {
    val draft = remember { mutableStateMapOf<String, Any>().apply { putAll(current.options) } }
    val limits = remember { mutableStateMapOf<String, String>().apply {
        for ((k,bounds) in current.common) for ((bound,value) in bounds) put("$k.$bound", value.toString())
    } }
    var issue by remember { mutableStateOf("") }
    val scroll = rememberLazyListState()
    val pixels = LocalWindowInfo.current.containerSize.height
    val height = with(LocalDensity.current) { pixels.toDp() }
    ModalBottomSheet(onDismissRequest = close, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = colors.surface) {
        Column(Modifier.fillMaxWidth().heightIn(max = height * .83f).imePadding()) {
            Row(Modifier.fillMaxWidth().padding(start = 18.dp, end = 6.dp),
                verticalAlignment = Alignment.CenterVertically) {
                ParkHeading("筛选 · $name", Modifier.weight(1f))
                ParkIcon("x", "关闭筛选", click = close)
            }
            HorizontalDivider(color = colors.outlineVariant)
            LazyColumn(Modifier.weight(1f, fill = false).fillMaxWidth(), state = scroll,
                contentPadding = PaddingValues(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(spec.options, key = { "option:" + it.key }) { option ->
                    val key = option.key
                    val selected = draft[key] ?: option.initial
                    fun choose(value: Any) {
                        issue = ""
                        draft[key] = value
                    }
                    when (option.type) {
                        "switch" -> Option(option.label, selected == true) { choose(it) }
                        "number", "text" -> OutlinedTextField(value = selected.toString(),
                            onValueChange = { choose(it.take(200)) }, label = { Text(option.label) },
                            keyboardOptions = KeyboardOptions(keyboardType =
                                if (option.type == "number") KeyboardType.Decimal else KeyboardType.Text),
                            singleLine = true, modifier = Modifier.fillMaxWidth(), shape = rounded)
                        else -> Column {
                            Text(option.label, style = MaterialTheme.typography.titleSmall)
                            FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                val many = (selected as? List<*>)?.filterIsInstance<String>().orEmpty()
                                if (option.type == "multi") FilterChoice("不限", many.isEmpty()) { choose(emptyList<String>()) }
                                for ((value, title) in option.values) {
                                    if (option.type == "multi") FilterChoice(title, value in many) {
                                        choose(if (value in many) many - value else many + value)
                                    } else FilterChoice(title, selected == value) { choose(value) }
                                }
                            }
                        }
                    }
                }
                items(spec.ranges, key = { "range:" + it.first }) { (key,title) ->
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(title, style = MaterialTheme.typography.titleSmall)
                        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            for ((bound,label) in listOf("min" to "最少", "max" to "最多")) {
                                val id = "$key.$bound"
                                OutlinedTextField(limits[id].orEmpty(), {
                                    issue = ""
                                    limits[id] = it.take(10)
                                }, label = { Text(label) }, placeholder = { Text("不限") },
                                    singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                    modifier = Modifier.weight(1f), shape = rounded)
                            }
                        }
                    }
                }
            }
            if (issue.isNotEmpty()) Text(issue, color = colors.error, modifier = Modifier.padding(horizontal = 18.dp))
            HorizontalDivider(color = colors.outlineVariant)
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                FilledTonalButton(onClick = { draft.clear(); limits.clear(); issue = "" }, modifier = Modifier.weight(1f)) {
                    Text("恢复默认")
                }
                Button(onClick = {
                    val result = try { spec.selection(draft, limits) }
                    catch (e: IllegalArgumentException) {
                        issue = e.message.orEmpty()
                        return@Button
                    }
                    apply(result)
                }, modifier = Modifier.weight(1f)) { Text("应用") }
            }
        }
    }
}
