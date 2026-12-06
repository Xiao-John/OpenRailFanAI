package org.openrailfanai.app

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.LocalIndication
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray

@Composable
fun MainSettingsScreen(
    repository: MainSettingsRepository,
    client: SettingsClient,
    onBack: () -> Unit,
    onCopy: (String) -> Unit,
    onPaste: () -> String,
    keyError: Boolean,
    onKeyEdited: () -> Unit,
    onShare: (String) -> Unit,
    onExport: (String) -> Unit,
    onOpenUrl: (String) -> Unit,
    onThemeChanged: (String) -> Unit,
    onSaved: () -> Unit = onBack,
    onOpenSetupUrl: (String) -> Unit = onOpenUrl,
    onOpenPersonalityEditor: () -> Unit = {},
    onAssistantProfileChanged: (AssistantProfile) -> Unit = {},
) {
    val scope = rememberCoroutineScope()
    var configs by remember { mutableStateOf(repository.entries()) }
    var activeId by remember { mutableStateOf(repository.activeId()) }
    var rememberKey by remember { mutableStateOf(repository.rememberKey()) }
    var presets by remember { mutableStateOf<List<ProviderConfig>>(emptyList()) }
    var selectedId by remember { mutableStateOf(activeId.ifBlank { configs.firstOrNull()?.id.orEmpty() }) }
    var models by remember { mutableStateOf<List<String>>(emptyList()) }
    var feedback by remember { mutableStateOf("") }
    var feedbackError by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf("") }
    var catalogLoading by remember { mutableStateOf(false) }
    var catalogError by remember { mutableStateOf("") }
    var showProviders by remember { mutableStateOf(false) }
    var setupProviderId by remember { mutableStateOf<String?>(null) }
    var showSetupProviders by remember { mutableStateOf(false) }
    var setupRevision by remember { mutableStateOf(0) }
    var showModels by remember { mutableStateOf(false) }
    var showAdvanced by remember { mutableStateOf(false) }
    var showEditor by remember { mutableStateOf(false) }
    var theme by remember { mutableStateOf(repository.theme()) }
    var thinkingCollapsed by remember { mutableStateOf(repository.thinkingCollapsed()) }

    fun loadCatalog() {
        scope.launch {
            catalogLoading = true
            catalogError = ""
            runCatching { withContext(Dispatchers.IO) { client.providers() } }
                .onSuccess { response ->
                    val rows = response.optJSONArray("providers") ?: JSONArray()
                    presets = (0 until rows.length()).mapNotNull { index -> rows.optJSONObject(index)?.let { row ->
                        ProviderConfig(row.optString("id"), row.optString("label", row.optString("id")),
                            row.optString("base_url"), row.optString("model"), row.optString("api", "auto"))
                            .takeIf { it.id.isNotBlank() && it.id !in setOf("ollama", "lmstudio", "vllm") }
                    } }
                }
                .onFailure { catalogError = "提供商列表暂时无法加载，请重试或添加自定义提供商。" }
            catalogLoading = false
        }
    }
    LaunchedEffect(Unit) { loadCatalog() }
    fun selectProvider(config: ProviderConfig) {
        showEditor = true
        showAdvanced = config.custom
        if (configs.none { it.id == config.id }) configs = configs + config
        selectedId = config.id
        activeId = config.id
        models = emptyList()
        feedback = ""
        showProviders = false
    }
    fun edit(transform: (ProviderConfig) -> ProviderConfig) {
        configs = updateConfig(configs, selectedId, transform)
        feedback = ""
    }
    val selected = configs.firstOrNull { it.id == selectedId }

    Column(Modifier.fillMaxWidth().railEntrance().background(RailTheme.canvas)) {
        RailTopBar(
            title = "设置",
            modifier = Modifier.padding(start = 8.dp, end = 16.dp, top = 4.dp, bottom = 4.dp),
            onBack = { if (busy.isEmpty()) onBack() },
            actions = {
                RailButton(
                    label = "保存",
                    onClick = {
                        val current = configs.firstOrNull { it.id == activeId }
                        if (configs.isNotEmpty() && (current == null || current.model.isBlank() || current.baseUrl.isBlank() || current.key.isBlank())) {
                            feedback = "请填写接口地址、API Key 和模型后保存。"
                            feedbackError = true
                        } else {
                            runCatching { repository.save(configs, activeId, rememberKey, theme, thinkingCollapsed) }
                                .onSuccess { onSaved() }
                                .onFailure { feedback = "设置保存失败，请重试。"; feedbackError = true }
                        }
                    },
                    style = RailButtonStyle.PRIMARY,
                    compact = true,
                    enabled = busy.isEmpty(),
                )
            },
        )
        Column(
            Modifier.weight(1f).verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // ---- 云端模型 ----
            RailSectionHeader("云端模型")
            RailCard(contentPadding = PaddingValues(16.dp)) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    RailCardHeader(
                        title = "模型服务商",
                        icon = "sparkles",
                        tone = RailTone.VIOLET,
                        subtitle = "选择服务商并粘贴密钥；预设会替你填写连接信息。",
                    )
                    if (configs.isNotEmpty()) {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            configs.forEach { provider ->
                                val isActive = provider.id == activeId
                                val cardShape = RoundedCornerShape(RailTheme.controlRadius)
                                val rowBg = if (isActive) RailTheme.accentContainer.copy(alpha = if (RailTheme.dark) 0.55f else 0.5f)
                                    else RailTheme.surfaceVariant
                                Row(
                                    Modifier.fillMaxWidth().heightIn(min = 60.dp)
                                        .testTag("provider-card-${provider.id}")
                                        .clip(cardShape)
                                        .background(rowBg)
                                        .clickable(enabled = busy.isEmpty(), role = Role.Button) {
                                            activeId = provider.id; selectedId = provider.id
                                            rememberKey = repository.rememberKeyForProvider(provider.id)
                                            feedback = ""; models = emptyList(); showEditor = false; showAdvanced = false; onKeyEdited()
                                        }
                                        .padding(start = 12.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                ) {
                                    RailIconTile(
                                        icon = "sparkles",
                                        tone = if (isActive) RailTone.VIOLET else RailTone.NEUTRAL,
                                        size = 34.dp,
                                        iconSize = 17.dp,
                                    )
                                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                        BasicText(
                                            provider.label,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.SemiBold),
                                        )
                                        val modelLabel = provider.model.ifBlank { "连接时自动选择模型" }
                                        BasicText(
                                            modelLabel,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            style = RailTheme.captionStyle(),
                                        )
                                    }
                                    if (isActive) ProviderActiveDot()
                                    RailButton(
                                        label = "编辑",
                                        onClick = { selectedId = provider.id; showEditor = true; showAdvanced = provider.custom },
                                        style = RailButtonStyle.TONAL,
                                        compact = true,
                                        enabled = busy.isEmpty(),
                                        tag = "provider-edit-${provider.id}",
                                    )
                                }
                            }
                        }
                    }

                    RailReveal(selected != null && showEditor, spacing = 12.dp) {
                        if (selected != null) {
                            if (configs.size > 1) {
                                BasicText(
                                    "已添加 ${configs.size} 个提供商；当前使用 ${configs.firstOrNull { it.id == activeId }?.label.orEmpty()}",
                                    style = RailTheme.captionStyle(),
                                )
                            }
                            if (selected.custom) {
                                Field("名称", selected.label, enabled = busy.isEmpty()) { value -> edit { it.copy(label = value) } }
                            }
                            providerPresetHelp(selected)?.let { help ->
                                Column(
                                    Modifier.fillMaxWidth()
                                        .clip(RoundedCornerShape(RailTheme.controlRadius))
                                        .background(RailTheme.surfaceVariant)
                                        .padding(12.dp),
                                    verticalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    BasicText(help.description, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
                                    RailButton(
                                        label = "打开配置向导",
                                        onClick = {
                                            if (providerSetupGuide(selected.id) != null) setupProviderId = selected.id else onOpenUrl(help.guideUrl)
                                        },
                                        modifier = Modifier.fillMaxWidth(),
                                        style = RailButtonStyle.TONAL,
                                        icon = "compass",
                                        compact = true,
                                        enabled = busy.isEmpty(),
                                    )
                                }
                            }
                            Field(
                                label = "API Key",
                                value = selected.key,
                                password = true,
                                enabled = busy.isEmpty(),
                                trailingAction = "粘贴",
                                onTrailingAction = {
                                    val pasted = onPaste().trim().lineSequence().firstOrNull().orEmpty()
                                    if (pasted.isNotBlank()) { onKeyEdited(); edit { it.copy(key = pasted) } }
                                    feedback = if (pasted.isBlank()) "剪贴板没有可用内容，请手动输入密钥。" else "已填入密钥。"
                                    feedbackError = pasted.isBlank()
                                },
                            ) { value -> onKeyEdited(); edit { it.copy(key = value.trim()) } }
                            if (keyError) {
                                RailStatusPill("密钥无效，请检查后重试", tone = RailTone.DANGER, icon = "circle-x")
                            }
                            if (!selected.custom) {
                                BasicText(
                                    if (selected.model.isBlank()) "模型将在连接时从账户可用列表中选择。" else "当前模型：${selected.model}",
                                    style = RailTheme.captionStyle(),
                                )
                            }
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                RailButton(
                                    label = if (busy == "models") "正在获取…" else "更换模型",
                                    onClick = {
                                        busy = "models"; feedback = "正在获取模型列表…"; feedbackError = false
                                        scope.launch {
                                            runCatching { withContext(Dispatchers.IO) { client.models(selected) } }
                                                .onSuccess { response ->
                                                    if (response.has("ok") && !response.optBoolean("ok")) {
                                                        feedback = providerFailureCopy(response.optString("error")); feedbackError = true
                                                    } else {
                                                        val array = response.optJSONArray("chat_models") ?: response.optJSONArray("models") ?: JSONArray()
                                                        models = (0 until array.length()).mapNotNull { array.optString(it).takeIf(String::isNotBlank) }
                                                        feedback = if (models.isEmpty()) "没有发现模型，请手动填写模型名称。" else "已获取 ${models.size} 个模型，请选择。"
                                                        showModels = models.isNotEmpty()
                                                    }
                                                }.onFailure { feedback = providerFailureCopy(it.message.orEmpty()); feedbackError = true }
                                            busy = ""
                                        }
                                    },
                                    modifier = Modifier.weight(1f),
                                    style = RailButtonStyle.TONAL,
                                    icon = if (busy == "models") "loader" else "list",
                                    compact = true,
                                    enabled = busy.isEmpty(),
                                )
                                RailButton(
                                    label = if (busy == "test") "正在连接…" else "连接并使用",
                                    onClick = {
                                        if (selected.key.isBlank() || selected.baseUrl.isBlank() || (selected.custom && selected.model.isBlank())) {
                                            feedback = if (selected.custom) "请先填写接口地址、API Key 和模型。" else "请先粘贴服务商的 API Key。"; feedbackError = true
                                        } else {
                                            busy = "test"; feedback = "正在连接 ${selected.label}，请稍候…"; feedbackError = false
                                            scope.launch {
                                                runCatching { withContext(Dispatchers.IO) {
                                                    val ready = if (selected.model.isBlank()) {
                                                        val catalog = client.models(selected)
                                                        if (catalog.has("ok") && !catalog.optBoolean("ok")) error(providerFailureCopy(catalog.optString("error")))
                                                        val array = catalog.optJSONArray("chat_models") ?: catalog.optJSONArray("models") ?: JSONArray()
                                                        val available = (0 until array.length()).mapNotNull { array.optString(it).takeIf(String::isNotBlank) }
                                                        selected.withModel(pickPresetModel(selected, available)
                                                            ?: if (available.isNotEmpty()) throw PresetModelSelectionRequired(available)
                                                            else error("没有找到可用的对话模型，请选择其他模型或检查账户权限。"))
                                                    } else selected
                                                    ready to client.test(ready)
                                                } }
                                                    .onSuccess { response ->
                                                        val (ready, probe) = response
                                                        val ok = probe.optBoolean("ok", false)
                                                        if (ok) {
                                                            val updated = updateConfig(configs, ready.id) { ready }
                                                            runCatching { repository.save(updated, ready.id, rememberKey, theme, thinkingCollapsed) }
                                                                .onSuccess {
                                                                    configs = updated; activeId = ready.id
                                                                    feedback = "连接成功，已保存配置。"; feedbackError = false
                                                                    onSaved()
                                                                }.onFailure { feedback = "连接成功，但配置未保存，请重试。"; feedbackError = true }
                                                        } else {
                                                            feedback = providerFailureCopy(probe.optString("error")); feedbackError = true
                                                        }
                                                    }.onFailure {
                                                        if (it is PresetModelSelectionRequired) {
                                                            models = it.available; showModels = true
                                                            feedback = "请选择要使用的对话模型，然后连接。"; feedbackError = false
                                                        } else { feedback = providerFailureCopy(it.message.orEmpty()); feedbackError = true }
                                                    }
                                                busy = ""
                                            }
                                        }
                                    },
                                    modifier = Modifier.weight(1f),
                                    style = RailButtonStyle.PRIMARY,
                                    icon = if (busy == "test") "loader" else "zap",
                                    compact = true,
                                    enabled = busy.isEmpty(),
                                )
                            }
                        }
                    }

                    if (feedback.isNotBlank()) {
                        SettingsFeedbackBanner(
                            message = feedback,
                            tone = when {
                                busy.isNotEmpty() -> RailTone.INFO
                                feedbackError -> RailTone.DANGER
                                else -> RailTone.POSITIVE
                            },
                            pillLabel = when {
                                busy.isNotEmpty() -> "处理中"
                                feedbackError -> "失败"
                                else -> "成功"
                            },
                            icon = when {
                                busy.isNotEmpty() -> "loader"
                                feedbackError -> "circle-x"
                                else -> "check"
                            },
                        )
                    }

                    RailDivider()
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 52.dp)
                            .clip(RoundedCornerShape(12.dp))
                            .toggleable(value = rememberKey, enabled = busy.isEmpty(), role = Role.Switch) { rememberKey = it }
                            .padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            BasicText("记住 API Key", style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
                            BasicText(
                                if (rememberKey) "密钥加密保存在当前设备。" else "本次运行仍可使用，关闭应用后需重新填写。",
                                style = RailTheme.captionStyle(),
                            )
                        }
                        Spacer(Modifier.width(12.dp))
                        SettingsSwitch(rememberKey, busy.isEmpty()) { rememberKey = it }
                    }

                    if (selected != null) {
                        RailDivider()
                        BasicText("模型输入类型", style = RailTheme.overlineStyle())
                        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                            BasicText("文字（必需）", Modifier.weight(1f), style = RailTheme.bodyStyle(RailTheme.inkSecondary))
                            SettingsSwitch(true, false) {}
                        }
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 52.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .toggleable(value = "image" in selected.inputTypes, enabled = busy.isEmpty(), role = Role.Switch) { enabled ->
                                    edit { it.copy(inputTypes = if (enabled) setOf("text", "image") else setOf("text")) }
                                }
                                .padding(vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                BasicText("图片", style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
                                BasicText("仅支持看图的模型开启；关闭时在设备上识别文字。", style = RailTheme.captionStyle())
                            }
                            Spacer(Modifier.width(12.dp))
                            SettingsSwitch("image" in selected.inputTypes, busy.isEmpty()) { enabled ->
                                edit { it.copy(inputTypes = if (enabled) setOf("text", "image") else setOf("text")) }
                            }
                        }
                        RailButton(
                            label = if (showAdvanced) "收起高级设置" else "高级设置",
                            onClick = { showAdvanced = !showAdvanced },
                            modifier = Modifier.fillMaxWidth(),
                            style = RailButtonStyle.GHOST,
                            icon = if (showAdvanced) "chevron-up" else "chevron-down",
                            compact = true,
                            enabled = busy.isEmpty(),
                        )
                        RailReveal(showAdvanced, spacing = 12.dp) {
                            Field("接口地址", selected.baseUrl, enabled = busy.isEmpty()) { value -> edit { it.withBaseUrl(value) } }
                            Field("模型", selected.model, enabled = busy.isEmpty()) { value -> edit { it.withModel(value) } }
                            Field("最大输出（可选）", selected.maxTokens?.toString().orEmpty(), enabled = busy.isEmpty()) { value -> edit { it.copy(maxTokens = value.toIntOrNull()) } }
                            Field("上下文窗口（可选）", selected.contextTokens?.toString().orEmpty(), enabled = busy.isEmpty()) { value -> edit { it.copy(contextTokens = value.toIntOrNull()) } }
                            SettingsDropdown(
                                label = "API 方言",
                                value = selected.api,
                                options = listOf("auto" to "自动识别", "chat_completions" to "Chat Completions", "responses" to "Responses"),
                                enabled = busy.isEmpty(),
                            ) { value -> edit { it.copy(api = value) } }
                            RailButton(
                                label = "删除此提供商",
                                onClick = {
                                    configs = configs.filterNot { it.id == selectedId }
                                    activeId = configs.firstOrNull()?.id.orEmpty(); selectedId = activeId; models = emptyList(); feedback = ""
                                },
                                modifier = Modifier.fillMaxWidth(),
                                style = RailButtonStyle.DANGER,
                                icon = "trash",
                                compact = true,
                                enabled = busy.isEmpty(),
                            )
                        }
                    }

                    RailDivider()
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        RailButton(
                            label = "配置向导",
                            onClick = { showSetupProviders = true },
                            modifier = Modifier.weight(1f),
                            style = if (configs.isEmpty()) RailButtonStyle.PRIMARY else RailButtonStyle.TONAL,
                            icon = "compass",
                            enabled = busy.isEmpty(),
                        )
                        RailButton(
                            label = "添加模型提供商",
                            onClick = { showProviders = true },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.OUTLINE,
                            icon = "plus",
                            enabled = busy.isEmpty(),
                        )
                    }
                }
            }

            // ---- 思考内容 ----
            RailSectionHeader("思考内容")
            RailCard(contentPadding = PaddingValues(4.dp)) {
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 56.dp)
                        .clip(RoundedCornerShape(14.dp))
                        .toggleable(value = thinkingCollapsed, enabled = busy.isEmpty(), role = Role.Switch) { thinkingCollapsed = it }
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    RailIconTile("settings", tone = RailTone.NEUTRAL, size = 36.dp, iconSize = 18.dp)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        BasicText("默认折叠思考内容", style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
                        BasicText("开启后，已完成回复中的思考内容默认收起。", style = RailTheme.captionStyle())
                    }
                    SettingsSwitch(thinkingCollapsed, busy.isEmpty()) { thinkingCollapsed = it }
                }
            }

            AssistantProfileSection(
                baseUrl = client.updateBaseUrl,
                onOpenPersonalityEditor = onOpenPersonalityEditor,
                onProfileChanged = onAssistantProfileChanged,
            )
            PersonalMemorySection(repository, client.updateBaseUrl)
            FuckCrSettingsSection(client.updateBaseUrl)
            UpdateSettingsSection(client, onOpenUrl)

            // ---- 外观 ----
            RailSectionHeader("外观")
            RailCard(contentPadding = PaddingValues(16.dp)) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    RailCardHeader(
                        title = "主题外观",
                        icon = if (RailTheme.dark) "moon" else "sun",
                        tone = RailTone.ACCENT,
                        subtitle = "切换浅色、深色或跟随系统设置。",
                    )
                    SettingsDropdown(
                        label = "主题",
                        value = theme,
                        options = listOf("auto" to "跟随系统", "light" to "浅色", "dark" to "深色"),
                    ) { value ->
                        theme = value; onThemeChanged(value)
                    }
                }
            }

            // ---- 关于与系统操作 ----
            RailSectionHeader("系统操作与关于")
            RailCard(contentPadding = PaddingValues(4.dp)) {
                RailListRow(
                    title = "分享应用",
                    icon = "share",
                    tone = RailTone.INFO,
                    subtitle = "推荐 RailFanAI 给车迷朋友",
                    onClick = { onShare("RailFanAI · 让铁路出行更简单") },
                )
                RailDivider(inset = 60.dp)
                RailListRow(
                    title = "导出设置",
                    icon = "file",
                    tone = RailTone.NEUTRAL,
                    subtitle = "导出服务商地址与模型摘要",
                    onClick = { onExport(configs.joinToString("\n") { "${it.label}: ${it.baseUrl} / ${it.model}" }) },
                )
                RailDivider(inset = 60.dp)
                RailListRow(
                    title = "复制帮助链接",
                    icon = "copy",
                    tone = RailTone.NEUTRAL,
                    subtitle = "github.com/Xiao-John/OpenRailFanAI",
                    onClick = { onCopy("https://github.com/Xiao-John/OpenRailFanAI") },
                )
                RailDivider(inset = 60.dp)
                RailListRow(
                    title = "查看帮助",
                    icon = "info",
                    tone = RailTone.INFO,
                    subtitle = "打开开源仓库与使用文档",
                    onClick = { onOpenUrl("https://github.com/Xiao-John/OpenRailFanAI") },
                )
            }
            Spacer(Modifier.height(12.dp))
        }
    }

    if (showSetupProviders) Dialog(onDismissRequest = { showSetupProviders = false }) {
        SettingsSheetDialog(
            title = "选择配置向导",
            subtitle = "选择你希望使用的服务商；各平台的配置进度分别保存。",
            icon = "compass",
            tone = RailTone.VIOLET,
        ) {
            val guideRows = providerSetupGuides()
            Column(Modifier.heightIn(max = 380.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                guideRows.forEach { provider ->
                    val progress = remember(provider.id, setupRevision) { repository.providerSetupProgress(provider.id) }
                    val helpText = providerPresetHelp(provider.id)?.description
                    RailListRow(
                        title = "${provider.name}${if (progress != null) " · 继续配置" else ""}",
                        icon = "sparkles",
                        tone = if (progress != null) RailTone.ACCENT else RailTone.VIOLET,
                        subtitle = helpText,
                        modifier = Modifier.clip(RoundedCornerShape(14.dp)).background(RailTheme.surfaceVariant),
                        onClick = {
                            showSetupProviders = false
                            setupProviderId = provider.id
                        },
                    )
                }
                if (catalogLoading) {
                    RailStatusPill("正在加载服务商…", tone = RailTone.INFO, icon = "loader")
                }
                if (guideRows.isEmpty() || catalogError.isNotBlank()) {
                    RailButton("重新加载服务商", { loadCatalog() }, Modifier.fillMaxWidth(), style = RailButtonStyle.TONAL, icon = "refresh", enabled = !catalogLoading)
                }
            }
            RailButton("取消", { showSetupProviders = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }

    setupProviderId?.let { providerId ->
        val guide = providerSetupGuide(providerId)
        val official = configs.firstOrNull { it.id == providerId && providerPresetHelp(it) != null }
            ?: presets.firstOrNull { it.id == providerId && providerPresetHelp(it) != null }
        if (guide != null) key(providerId) {
            ProviderSetupWizard(repository, client, official, guide, repository.rememberKeyForProvider(providerId),
                onPaste = onPaste, onCopy = onCopy, onOpenUrl = onOpenSetupUrl,
                onDismiss = { setupProviderId = null; setupRevision++ },
                onReloadCatalog = { loadCatalog() },
                onConnectAndSave = { ready, remember ->
                    val updated = if (configs.any { it.id == ready.id }) updateConfig(configs, ready.id) { ready } else configs + ready
                    repository.saveProviderConfiguration(ready, remember, theme, thinkingCollapsed)
                    configs = updated; activeId = ready.id; selectedId = ready.id; rememberKey = remember
                    onKeyEdited()
                },
                onFinished = { setupProviderId = null; setupRevision++; onSaved() },
            )
        }
    }

    if (showProviders) Dialog(onDismissRequest = { showProviders = false }) {
        SettingsSheetDialog(
            title = "选择提供商",
            subtitle = "选择你已有账户的服务商；预设会自动填写连接信息。",
            icon = "sparkles",
            tone = RailTone.VIOLET,
        ) {
            val providerRows = (presets + configs).distinctBy { it.id }
            Column(Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                providerRows.forEach { preset ->
                    val isActive = preset.id == activeId
                    val itemShape = RoundedCornerShape(14.dp)
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 52.dp)
                            .clip(itemShape)
                            .background(if (isActive) RailTheme.accentContainer.copy(alpha = if (RailTheme.dark) 0.55f else 0.65f) else RailTheme.surfaceVariant)
                            .clickable(role = Role.Button) { selectProvider(configs.firstOrNull { it.id == preset.id } ?: preset) }
                            .padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            BasicText(
                                preset.label,
                                style = RailTheme.bodyStyle().copy(fontWeight = if (isActive) FontWeight.SemiBold else FontWeight.Medium),
                            )
                            providerPresetHelp(preset)?.let { help ->
                                BasicText(help.description, style = RailTheme.captionStyle())
                            }
                        }
                        if (isActive) ProviderActiveDot()
                    }
                }
                if (catalogLoading) {
                    RailStatusPill("正在加载提供商…", tone = RailTone.INFO, icon = "loader")
                }
                if (catalogError.isNotBlank()) {
                    BasicText(catalogError, Modifier.padding(4.dp), style = RailTheme.captionStyle())
                    RailButton("重新加载", { loadCatalog() }, style = RailButtonStyle.GHOST, icon = "refresh", compact = true, enabled = !catalogLoading)
                }
            }
            if (providerRows.size > 4) {
                BasicText(
                    "列表可上下滑动查看更多",
                    Modifier.fillMaxWidth(),
                    style = RailTheme.captionStyle().copy(textAlign = TextAlign.Center),
                )
            }
            RailButton(
                label = "添加自定义提供商",
                onClick = {
                    selectProvider(ProviderConfig("custom-${System.currentTimeMillis().toString(36)}", "自定义提供商", "", "", custom = true))
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.PRIMARY,
                icon = "plus",
            )
            RailButton("取消", { showProviders = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }

    if (showModels) Dialog(onDismissRequest = { showModels = false }) {
        SettingsSheetDialog(title = "选择模型", icon = "list", tone = RailTone.ACCENT) {
            Column(Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                models.forEach { model ->
                    val isSelected = selected?.model == model
                    RailListRow(
                        title = model,
                        modifier = Modifier.clip(RoundedCornerShape(14.dp))
                            .background(if (isSelected) RailTheme.accentContainer.copy(alpha = 0.5f) else RailTheme.surfaceVariant),
                        onClick = { edit { it.withModel(model) }; showModels = false },
                        trailing = {
                            if (isSelected) RailIcon("check", Modifier.size(18.dp), RailTheme.accent)
                        },
                    )
                }
            }
            RailButton("取消", { showModels = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }
}

@Composable
internal fun SettingsSheetDialog(
    title: String,
    subtitle: String = "",
    icon: String? = null,
    tone: RailTone = RailTone.ACCENT,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    val shape = RoundedCornerShape(24.dp)
    Column(
        modifier.fillMaxWidth()
            .railElevation(shape, level = 2)
            .clip(shape)
            .background(RailTheme.surfaceRaised)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        RailCardHeader(
            title = title,
            icon = icon,
            tone = tone,
            subtitle = subtitle.takeIf { it.isNotBlank() },
        )
        content()
    }
}

@Composable
private fun SettingsFeedbackBanner(message: String, tone: RailTone, pillLabel: String, icon: String) {
    val (bg, fg) = tone.colors()
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(bg.copy(alpha = if (RailTheme.dark) 0.55f else 0.7f))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        RailStatusPill(pillLabel, tone = tone, icon = icon)
        BasicText(message, style = RailTheme.cardBodyStyle(fg))
    }
}

@Composable
internal fun SettingsCard(title: String, subtitle: String, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    RailCard(modifier = modifier.fillMaxWidth().railEntrance(), contentPadding = PaddingValues(16.dp)) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailCardHeader(title = title, subtitle = subtitle.takeIf { it.isNotBlank() })
            content()
        }
    }
}

@Composable
internal fun Field(
    label: String,
    value: String,
    password: Boolean = false,
    enabled: Boolean = true,
    trailingAction: String? = null,
    onTrailingAction: (() -> Unit)? = null,
    multiline: Boolean = false,
    onChange: (String) -> Unit,
) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            BasicText(label, Modifier.weight(1f), style = RailTheme.labelStyle(RailTheme.inkSecondary))
            if (trailingAction != null && onTrailingAction != null) {
                RailButton(
                    label = trailingAction,
                    onClick = onTrailingAction,
                    style = RailButtonStyle.GHOST,
                    icon = if (trailingAction == "粘贴") "clipboard" else null,
                    compact = true,
                    enabled = enabled,
                )
            }
        }
        val fieldShape = RoundedCornerShape(RailTheme.controlRadius)
        BasicTextField(
            value = value,
            onValueChange = onChange,
            modifier = Modifier.fillMaxWidth()
                .heightIn(min = 52.dp)
                .clip(fieldShape)
                .background(RailTheme.surfaceVariant)
                .padding(horizontal = 14.dp, vertical = 14.dp)
                .semantics { contentDescription = if (password) "${label}输入框" else "$label 输入框" },
            enabled = enabled,
            singleLine = !multiline,
            minLines = if (multiline) 3 else 1,
            maxLines = if (multiline) 6 else 1,
            textStyle = RailTheme.bodyStyle(if (enabled) RailTheme.inkPrimary else RailTheme.inkTertiary),
            cursorBrush = SolidColor(RailTheme.accent),
            visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
            decorationBox = { inner ->
                Box {
                    if (value.isEmpty()) {
                        BasicText(
                            if (password) "填写 API Key" else "填写$label",
                            style = RailTheme.bodyStyle(RailTheme.inkTertiary),
                        )
                    }
                    inner()
                }
            },
        )
    }
}

@Composable
internal fun SettingsButton(text: String, modifier: Modifier = Modifier, primary: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    val label = if (text.startsWith("＋ ")) text.removePrefix("＋ ") else text
    val icon = if (text.startsWith("＋ ")) "plus" else null
    RailButton(
        label = label,
        onClick = onClick,
        modifier = modifier,
        style = if (primary) RailButtonStyle.PRIMARY else RailButtonStyle.TONAL,
        icon = icon,
        enabled = enabled,
    )
}

private fun updateConfig(configs: List<ProviderConfig>, id: String, transform: (ProviderConfig) -> ProviderConfig): List<ProviderConfig> =
    configs.map { if (it.id == id) transform(it) else it }

@Composable
private fun ProviderActiveDot() {
    Box(
        Modifier.size(10.dp)
            .clip(CircleShape)
            .background(RailTheme.positive)
            .semantics { contentDescription = "当前提供商" },
    )
}

/** 父行提供开关语义和点击；滑块接受拖动，禁用状态同时阻止两种操作。 */
@Composable
internal fun SettingsSwitch(checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    val progress by animateFloatAsState(if (checked) 1f else 0f, tween(180, easing = FastOutSlowInEasing), label = "remember-key-switch")
    val offTrack = if (RailTheme.dark) RailTheme.outlineStrong else Color(0xFFD2D8E0)
    val trackColor by animateColorAsState(if (checked) RailTheme.accentFill else offTrack, tween(180), label = "switch-track")
    var drag by remember { mutableFloatStateOf(0f) }
    val dragThreshold = with(LocalDensity.current) { 6.dp.toPx() }
    Canvas(
        Modifier.size(52.dp, 44.dp)
            .testTag("remember-key-switch")
            .draggable(
                state = rememberDraggableState { drag += it },
                orientation = Orientation.Horizontal,
                enabled = enabled,
                onDragStarted = { drag = 0f },
                onDragStopped = {
                    if (drag > dragThreshold) onChange(true) else if (drag < -dragThreshold) onChange(false)
                },
            ),
    ) {
        val trackHeight = 32.dp.toPx()
        val top = (size.height - trackHeight) / 2f
        val alpha = if (enabled) 1f else 0.42f
        drawRoundRect(
            color = trackColor.copy(alpha = trackColor.alpha * alpha),
            topLeft = Offset(0f, top),
            size = androidx.compose.ui.geometry.Size(size.width, trackHeight),
            cornerRadius = CornerRadius(trackHeight / 2f),
        )
        val thumbRadius = 13.dp.toPx()
        val travelStart = 16.dp.toPx()
        val travelEnd = size.width - 16.dp.toPx()
        val cx = travelStart + progress * (travelEnd - travelStart)
        val cy = size.height / 2f
        // Soft thumb drop shadow in light mode
        if (!RailTheme.dark) {
            drawCircle(
                color = Color(0x220D1321),
                radius = thumbRadius,
                center = Offset(cx, cy + 1.dp.toPx()),
            )
        }
        drawCircle(
            color = Color.White.copy(alpha = if (enabled) 1f else 0.78f),
            radius = thumbRadius,
            center = Offset(cx, cy),
        )
    }
}

@Composable
private fun SettingsDropdown(
    label: String,
    value: String,
    options: List<Pair<String, String>>,
    enabled: Boolean = true,
    onSelect: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    val dropdownShape = RoundedCornerShape(RailTheme.controlRadius)
    Column(
        Modifier.fillMaxWidth()
            .clip(dropdownShape)
            .background(RailTheme.surfaceVariant),
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 52.dp)
                .clip(dropdownShape)
                .clickable(enabled = enabled, role = Role.Button) { expanded = !expanded }
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            BasicText(
                "$label：${options.firstOrNull { it.first == value }?.second ?: value}",
                Modifier.weight(1f),
                style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium),
            )
            RailIcon(if (expanded) "chevron-up" else "chevron-down", Modifier.size(18.dp), RailTheme.inkSecondary)
        }
        RailReveal(expanded) {
            Column(Modifier.padding(start = 6.dp, end = 6.dp, bottom = 6.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                RailDivider(Modifier.padding(bottom = 4.dp))
                options.forEach { (id, text) ->
                    val isSelected = id == value
                    val rowShape = RoundedCornerShape(10.dp)
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 48.dp)
                            .clip(rowShape)
                            .background(if (isSelected) RailTheme.accentContainer.copy(alpha = if (RailTheme.dark) 0.55f else 0.75f) else Color.Transparent)
                            .clickable(enabled = enabled, role = Role.Button) { onSelect(id); expanded = false }
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        BasicText(
                            text,
                            Modifier.weight(1f),
                            style = RailTheme.bodyStyle(if (isSelected) RailTheme.accentOnContainer else RailTheme.inkPrimary)
                                .copy(fontWeight = if (isSelected) FontWeight.SemiBold else FontWeight.Normal),
                        )
                        if (isSelected) RailIcon("check", Modifier.size(18.dp), RailTheme.accent)
                    }
                }
            }
        }
    }
}
