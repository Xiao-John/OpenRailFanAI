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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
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
import androidx.compose.ui.graphics.graphicsLayer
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
    val discovery = remember(client.updateBaseUrl) { ProviderModelDiscovery(configs) }
    var feedback by remember { mutableStateOf("") }
    var feedbackError by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf("") }
    var catalogLoading by remember { mutableStateOf(false) }
    var catalogError by remember { mutableStateOf("") }
    var showProviders by remember { mutableStateOf(false) }
    var setupProviderId by remember { mutableStateOf<String?>(null) }
    var showSetupProviders by remember { mutableStateOf(false) }
    var setupRevision by remember { mutableStateOf(0) }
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
        feedback = ""
        showProviders = false
    }
    fun edit(transform: (ProviderConfig) -> ProviderConfig) {
        configs = updateConfig(configs, selectedId) { previous ->
            transform(previous).also { if (it.key != previous.key) discovery.keyChanged(it) }
        }
        feedback = ""
    }
    val selected = configs.firstOrNull { it.id == selectedId }

    // Only connection identity invalidates the catalog. Model selection and text edits stay independent.
    val modelSession = remember(discovery, showEditor, selectedId, selected?.key, selected?.baseUrl,
        selected?.api, selected?.custom) { Any() }
    var choices by remember(modelSession) { mutableStateOf(ModelChoices()) }
    var showModels by remember(modelSession) { mutableStateOf(false) }
    var refresh by remember(modelSession) { mutableIntStateOf(0) }
    LaunchedEffect(modelSession, refresh) {
        val target = selected?.takeIf { showEditor } ?: return@LaunchedEffect
        val manual = refresh > 0
        choices = discovery.discover(client, target, manual) {
            choices = ModelChoices(loading = true, message = "正在检测可用模型…")
        }
        if (manual && choices.all.isNotEmpty() && busy.isEmpty()) showModels = true
    }

    var savedConfigs by remember { mutableStateOf(configs) }
    var savedActiveId by remember { mutableStateOf(activeId) }
    var savedRememberKey by remember { mutableStateOf(rememberKey) }
    val dirty = configs != savedConfigs || activeId != savedActiveId || rememberKey != savedRememberKey

    fun saveAll() {
        val current = configs.firstOrNull { it.id == activeId }
        if (configs.isNotEmpty() && (current == null || current.model.isBlank() || current.baseUrl.isBlank() || current.key.isBlank())) {
            feedback = "请填写接口地址、API Key 和模型后保存。"
            feedbackError = true
            showEditor = true
            selectedId = activeId
        } else {
            runCatching { repository.save(configs, activeId, rememberKey, theme, thinkingCollapsed) }
                .onSuccess {
                    savedConfigs = configs; savedActiveId = activeId; savedRememberKey = rememberKey
                    onSaved()
                }
                .onFailure { feedback = "设置保存失败，请重试。"; feedbackError = true }
        }
    }

    fun connect(target: ProviderConfig) {
        if (target.model.isBlank() && choices.all.isNotEmpty()) {
            showModels = true
            return
        }
        if (target.key.isBlank() || target.baseUrl.isBlank() || (target.custom && target.model.isBlank())) {
            feedback = if (target.custom) "请先填写接口地址、API Key 和模型。" else "请先粘贴服务商的 API Key。"; feedbackError = true
            return
        }
        busy = "test"; feedback = "正在连接 ${target.label}…"; feedbackError = false
        scope.launch {
            runCatching { withContext(Dispatchers.IO) {
                val ready = if (target.model.isBlank()) {
                    val catalog = client.models(target)
                    if (catalog.has("ok") && !catalog.optBoolean("ok")) error(providerFailureCopy(catalog.optString("error")))
                    val available = modelChoices(catalog, target.key).chat
                    target.withModel(pickPresetModel(target, available)
                        ?: if (available.isNotEmpty()) throw PresetModelSelectionRequired(available)
                        else error("没有找到可用的对话模型，请选择其他模型或检查账户权限。"))
                } else target
                ready to client.test(ready)
            } }
                .onSuccess { response ->
                    val (ready, probe) = response
                    if (probe.optBoolean("ok", false)) {
                        val updated = updateConfig(configs, ready.id) { ready }
                        runCatching { repository.save(updated, ready.id, rememberKey, theme, thinkingCollapsed) }
                            .onSuccess {
                                configs = updated; activeId = ready.id
                                savedConfigs = updated; savedActiveId = ready.id; savedRememberKey = rememberKey
                                feedback = "已连接，配置已保存。"; feedbackError = false
                                onSaved()
                            }.onFailure { feedback = "连接成功，但配置未保存，请重试。"; feedbackError = true }
                    } else {
                        feedback = providerFailureCopy(probe.optString("error")); feedbackError = true
                    }
                }.onFailure {
                    if (it is PresetModelSelectionRequired) {
                        choices = ModelChoices(chat = it.available); showModels = true
                        feedback = "请选择要使用的对话模型，然后再次连接。"; feedbackError = false
                    } else { feedback = providerFailureCopy(it.message.orEmpty()); feedbackError = true }
                }
            busy = ""
        }
    }

    Column(Modifier.fillMaxWidth().background(RailTheme.canvas)) {
        RailTopBar(
            title = "设置",
            modifier = Modifier.padding(start = 8.dp, end = 16.dp, top = 4.dp, bottom = 4.dp),
            onBack = { if (busy.isEmpty()) onBack() },
            actions = {
                androidx.compose.animation.AnimatedVisibility(
                    dirty,
                    enter = androidx.compose.animation.fadeIn(tween(160)) + androidx.compose.animation.scaleIn(tween(200), initialScale = 0.9f),
                    exit = androidx.compose.animation.fadeOut(tween(120)) + androidx.compose.animation.scaleOut(tween(120), targetScale = 0.9f),
                ) {
                    RailButton(
                        label = "保存",
                        onClick = { saveAll() },
                        style = RailButtonStyle.PRIMARY,
                        compact = true,
                        enabled = busy.isEmpty(),
                    )
                }
            },
        )
        Column(
            Modifier.weight(1f).verticalScroll(rememberScrollState())
                .railEntrance()
                .padding(horizontal = RailTheme.gutter)
                .padding(top = 4.dp, bottom = 32.dp),
            verticalArrangement = Arrangement.spacedBy(20.dp),
        ) {
            // ---- 模型服务 ----
            RailGroup(
                title = "模型服务",
                footer = if (configs.isEmpty()) null
                    else if (rememberKey) "API Key 加密保存在本机，仅用于直连服务商。" else "API Key 仅在本次运行中使用，关闭应用后需重新填写。",
            ) {
                if (configs.isEmpty()) {
                    Column(
                        Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailIconTile("sparkles", tone = RailTone.ACCENT, size = 52.dp, iconSize = 24.dp)
                        BasicText("连接一个模型服务", style = RailTheme.titleStyle())
                        BasicText(
                            "只需一个 API Key。向导会一步步带你申请并填好。",
                            style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(textAlign = TextAlign.Center),
                        )
                        Spacer(Modifier.height(4.dp))
                        RailButton("开始配置", { showSetupProviders = true }, Modifier.fillMaxWidth(), icon = "compass", enabled = busy.isEmpty())
                        RailButton("手动添加", { showProviders = true }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST, enabled = busy.isEmpty())
                    }
                }
                configs.forEachIndexed { index, provider ->
                    val isActive = provider.id == activeId
                    val editing = showEditor && provider.id == selectedId
                    if (index > 0) RailGroupDivider()
                    RailGroupRow(
                        title = provider.label,
                        subtitle = provider.model.ifBlank { "连接时自动选择模型" },
                        icon = if (isActive) "check" else "sparkles",
                        iconTint = if (isActive) RailTheme.accent else RailTheme.inkTertiary,
                        titleColor = RailTheme.inkPrimary,
                        tag = "provider-card-${provider.id}",
                        onClick = if (busy.isEmpty()) ({
                            if (provider.id == activeId) {
                                selectedId = provider.id
                                showEditor = !editing
                                showAdvanced = provider.custom && !editing
                            } else {
                                activeId = provider.id; selectedId = provider.id
                                rememberKey = repository.rememberKeyForProvider(provider.id)
                                showEditor = false; showAdvanced = false
                                feedback = ""
                                onKeyEdited()
                            }
                        }) else null,
                        trailing = {
                            Box(
                                Modifier.size(44.dp).clip(CircleShape)
                                    .clickable(enabled = busy.isEmpty(), role = Role.Button) {
                                        selectedId = provider.id
                                        showEditor = !editing
                                        showAdvanced = provider.custom && !editing
                                    }
                                    .semantics { contentDescription = if (editing) "收起${provider.label}" else "编辑${provider.label}" }
                                    .testTag("provider-edit-${provider.id}"),
                                contentAlignment = Alignment.Center,
                            ) {
                                val rotation by animateFloatAsState(if (editing) 90f else 0f, tween(200, easing = FastOutSlowInEasing), label = "provider-chevron")
                                RailIcon("chevron", Modifier.size(16.dp).graphicsLayer { rotationZ = rotation }, RailTheme.inkTertiary)
                            }
                        },
                    )
                    RailReveal(editing && selected != null, spacing = 14.dp, modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = if (editing) 16.dp else 0.dp)) {
                        if (selected != null && provider.id == selected.id) ProviderEditor(
                            selected = selected,
                            busy = busy,
                            keyError = keyError,
                            rememberKey = rememberKey,
                            showAdvanced = showAdvanced,
                            onToggleAdvanced = { showAdvanced = !showAdvanced },
                            onRememberKey = { rememberKey = it },
                            onEdit = { transform -> edit(transform) },
                            onKeyEdited = onKeyEdited,
                            onPaste = {
                                val pasted = onPaste().trim().lineSequence().firstOrNull().orEmpty()
                                if (pasted.isNotBlank()) { onKeyEdited(); edit { it.copy(key = pasted) } }
                                feedback = if (pasted.isBlank()) "剪贴板里没有内容，请手动输入密钥。" else ""
                                feedbackError = pasted.isBlank()
                            },
                            onOpenGuide = { help ->
                                if (providerSetupGuide(selected.id) != null) setupProviderId = selected.id else onOpenUrl(help.guideUrl)
                            },
                            choices = choices,
                            onSelectModel = { if (choices.all.isEmpty()) refresh++ else showModels = true },
                            onRefreshModels = { refresh++ },
                            onConnect = { connect(selected) },
                            onDelete = {
                                configs = configs.filterNot { it.id == selectedId }
                                activeId = configs.firstOrNull()?.id.orEmpty(); selectedId = activeId
                                feedback = ""; showEditor = false
                            },
                        )
                    }
                }
                RailReveal(feedback.isNotBlank(), modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp)) {
                    SettingsFeedbackBanner(
                        message = feedback,
                        tone = when {
                            busy.isNotEmpty() -> RailTone.INFO
                            feedbackError -> RailTone.DANGER
                            else -> RailTone.POSITIVE
                        },
                        icon = when {
                            busy.isNotEmpty() -> "loader"
                            feedbackError -> "circle-x"
                            else -> "check"
                        },
                    )
                }
                if (configs.isNotEmpty()) {
                    RailGroupDivider()
                    RailGroupRow(
                        title = "添加服务商",
                        icon = "plus",
                        iconTint = RailTheme.accent,
                        titleColor = RailTheme.accent,
                        onClick = if (busy.isEmpty()) ({ showProviders = true }) else null,
                        trailing = {},
                    )
                    RailGroupDivider()
                    RailGroupRow(
                        title = "配置向导",
                        subtitle = "按步骤申请并填写密钥",
                        icon = "compass",
                        onClick = if (busy.isEmpty()) ({ showSetupProviders = true }) else null,
                    )
                }
            }

            // ---- 对话 ----
            RailGroup(title = "对话") {
                SettingsSwitchRow(
                    title = "自动折叠思考过程",
                    subtitle = "回复完成后收起思考内容，需要时再展开",
                    icon = "sparkles",
                    checked = thinkingCollapsed,
                    enabled = busy.isEmpty(),
                ) {
                    thinkingCollapsed = it
                    runCatching { repository.setThinkingCollapsed(it) }
                }
            }

            // ---- 外观 ----
            RailGroup(title = "外观") {
                Column(Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
                    RailSegmented(
                        options = listOf("auto" to "跟随系统", "light" to "浅色", "dark" to "深色"),
                        selected = theme,
                        onSelect = { value ->
                            theme = value
                            runCatching { repository.setTheme(value) }
                            onThemeChanged(value)
                        },
                    )
                }
            }

            FuckCrSettingsSection(client.updateBaseUrl)
            UpdateSettingsSection(client, onOpenUrl)

            // ---- 关于 ----
            RailGroup(title = "关于") {
                RailGroupRow(
                    title = "帮助与文档",
                    icon = "book",
                    onClick = { onOpenUrl("https://github.com/Xiao-John/OpenRailFanAI") },
                    trailing = { RailIcon("arrow-up-right", Modifier.size(16.dp), RailTheme.inkTertiary) },
                )
                RailGroupDivider()
                RailGroupRow(
                    title = "分享给车迷朋友",
                    icon = "share",
                    onClick = { onShare("OpenRailFanAI · 让铁路出行更简单\nhttps://github.com/Xiao-John/OpenRailFanAI") },
                )
                RailGroupDivider()
                RailGroupRow(
                    title = "导出配置摘要",
                    subtitle = "服务商与模型，不含密钥",
                    icon = "file",
                    onClick = { onExport(configs.joinToString("\n") { "${it.label}: ${it.baseUrl} / ${it.model}" }) },
                )
            }
            BasicText(
                "OpenRailFanAI · 开源铁路助手",
                Modifier.fillMaxWidth(),
                style = RailTheme.captionStyle(RailTheme.inkTertiary).copy(textAlign = TextAlign.Center),
            )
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
            var showAll by remember(modelSession) { mutableStateOf(choices.chat.isEmpty()) }
            val models = if (showAll) choices.all else choices.chat
            if (choices.chat.isNotEmpty() && choices.chat != choices.all) {
                RailButton(if (showAll) "只看候选对话模型" else "显示全部 ${choices.all.size} 个模型",
                    { showAll = !showAll }, style = RailButtonStyle.GHOST, compact = true)
            }
            LazyColumn(Modifier.heightIn(max = 360.dp).weight(1f, fill = false), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                items(models, key = { it }) { model ->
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
private fun SettingsFeedbackBanner(message: String, tone: RailTone, icon: String) {
    val (bg, fg) = tone.colors()
    Row(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(bg.copy(alpha = if (RailTheme.dark) 0.55f else 0.8f))
            .padding(horizontal = 14.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        RailIcon(icon, Modifier.size(16.dp), fg)
        BasicText(message, Modifier.weight(1f), style = RailTheme.cardBodyStyle(fg))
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

/** Inline editor for one provider, revealed under its row. */
@Composable
private fun ProviderEditor(
    selected: ProviderConfig,
    busy: String,
    keyError: Boolean,
    rememberKey: Boolean,
    showAdvanced: Boolean,
    onToggleAdvanced: () -> Unit,
    onRememberKey: (Boolean) -> Unit,
    onEdit: ((ProviderConfig) -> ProviderConfig) -> Unit,
    onKeyEdited: () -> Unit,
    onPaste: () -> Unit,
    onOpenGuide: (ProviderPresetHelp) -> Unit,
    choices: ModelChoices,
    onSelectModel: () -> Unit,
    onRefreshModels: () -> Unit,
    onConnect: () -> Unit,
    onDelete: () -> Unit,
) {
    val idle = busy.isEmpty()
    if (selected.custom) {
        Field("名称", selected.label, enabled = idle) { value -> onEdit { it.copy(label = value) } }
    }
    providerPresetHelp(selected)?.let { help ->
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(RailTheme.controlRadius))
                .background(RailTheme.accentContainer.copy(alpha = if (RailTheme.dark) 0.5f else 0.6f))
                .clickable(enabled = idle, role = Role.Button) { onOpenGuide(help) }
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            RailIcon("compass", Modifier.size(18.dp), RailTheme.accentOnContainer)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                BasicText("还没有密钥？打开向导", style = RailTheme.labelStyle(RailTheme.accentOnContainer).copy(fontWeight = FontWeight.SemiBold))
                BasicText(help.description, maxLines = 2, overflow = TextOverflow.Ellipsis, style = RailTheme.captionStyle(RailTheme.inkSecondary))
            }
            RailIcon("chevron", Modifier.size(16.dp), RailTheme.accentOnContainer)
        }
    }
    Field(
        label = "API Key",
        value = selected.key,
        password = true,
        enabled = idle,
        trailingAction = "粘贴",
        onTrailingAction = onPaste,
    ) { value -> onKeyEdited(); onEdit { it.copy(key = value.trim()) } }
    if (keyError) RailStatusPill("密钥无效，请检查后重试", tone = RailTone.DANGER, icon = "circle-x")

    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        RailGroupRowCompact(
            title = "模型",
            value = selected.model.ifBlank { if (choices.all.isEmpty()) "选择模型" else "点击选择" },
            enabled = idle && !choices.loading,
            loading = choices.loading,
            onClick = onSelectModel,
            modifier = Modifier.weight(1f).testTag("settings-model-picker"),
        )
        RailButton("刷新", onRefreshModels, style = RailButtonStyle.GHOST, compact = true,
            enabled = idle && !choices.loading, tag = "settings-model-refresh")
    }
    if (choices.message.isNotBlank()) {
        BasicText(choices.message, Modifier.testTag("settings-model-status"), style = RailTheme.captionStyle())
    }
    if (choices.manualInput && !showAdvanced) {
        Field("模型名称", selected.model, enabled = idle) { value -> onEdit { it.withModel(value) } }
    }
    RailButton(
        label = if (busy == "test") "正在连接…" else "连接并使用",
        onClick = onConnect,
        modifier = Modifier.fillMaxWidth(),
        style = RailButtonStyle.PRIMARY,
        icon = if (busy == "test") "loader" else "zap",
        enabled = idle,
    )
    RailDivider()
    SettingsSwitchRow("记住 API Key", "加密保存在本机", null, rememberKey, idle, compact = true, onChange = onRememberKey)
    SettingsSwitchRow(
        "支持图片输入", "关闭时在本机识别图中文字后发送", null,
        "image" in selected.inputTypes, idle, compact = true,
    ) { enabled -> onEdit { it.copy(inputTypes = if (enabled) setOf("text", "image") else setOf("text")) } }
    Row(
        Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp))
            .clickable(enabled = idle, role = Role.Button, onClick = onToggleAdvanced),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicText("高级选项", Modifier.weight(1f), style = RailTheme.labelStyle(RailTheme.inkSecondary))
        val rotation by animateFloatAsState(if (showAdvanced) 180f else 0f, tween(200), label = "adv-chevron")
        RailIcon("chevron-down", Modifier.size(16.dp).graphicsLayer { rotationZ = rotation }, RailTheme.inkTertiary)
    }
    RailReveal(showAdvanced, spacing = 12.dp) {
        Field("接口地址", selected.baseUrl, enabled = idle) { value -> onEdit { it.withBaseUrl(value) } }
        Field("模型名称", selected.model, enabled = idle) { value -> onEdit { it.withModel(value) } }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(Modifier.weight(1f)) { Field("最大输出", selected.maxTokens?.toString().orEmpty(), enabled = idle) { value -> onEdit { it.copy(maxTokens = value.toIntOrNull()) } } }
            Box(Modifier.weight(1f)) { Field("上下文窗口", selected.contextTokens?.toString().orEmpty(), enabled = idle) { value -> onEdit { it.copy(contextTokens = value.toIntOrNull()) } } }
        }
        BasicText("接口协议", style = RailTheme.labelStyle(RailTheme.inkSecondary))
        RailSegmented(
            options = listOf("auto" to "自动", "chat_completions" to "Chat", "responses" to "Responses"),
            selected = selected.api,
            onSelect = { value -> onEdit { it.copy(api = value) } },
            enabled = idle,
        )
        RailButton("移除此服务商", onDelete, Modifier.fillMaxWidth(), style = RailButtonStyle.DANGER, icon = "trash", compact = true, enabled = idle)
    }
}

