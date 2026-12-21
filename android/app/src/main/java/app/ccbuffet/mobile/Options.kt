package app.ccbuffet.mobile

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.LocalSaveableStateRegistry
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private class Form(val vm: Workbench) {
    val data get() = vm.param
    val profiles get() = data.array("profiles").objects()
    val active get() = data.getInt("active")
    val profile get() = profiles[active]
    val providers get() = data.getJSONObject("providers")
    fun change(k: String, value: Any) {
        vm.param = data.copyJson().put(k, value)
        vm.dirty = true
    }
    fun replace(list: List<JSONObject>, index: Int) {
        vm.param = data.copyJson().put("profiles", JSONArray(list)).put("active", index)
        vm.dirty = true
    }
    fun update(change: JSONObject.() -> Unit) {
        val list = profiles.toMutableList()
        list[active] = list[active].copyJson().apply(change)
        replace(list, active)
    }
    fun provider(url: String): String? = providers.keys().asSequence().firstOrNull {
        providers.getJSONObject(it).getString("url") == url.trim().trimEnd('/')
    }
    fun detect(value: String): String? = providers.keys().asSequence().firstOrNull { name ->
        providers.getJSONObject(name).array("prefixes").strings().any { value.trim().startsWith(it) }
    }
    fun select(name: String?, key: String? = null, automatic: Boolean = false) {
        val oldName = provider(profile.optString("url"))
        val spec = name?.let { providers.getJSONObject(it) }
        update {
            if (oldName != name || name == null) {
                val raw = optString("key")
                if (key == null && raw.isNotEmpty() && (optBoolean("provider_pinned") || detect(raw) != null)) {
                    put("key", "")
                    vm.toast = "服务商已切换，请重新输入密钥"
                }
                if (providers.has(optString("name")) || optString("name") == "自定义") {
                    put("name", name ?: "自定义")
                }
                put("url", spec?.getString("url") ?: "")
                put("api", spec?.getString("api") ?: "plain")
                put("model", "")
                put("reasoning_effort", "")
                remove("reasoning_info")
                clearPrice()
                put("custom_confirmed", false)
            }
            put("custom", name == null)
            put("provider_pinned", !automatic)
            if (key != null) {
                put("key", key).put("clear", false).put("custom_confirmed", false)
                remove("reasoning_info")
            }
        }
    }
    fun typeKey(value: String) {
        val hint = detect(value)
        if (!profile.optBoolean("provider_pinned") && hint != null && provider(profile.optString("url")) != hint) {
            select(hint, value, automatic = true)
        } else update {
            put("key", value).put("clear", false).put("custom_confirmed", false)
            remove("reasoning_info")
        }
    }
    fun automaticProvider() {
        val raw = profile.optString("key")
        val target = detect(raw) ?: provider(profile.optString("url")) ?: "OpenAI"
        select(target, raw.takeIf { it.isNotEmpty() }, automatic = true)
    }
}

private fun JSONObject.clearPrice() {
    put("input_price", 0).put("output_price", 0).put("free_model", false)
}

@Composable private fun Form.Choice(label: String, field: String, vararg entries: Pair<String, String>) {
    if (label.isNotEmpty()) SmallText(label)
    Segments(entries.map { it.second }, entries.indexOfFirst { it.first == data.optString(field) }, Modifier.fillMaxWidth()) {
        change(field, entries[it].first)
    }
}
@Composable private fun Form.Toggle(k: String, label: String, hint: String = "") =
    Option(label, data.optBoolean(k), hint) { change(k, it) }
@Composable private fun Form.NumberField(k: String, label: String, modifier: Modifier = Modifier) =
    Field(data.optString(k), label, modifier, numeric = true) { change(k, it) }
@Composable private fun Form.ProfileNumber(k: String, label: String, modifier: Modifier = Modifier) =
    Field(profile.optString(k), label, modifier, numeric = true) { value ->
        update {
            put(k, value)
            if (k.endsWith("_price")) put("free_model", false)
        }
    }