@Composable
private fun RailGroupRowCompact(title: String, value: String, enabled: Boolean, loading: Boolean, onClick: () -> Unit, modifier: Modifier) {
    Row(
        modifier.fillMaxWidth().heightIn(min = 52.dp).clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(RailTheme.surfaceVariant)
            .clickable(enabled = enabled, role = Role.Button, onClick = onClick)
            .semantics { contentDescription = "选择模型，当前 $value" }
            .padding(horizontal = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        BasicText(title, style = RailTheme.labelStyle(RailTheme.inkSecondary))
        BasicText(value, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis,
            style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium, textAlign = TextAlign.End))
        RailIcon(if (loading) "loader" else "chevron", Modifier.size(16.dp), RailTheme.inkTertiary)
    }
}

/** Whole-row switch: tap anywhere on the row toggles. */
@Composable
internal fun SettingsSwitchRow(
    title: String,
    subtitle: String?,
    icon: String?,
    checked: Boolean,
    enabled: Boolean,
    compact: Boolean = false,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = if (compact) 48.dp else 56.dp)
            .testTag("settings-switch-row-$title")
            .clip(RoundedCornerShape(12.dp))
            .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onChange)
            .padding(horizontal = if (compact) 0.dp else 16.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        if (icon != null) RailRowGlyph(icon)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            BasicText(title, style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
            if (!subtitle.isNullOrBlank()) BasicText(subtitle, style = RailTheme.captionStyle())
        }
        SettingsSwitch(checked, enabled, onChange)
    }
}