@Composable fun OptionsScreen(vm: Workbench, pick: Pickers) {
    val f = remember(vm) { Form(vm) }
    val screen = vm.screen
    val title = when (screen) {
        Screen.TRANSLATION -> "翻译与上下文"
        Screen.MODELS -> "翻译接口"
        else -> "识别、排版与导出"
    }
    fun save() {
        if (vm.loading) return
        val submitted = f.data
        val draft = submitted.copyJson()
        fun commit(approved: Boolean = false) {
            if (screen == Screen.LAYOUT) draft.put("choosingVision", true)
            if (approved) draft.put("approveVision", true)
            vm.call("settings", draft) { saved ->
                // Reuse the normalized public settings, never the submitted credentials,
                // transient approval flags or obsolete profile indices. A later edit wins.
                val revoked = saved.remove("visionRevoked") == true
                if (vm.param === submitted) {
                    vm.param = saved
                    vm.dirty = false
                    vm.envEntries = emptyList()
                }
                vm.refresh {
                    if (revoked) {
                        vm.alert = "视觉复核配置已变化，已切回智能识别。下次任务不会发送图片。"
                    } else vm.toast = when {
                        vm.dirty -> "已保存，后续修改尚未保存"
                        vm.running -> "已保存，当前任务仍使用原配置"
                        else -> "设置已保存"
                    }
                }
            }
        }
        val index = draft.optInt("visionIndex", -1)
        if (screen == Screen.LAYOUT && draft.optString("ocr_mode") == "vision" &&
            (vm.lib.opts.optString("ocr_mode") != "vision" || vm.lib.opts.optInt("visionIndex", -1) != index)) {
            val chosen = draft.array("profiles").optJSONObject(index)
            if (chosen == null || !chosen.optBoolean("has_key") || chosen.optString("model").isBlank() ||
                !chosen.optBoolean("imageInput", true)) {
                vm.alert = "请先在翻译接口中配置支持图片输入的模型和密钥，再选择视觉复核配置。"
                return
            }
            vm.ask("允许局部图复核？", "模型 · ${chosen.getString("model")}\n接收地址 · ${chosen.getString("url")}\n\n" +
                "自动汉化和重新识别并汉化时，本机无法确认的文字框局部图会发送到这个接口，可能包含周边画面并额外计费。不会发送整页或空间记忆。\n\n授权持续生效。切回智能识别即可停止后续任务发送图片。",
                "允许并保存") { commit(true) }
        } else commit()
    }
    Column(Modifier.fillMaxSize()) {
        Header(title, vm::back) {
            TextButton({ save() }, enabled = !vm.loading) { Text("保存") }
        }
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
            .padding(start = 16.dp, end = 16.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (vm.running) ParkHint(when (screen) {
                Screen.LAYOUT -> "主题保存后立即切换。性能、识别、排版和导出选项从下一次任务生效。"
                Screen.MODELS -> "接口、密钥、模型和价格从下一次任务生效。当前任务仍会使用原接口和密钥，可能继续计费。"
                else -> "翻译方式、语言、上下文和预算从下一次任务生效。当前任务仍按原配置处理。"
            }, lines = 5)
            when (screen) {
                Screen.TRANSLATION -> f.Translation()
                Screen.MODELS -> f.Account(pick)
                else -> f.LayoutOptions()
            }
            Action("保存设置", Modifier.fillMaxWidth(), "check", main = true, enabled = !vm.loading) { save() }
        }
    }
}

@Composable private fun Form.Translation() {
    Panel {
        Title("翻译方式", size = 17)
        Choice("", "engine", "ai" to "AI", "gas" to "Google", "hybrid" to "Google + AI")
        if (data.optString("engine") != "gas") SmallText("当前接口 · ${profile.optString("name")} / ${profile.optString("model")}")
        Choice("原文语言", "source", "auto" to "自动识别", "ja" to "日语", "en" to "英语")
        Choice("目标语言", "target", "zh-CN" to "简体中文", "zh-TW" to "繁体中文")
    }
    if (data.optString("engine") != "ai") {
        Panel {
            Title("Google Apps Script", size = 17)
            SmallText("将脚本发布为网页应用，并在脚本属性中设置 API_TOKEN。可在「使用说明与许可」中查看随附源码。")
            Field(data.optString("gas"), "部署地址", placeholder = "https://script.google.com/macros/s/…/exec") { change("gas", it) }
            CompositionLocalProvider(LocalSaveableStateRegistry provides null) {
                Field(data.optString("gas_key"), "脚本令牌", secret = true,
                    placeholder = if (data.optBoolean("has_gas")) "已设置，留空保留" else "API_TOKEN") { change("gas_key", it) }
            }
            if (data.optBoolean("has_gas") && data.optString("gas_key").isBlank()) Toggle("clear_gas", "清除已保存的令牌")
            NumberField("gas_limit", "近 24 小时调用上限 · 1 至 20000")
            Toggle("gas_wait", "达到上限时等待恢复", "已预留 ${vm.lib.raw.getInt("today")} 次。系统可能限制后台运行时长。")
        }
    }
    Panel {
        Title("空间记忆", size = 17)
        Toggle("context", "参考人物设定、术语与前文")
        NumberField("depth", "参考前文页数 · 0 至 12")
        Toggle("cache", "复用同空间译文", "复用相同批次、固定短语和单一候选音效。")
    }
    Panel {
        Title("请求与费用", size = 17)
        NumberField("budget", "单次任务费用提醒线 · 美元，0 关闭")
        NumberField("page_batch", "AI 合并相邻页上限 · 1 至 3")
        Toggle("low_latency", "普通对白优先低延迟", "模型明确支持时，普通翻译使用较低推理强度。复核沿用原配置，手动指定的强度始终优先。")
        Toggle("shorten", "排版过长时请求精简", "必要时额外请求一次，会消耗 Token。")
        Toggle("verify_alignment", "复核疑似串框的台词", "对可疑台词单独复译一次，会消耗 Token。")
    }
    Panel {
        Title("提示词", size = 17)
        Field(data.optString("system"), "系统指令", lines = 2) { change("system", it) }
        Field(data.optString("prompt"), "翻译偏好", lines = 4) { change("prompt", it) }
        SmallText("内核会补充台词编号、目标语言和 JSON 格式规则。")
    }
}

@Composable private fun Form.LayoutOptions() {
    Panel {
        Title("工作台", size = 17)
        Choice("主题", "theme", "dark" to "深色", "light" to "浅色")
        Choice("性能模式", "performance", "auto" to "自动", "power" to "省电",
            "balanced" to "均衡", "high" to "高性能")
        SmallText("自动模式参考可用内存、温度和处理耗时。省电逐页处理，均衡与高性能可预读并复用模型。资源紧张时自动降档。")
        Toggle("recursive", "导入时包含子文件夹")
    }
    Panel {
        Title("识别与擦字", size = 17)
        Choice("识别模式", "ocr_mode", "fast" to "快速", "smart" to "智能", "vision" to "高精度")
        when (data.optString("ocr_mode")) {
            "fast" -> SmallText("仅在本机识别。跳过部分复核，可能遗漏小字和旁白。")
            "vision" -> {
                SmallText("先在本机复核。自动汉化时可把仍有疑点的文字框局部图发送给指定模型，需单独授权，可能额外计费。", color = colors.tertiary)
                SmallText("视觉复核配置", bold = true)
                profiles.forEachIndexed { i, account ->
                    val ready = account.optBoolean("has_key") && account.optString("model").isNotBlank() &&
                        account.optBoolean("imageInput", true)
                    val label = account.optString("name") + " · " + account.optString("model").ifBlank { "未指定模型" }
                    Row(Modifier.fillMaxWidth().clip(rounded).clickable(enabled = ready) { change("visionIndex", i) }
                        .padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(data.optInt("visionIndex", -1) == i, onClick = null, enabled = ready)
                        Column(Modifier.padding(start = 12.dp)) {
                            SmallText(label, color = if (ready) colors.onSurface else muted)
                            SmallText(when {
                                !account.optBoolean("imageInput", true) -> "模型不支持图片输入"
                                !ready -> "请先设置模型和密钥"
                                else -> account.optString("url")
                            })
                        }
                    }
                }
                SmallText("本地识别、局部修复、仅重排均不发送图片。更改授权的接口、密钥或模型后需要重新确认。")
            }
            else -> SmallText("只在本机复核漏行、小字、倾斜对白和竖排文字。对读法仍有冲突的框保留原文。")
        }
        Toggle("protect_special", "保护特殊页面", "自动判断封面、插画、版权页和艺术标题。可逐页改按正文处理。")
        Choice("音效字", "sfx", "smart" to "智能处理", "keep" to "保留原文", "replace" to "原位替换")
        Choice("背景修复", "repair", "auto" to "自动", "fast" to "快速", "lama" to "LaMa")
        Toggle("clean_cache", "保留无字底图", "可用于后续重排，占用额外存储空间。")
        SmallText("识别选项对新页面或重新识别的页面生效。LaMa 在手机上处理复杂背景可能较慢。")
    }
    Panel {
        Title("中文排版", size = 17)
        SmallText("按原文字形确定字号和粗细，结合本空间译名与系统分词断行。相连气泡分区试排，无法安全嵌字时保留原字。")
        Choice("文字方向", "direction", "auto" to "跟随原作", "h" to "横排", "v" to "竖排")
        SmallText("字体")
        val families = listOf("自动", "思源黑体", "思源宋体", "霞鹜文楷")
        families.chunked(2).forEach { row ->
            Segments(row, row.indexOf(data.getString("font")), Modifier.fillMaxWidth()) { change("font", row[it]) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NumberField("scale", "字号比例 %", Modifier.weight(1f))
            NumberField("gap", "行列间距 %", Modifier.weight(1f))
        }
        NumberField("stroke", "描边像素 · -1 自动，0 至 12")
    }
    Panel {
        Title("成品格式", size = 17)
        Choice("", "format", "PNG" to "PNG", "JPEG" to "JPEG", "WEBP" to "WebP")
        if (data.optString("format") != "PNG") NumberField("quality", "图片质量 · 50 至 100")
        Toggle("pdf_auto", "自动合成整本 PDF", "仅限导入的 PDF。选页汉化时，未选页使用原书页面。")
        SmallText("重排会保留以前的成品。工作台的导出按钮保存当前版本。")
    }
}

@Composable private fun Form.Account(pick: Pickers) {
    var expanded by remember { mutableStateOf(false) }
    var candidates by remember { mutableStateOf(emptyList<String>()) }
    var capabilities by remember { mutableStateOf(JSONObject()) }
    var advanced by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    var effortMenu by remember { mutableStateOf(false) }
    val p = profile
    val index = active
    val url = p.optString("url")
    val known = provider(url)
    val hint = detect(p.optString("key"))
    val custom = p.optBoolean("custom", known == null)
    val auto = !p.optBoolean("provider_pinned")
    val ambiguous = auto && hint == null && p.optString("key").isNotBlank()
    val model = p.optString("model")
    val api = p.optString("api")
    val level = p.optString("reasoning_effort")
    val info = p.optJSONObject("reasoning_info") ?: JSONObject()
    var manual by remember(index, url, model) { mutableStateOf(false) }
    val effort by produceState(JSONObject(), index, url, model, manual, level, api, info.toString()) {
        delay(80)
        value = withContext(Dispatchers.IO) {
            Core.call("efforts", json("url" to url, "model" to model, "manual" to manual,
                "low_latency" to data.optBoolean("low_latency"), "engine" to data.optString("engine"),
                "api" to api, "reasoning_info" to info, "reasoning_effort" to level))
        }
    }
    val levels = effort.array("items").objects()
    fun setModel(next: String) = update {
        if (optString("model") != next) {
            put("model", next)
            put("reasoning_effort", "")
            clearPrice()
        }
        val caps = capabilities.optJSONObject(next.trim())
        if (caps == null) remove("reasoning_info") else {
            put("reasoning_info", caps)
            if (caps.has("levels") && optString("reasoning_effort") !in caps.array("levels").strings()) {
                put("reasoning_effort", "")
            }
        }
    }
    fun lookup() {
        candidates = emptyList()
        val forProfile = profile.copyJson()
        vm.call("models", forProfile) { result ->
            if (active != index || profile.optString("url") != url || profile.optString("key") != forProfile.optString("key")) return@call
            val chosen = result.optString("chosen")
            candidates = result.array("models").strings()
            capabilities = result.optJSONObject("capabilities") ?: JSONObject()
            if (profile.optString("model") == forProfile.optString("model")) setModel(chosen.ifBlank { model })
            vm.toast = if (chosen.isNotBlank()) "已选用 $chosen，可手动更换" else "请从列表中选择模型，或手动填写"
            expanded = candidates.isNotEmpty()
        }
    }
    LaunchedEffect(index, url, p.optString("key"), p.optBoolean("clear")) {
        candidates = emptyList()
        capabilities = JSONObject()
    }
    Panel {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Title("接口配置", Modifier.weight(1f), 17)
            if (profiles.size > 1) Tool("trash", "删除当前配置", !vm.loading, colors.error) {
                vm.ask("移除此配置？", "保存设置后将移除「${p.optString("name")}」及其密钥。", "移除", true) {
                    replace(profiles.filterIndexed { i, _ -> i != index }, 0)
                }
            }
            Tool("plus", "新建接口配置", !vm.loading) {
                val fresh = data.getJSONObject("new_profile").copyJson()
                replace(profiles + fresh, profiles.size)
            }
        }
        if (profiles.size > 1) {
            SmallText("选择本次翻译使用的配置")
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                items(profiles.size) { i ->
                    FilterChip(i == index, { change("active", i) },
                        label = { Text(profiles[i].optString("name").ifBlank { "配置 ${i + 1}" }) })
                }
            }
        }
        Field(p.optString("name"), "配置名称") { update { put("name", it) } }
        SmallText("服务商")
        Box {
            Row(Modifier.fillMaxWidth().clip(rounded).background(colors.surfaceVariant)
                .clickable { menu = true }.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                val label = when {
                    ambiguous -> "请选择密钥所属服务商"
                    auto -> "自动识别 · " + (known ?: "待识别")
                    custom -> "自定义兼容接口"
                    else -> known ?: "选择服务商"
                }
                Text(label, Modifier.weight(1f), fontSize = 15.sp)
                Glyph("down", 18, muted)
            }
            DropdownMenu(menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text("自动识别服务商") }, onClick = { menu = false; automaticProvider() })
                providers.keys().forEach { name ->
                    DropdownMenuItem(text = { Text(name) }, onClick = { menu = false; select(name) })
                }
                DropdownMenuItem(text = { Text("自定义兼容接口") }, onClick = { menu = false; select(null) })
            }
        }
        if (custom) {
            Field(url, "HTTPS 接口根地址") { value ->
                update {
                    if (optString("url") != value) {
                        clearPrice()
                        put("reasoning_effort", "")
                        remove("reasoning_info")
                        if (optString("key").isNotEmpty()) {
                            put("key", "")
                            vm.toast = "地址已改变，请重新输入密钥"
                        }
                    }
                    put("url", value).put("custom_confirmed", false)
                }
            }
        } else if (!ambiguous) SmallText(url, color = accent)
        CompositionLocalProvider(LocalSaveableStateRegistry provides null) {
            Field(p.optString("key"), "API Key", secret = true, placeholder =
                if (p.optBoolean("has_key")) "已加密保存，留空沿用" else "只输入密钥值") { value ->
                typeKey(value)
            }
        }
        if (ambiguous) {
            SmallText("此密钥的前缀无法唯一识别，请手动选择服务商。不会向多个地址试发密钥。", color = colors.error)
        } else if (hint != null && known != hint && !custom) {
            TextButton({ select(hint) }) { Text("密钥前缀匹配 $hint，切换服务商") }
        } else if (known == null && p.optString("key").isNotBlank()) {
            Option("确认此地址可接收该密钥", p.optBoolean("custom_confirmed"), "请先核对接口域名和路径。") {
                update { put("custom_confirmed", it) }
            }
        } else if (p.optString("key").isBlank() && p.optBoolean("has_key")) {
            Option("清除原有密钥", p.optBoolean("clear"), "更换地址后需重填密钥或清除原有密钥。") { update { put("clear", it) } }
        }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Glyph("lock", 17, muted)
            Spacer(Modifier.width(7.dp))
            SmallText("仅在本机加密保存", Modifier.weight(1f))
            TextButton(pick.env, enabled = !vm.loading) { Text("从 .env 导入") }
        }
        SmallText("从文件一次性导入所选变量。只在主动获取模型或开始翻译时访问配置的接口。")
    }
    Panel {
        Title("模型与协议", size = 17)
        Field(p.optString("model"), "模型名", placeholder = "可手动填写") { setModel(it) }
        Action("获取并选模", Modifier.fillMaxWidth(), "refresh", enabled = !vm.loading && !ambiguous) { lookup() }
        if (candidates.isNotEmpty()) TextButton({ expanded = true }) { Text("浏览 ${candidates.size} 个可用模型") }
        SmallText("接口协议")
        val apis = listOf("responses", "chat", "plain")
        Segments(listOf("Responses", "Chat JSON", "Chat"), apis.indexOf(p.optString("api")), Modifier.fillMaxWidth()) { i ->
            update { put("api", apis[i]) }
        }
        SmallText("Responses 用于 OpenAI。兼容服务可选 Chat JSON 或普通 Chat。切换模型后请重新核对单价。")
        HorizontalDivider(color = colors.outlineVariant)
        val selected = levels.find { it.optString("value") == p.optString("reasoning_effort") }
        Box {
            Row(Modifier.fillMaxWidth().clip(rounded).background(colors.surfaceVariant)
                .clickable(enabled = levels.size > 1) { effortMenu = true }.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("推理强度", Modifier.weight(1f), fontSize = 15.sp)
                SmallText(selected?.getString("title") ?: "模型默认", color = if (levels.size > 1) accent else muted)
                if (levels.size > 1) Glyph("down", 18, muted)
            }
            DropdownMenu(effortMenu, onDismissRequest = { effortMenu = false }) {
                levels.forEach { level ->
                    DropdownMenuItem(text = { Text(level.getString("title")) }, onClick = {
                        effortMenu = false
                        update { put("reasoning_effort", level.getString("value")) }
                    })
                }
            }
        }
        if (effort.optBoolean("allow_manual")) {
            Option("显示全部通用档位", effort.optBoolean("manual")) { show ->
                manual = show
                if (!show) update { put("reasoning_effort", "") }
            }
        }
        if (effort.has("note")) SmallText(effort.getString("note"))
        if (effort.has("detail")) SmallText(effort.getString("detail"), color = accent)
        if (levels.size > 1) SmallText("提高强度可能增加耗时和费用，请留足输出 Token。")
    }
    Panel {
        Title("价格与请求限制", size = 17)
        SmallText("每百万 Token 的美元价格，未知可填 0。")
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            ProfileNumber("input_price", "输入单价", Modifier.weight(1f))
            ProfileNumber("output_price", "输出单价", Modifier.weight(1f))
        }
        Option("已确认此模型免费", p.optBoolean("free_model")) { free ->
            update { if (free) clearPrice(); put("free_model", free) }
        }
        TextButton({ advanced = !advanced }) { Text(if (advanced) "收起请求限制" else "调整请求限制") }
        if (advanced) {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                ProfileNumber("batch", "每批台词 1–30", Modifier.weight(1f))
                ProfileNumber("concurrency", "同页并发 1–5", Modifier.weight(1f))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                ProfileNumber("rpm", "每分钟请求", Modifier.weight(1f))
                ProfileNumber("retries", "重试 0–5", Modifier.weight(1f))
            }
            ProfileNumber("timeout", "超时秒数 · 5 至 600")
            ProfileNumber("max_tokens", "输出 Token 上限")
            Field(p.optString("temp"), "温度 · -1 默认，0 至 2") { update { put("temp", it) } }
        }
    }
    if (vm.envEntries.isNotEmpty()) {
        AlertDialog(onDismissRequest = { vm.envEntries = emptyList() }, title = { Title("选择一个变量", size = 18) },
            text = {
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    items(vm.envEntries) { item ->
                        Line("key", item.getString("name"), item.getString("provider")) {
                            select(item.getString("provider"), item.getString("value"))
                            vm.envEntries = emptyList()
                        }
                    }
                }
            }, confirmButton = { TextButton({ vm.envEntries = emptyList() }) { Text("取消") } })
    }
    if (expanded) {
        var query by remember { mutableStateOf("") }
        AlertDialog(onDismissRequest = { expanded = false }, title = { Title("选择模型", size = 18) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Field(query, "搜索模型") { query = it }
                    LazyColumn(Modifier.heightIn(max = 345.dp)) {
                        items(candidates.filter { it.contains(query, ignoreCase = true) }) { item ->
                            Text(item, Modifier.fillMaxWidth().clickable { setModel(item); expanded = false }.padding(vertical = 12.dp),
                                color = if (item == p.optString("model")) accent else colors.onSurface)
                        }
                    }
                }
            }, confirmButton = { TextButton({ expanded = false }) { Text("关闭") } })
    }
}
