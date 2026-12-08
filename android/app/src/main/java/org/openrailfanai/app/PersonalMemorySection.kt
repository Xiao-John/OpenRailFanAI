package org.openrailfanai.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject

private val KIND_OPTIONS = listOf(
    "preference" to "偏好",
    "profile" to "资料",
    "plan" to "计划",
    "note" to "备注",
)

@Composable
internal fun PersonalMemorySection(
    settings: MainSettingsRepository,
    baseUrl: String,
    sessionId: String? = null,
    assistantName: String = "叶芃",
    onSettingsChanged: ((Boolean) -> Unit)? = null,
) {
    val context = LocalContext.current
    val repo = remember(baseUrl) { MemoryV2Repository(baseUrl) }
    val profileRepo = remember(baseUrl) { AssistantProfileRepository(baseUrl) }
    val scope = rememberCoroutineScope()

    var personalityInput by remember { mutableStateOf("") }
    var refiningPersonality by remember { mutableStateOf(false) }
    var personalityStatus by remember { mutableStateOf("") }
    var personalityError by remember { mutableStateOf(false) }

    var enabled by remember { mutableStateOf(false) }
    var advancedEnabled by remember { mutableStateOf(false) }
    var crossSessionEnabled by remember { mutableStateOf(false) }
    var automaticStatus by remember { mutableStateOf<JSONObject?>(null) }
    var revision by remember { mutableStateOf(0L) }
    var records by remember { mutableStateOf<List<MemoryRecordItem>?>(null) }
    var includeArchived by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }

    var draftKind by remember { mutableStateOf("preference") }
    var draftText by remember { mutableStateOf("") }
    var draftExpires by remember { mutableStateOf("") }

    var message by remember { mutableStateOf("") }
    var summary by remember { mutableStateOf("") }
    var summaryRevision by remember { mutableStateOf<Long?>(null) }
    var loadingSummary by remember { mutableStateOf(false) }
    var confirmSummary by remember { mutableStateOf(false) }
    var confirmClear by remember { mutableStateOf(false) }
    var showRecords by remember { mutableStateOf(false) }
    var editingRecord by remember { mutableStateOf<MemoryRecordItem?>(null) }

    var summaryJob by remember { mutableStateOf<Job?>(null) }
    var generation by remember { mutableStateOf(0L) }

    fun invalidateSummary() {
        generation++
        repo.cancelSummary()
        summaryJob?.cancel()
        loadingSummary = false
        summary = ""
        summaryRevision = null
    }

    fun refreshAll(archived: Boolean = includeArchived) {
        scope.launch {
            busy = true
            val res = runCatching {
                withContext(Dispatchers.IO) {
                    val s = repo.getSettings()
                    val list = repo.listRecords(sessionId = sessionId, includeArchived = archived)
                    Triple(s, list, if (s.enabled && s.advancedEnabled) repo.automaticStatus() else null)
                }
            }
            busy = false
            res.onSuccess { (s, list, automatic) ->
                val changed = s.revision != revision || s.enabled != enabled
                enabled = s.enabled
                advancedEnabled = s.advancedEnabled
                crossSessionEnabled = s.crossSessionEnabled
                automaticStatus = automatic
                revision = list.revision
                records = list.records
                if (changed) {
                    if (summaryRevision != null && summaryRevision != list.revision) {
                        summary = ""
                        summaryRevision = null
                    }
                    onSettingsChanged?.invoke(s.enabled)
                }
            }.onFailure { err ->
                message = err.message ?: "无法读取本机记忆库。"
            }
        }
    }

    LaunchedEffect(baseUrl, sessionId) {
        refreshAll(includeArchived)
    }

    LaunchedEffect(baseUrl, enabled, advancedEnabled) {
        while (enabled && advancedEnabled) {
            delay(5000)
            if (!busy && !loadingSummary && editingRecord == null) refreshAll(includeArchived)
        }
    }

    DisposableEffect(repo) {
        onDispose {
            repo.cancelSummary()
            summaryJob?.cancel()
        }
    }

    fun applyEnabled(value: Boolean) {
        scope.launch {
            busy = true
            val res = runCatching {
                withContext(Dispatchers.IO) { repo.setEnabled(value, confirmed = true) }
            }
            busy = false
            res.onSuccess { s ->
                enabled = s.enabled
                advancedEnabled = s.advancedEnabled
                crossSessionEnabled = s.crossSessionEnabled
                revision = s.revision
                invalidateSummary()
                onSettingsChanged?.invoke(s.enabled)
                message = if (s.enabled) {
                    "已开启本机个人记忆（rev ${s.revision}）；可保存消息或使用“记住：内容”。"
                } else {
                    "已关闭，后续对话将发送 memory_mode=off；已有记忆保留，仍可查看、编辑、导出或清空。"
                }
            }.onFailure { err ->
                message = err.message ?: "无法保存记忆开关，请重试。"
            }
        }
    }

    fun applyAdvancedEnabled(value: Boolean, crossSession: Boolean = false) {
        if (!enabled || busy) return
        scope.launch {
            busy = true
            val res = runCatching {
                withContext(Dispatchers.IO) { if (crossSession) repo.setCrossSessionEnabled(value) else repo.setAdvancedEnabled(value) }
            }
            busy = false
            res.onSuccess { s ->
                enabled = s.enabled
                advancedEnabled = s.advancedEnabled
                crossSessionEnabled = s.crossSessionEnabled
                revision = s.revision
                invalidateSummary()
                onSettingsChanged?.invoke(s.enabled)
                message = if (crossSession) {
                    if (s.crossSessionEnabled) "已开启跨对话访问，模型可按需搜索和读取原始会话。" else "已关闭跨对话访问。"
                } else {
                    if (s.advancedEnabled) "已开启自动记忆，新消息将在回答后整理；可在记录中查看依据并撤销。" else "已关闭自动记忆。"
                }
            }.onFailure { err ->
                message = err.message ?: "无法保存高级记忆选项，请重试。"
            }
        }
    }

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        RailSectionHeader("风格与特殊指示（personality.md）")
        RailCard(contentPadding = PaddingValues(16.dp)) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                RailCardHeader(
                    title = "定制 $assistantName 的风格或特殊指示",
                    icon = "sparkles",
                    tone = RailTone.ACCENT,
                    subtitle = "输入希望 $assistantName 具备的说话风格、偏好或特殊规则；确认后由模型读取并智能融入 personality.md，而非简单追加在末尾。",
                )
                Field("例如：希望 $assistantName 回答更简短、少用感叹号，或拍车优先推荐京沪线…", personalityInput, multiline = true) {
                    personalityInput = it
                }
                RailButton(
                    label = if (refiningPersonality) "正在由模型融合改写 personality.md…" else "确认并融合写入 personality.md",
                    onClick = {
                        val instruction = personalityInput.trim()
                        if (instruction.isBlank() || refiningPersonality) return@RailButton
                        scope.launch {
                            refiningPersonality = true
                            personalityError = false
                            personalityStatus = ""
                            val res = runCatching {
                                withContext(Dispatchers.IO) {
                                    profileRepo.refinePersonality(
                                        instruction = instruction,
                                        llmSpec = settings.requestLlmSpec(),
                                    )
                                }
                            }
                            refiningPersonality = false
                            res.onSuccess { updated ->
                                personalityInput = ""
                                personalityError = false
                                personalityStatus = "已智能融合写入 personality.md（rev ${updated.revision}），下一轮对话立即生效。"
                            }.onFailure { err ->
                                personalityError = true
                                personalityStatus = err.message ?: "改写 personality.md 失败，原文件已保留。"
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.TONAL,
                    icon = if (refiningPersonality) "loader" else "check",
                    enabled = personalityInput.isNotBlank() && !refiningPersonality,
                )
                if (personalityStatus.isNotBlank()) {
                    BasicText(
                        personalityStatus,
                        style = RailTheme.captionStyle(if (personalityError) RailTheme.danger else RailTheme.positive),
                    )
                }
            }
        }

        RailSectionHeader("个人记忆 v2")
        RailCard(contentPadding = PaddingValues(16.dp)) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                RailCardHeader(
                    title = "个人记忆",
                    icon = "bookmark",
                    tone = RailTone.ACCENT,
                    subtitle = "默认关闭。开启后，相关记忆会随提问发送给当前模型服务商；可手动保存，并在高级记忆中选择自动整理与原始会话访问。",
                    trailing = {
                        RailStatusPill(
                            text = if (enabled) "rev $revision" else "已关闭",
                            tone = if (enabled) RailTone.POSITIVE else RailTone.NEUTRAL,
                            dot = enabled,
                        )
                    },
                )
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 52.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .toggleable(value = enabled, enabled = !busy, role = Role.Switch) { applyEnabled(it) }
                        .padding(vertical = 6.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    BasicText("启用跨对话记忆", Modifier.weight(1f), style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
                    Spacer(Modifier.width(12.dp))
                    SettingsSwitch(enabled, !busy) { applyEnabled(it) }
                }
                AdvancedMemoryOptions(
                    memoryEnabled = enabled,
                    busy = busy,
                    automaticEnabled = advancedEnabled,
                    crossSessionEnabled = crossSessionEnabled,
                    onAutomaticChange = { applyAdvancedEnabled(it) },
                    onCrossSessionChange = { applyAdvancedEnabled(it, crossSession = true) },
                ) {
                    automaticStatus?.let { automatic ->
                        val counts = automatic.optJSONObject("counts") ?: JSONObject()
                        val pending = counts.optInt("pending") + counts.optInt("retry") + counts.optInt("running")
                        BasicText("已整理 ${counts.optInt("done")} 项 · 待处理 $pending 项 · 失败 ${counts.optInt("failed")} 项", style = RailTheme.captionStyle())
                        RailButton(
                            label = "刷新并继续整理",
                            onClick = {
                                scope.launch {
                                    busy = true
                                    runCatching { withContext(Dispatchers.IO) { repo.resumeAutomatic(settings.requestLlmSpec()) } }
                                        .onSuccess { automaticStatus = it }
                                        .onFailure { message = it.message ?: "暂时无法继续整理记忆。" }
                                    busy = false
                                    refreshAll(includeArchived)
                                }
                            },
                            style = RailButtonStyle.GHOST, icon = "refresh", compact = true,
                            enabled = enabled && advancedEnabled && !busy,
                        )
                        if (enabled) {
                            val drafts = automatic.optJSONArray("drafts") ?: org.json.JSONArray()
                            for (index in 0 until drafts.length()) {
                                val card = DisplayResultParser.parseSingle(JSONObject().put("schema_version", 2).put("kind", "memory_candidates").put("data", drafts.getJSONObject(index))) as? MemoryCandidatesDisplay
                                card?.let { MemoryCandidatesCard(it.value, baseUrl, sessionId, onConfirmed = { invalidateSummary(); refreshAll(includeArchived) }) }
                            }
                        }
                    }
                }
                val list = records
                BasicText(
                    if (list == null) "正在读取本机记忆库…" else "当前可见 ${list.size} 条（库版本 rev $revision）。",
                    style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13f, weight = FontWeight.Normal),
                )

                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    KIND_OPTIONS.forEach { (key, label) ->
                        RailChip(
                            label = label,
                            selected = draftKind == key,
                            onClick = { draftKind = key },
                            enabled = !busy,
                        )
                    }
                }
                Field("添加一条明确记忆", draftText, multiline = true) { draftText = it }
                if (draftKind == "plan") {
                    Field("计划有效截止日期（必填，如 2026-12-31）", draftExpires) { draftExpires = it }
                }
                RailButton(
                    label = "确认并保存这条记忆",
                    onClick = {
                        scope.launch {
                            busy = true
                            val res = runCatching {
                                withContext(Dispatchers.IO) {
                                    repo.createAndConfirm(
                                        sessionId = sessionId.orEmpty().ifBlank { "settings" },
                                        text = draftText,
                                        kind = draftKind,
                                        source = "user",
                                        scope = "global",
                                        expiresAt = draftExpires.takeIf { draftKind == "plan" || it.isNotBlank() },
                                    )
                                }
                            }
                            busy = false
                            res.onSuccess { confirmed ->
                                draftText = ""
                                draftExpires = ""
                                revision = confirmed.storeRevision
                                invalidateSummary()
                                message = "已保存到本机记忆（rev ${confirmed.storeRevision}）。"
                                refreshAll(includeArchived)
                            }.onFailure { err ->
                                message = err.message ?: "保存失败，原记忆保留。"
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.TONAL,
                    icon = "check",
                    enabled = draftText.isNotBlank() && !busy && !loadingSummary,
                )

                RailButton(
                    label = if (loadingSummary) "正在读取最新快照并总结…" else "查看记忆总结",
                    onClick = { confirmSummary = true },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.TONAL,
                    icon = if (loadingSummary) "loader" else "sparkles",
                    enabled = enabled && !loadingSummary && !busy && (list?.isNotEmpty() == true),
                )
                if (loadingSummary) {
                    RailButton(
                        label = "取消总结",
                        onClick = { invalidateSummary(); message = "已取消；已经发往服务商的内容无法撤回。" },
                        modifier = Modifier.fillMaxWidth(),
                        style = RailButtonStyle.GHOST,
                        compact = true,
                    )
                }
                BasicText(
                    "总结按需读取当前未归档快照并校验版本；若总结期间发生编辑、关闭或清空，旧摘要会被自动丢弃。",
                    style = RailTheme.captionStyle(),
                )

                if (summary.isNotBlank()) {
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(14.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            BasicText("本次模型总结", Modifier.weight(1f), style = RailTheme.titleStyle())
                            summaryRevision?.let { RailStatusPill("rev $it", tone = RailTone.VIOLET) }
                        }
                        MarkdownAnswer(summary, Modifier.fillMaxWidth())
                    }
                }

                RailDivider()

                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailButton(
                        label = if (showRecords) "收起记录" else "管理记录",
                        onClick = {
                            showRecords = !showRecords
                            if (showRecords) refreshAll(includeArchived)
                        },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.GHOST,
                        icon = if (showRecords) "chevron-up" else "list",
                        compact = true,
                    )
                    RailButton(
                        label = "导出 JSON",
                        onClick = {
                            scope.launch {
                                val res = runCatching { withContext(Dispatchers.IO) { repo.exportJson() } }
                                res.onSuccess { json ->
                                    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                    cm.setPrimaryClip(ClipData.newPlainText("OpenRailFanAI Memory v2", json))
                                    Toast.makeText(context, "已复制当前本机记忆导出 JSON", Toast.LENGTH_SHORT).show()
                                }.onFailure { err ->
                                    message = err.message ?: "导出失败。"
                                }
                            }
                        },
                        style = RailButtonStyle.GHOST,
                        icon = "copy",
                        compact = true,
                    )
                }

                if (showRecords && list != null) {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 44.dp)
                            .clip(RoundedCornerShape(10.dp))
                            .toggleable(value = includeArchived, enabled = !busy, role = Role.Switch) { next ->
                                includeArchived = next
                                refreshAll(next)
                            }
                            .padding(horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        BasicText("显示已归档记录", style = RailTheme.labelStyle(RailTheme.inkSecondary))
                        SettingsSwitch(includeArchived, !busy) { next ->
                            includeArchived = next
                            refreshAll(next)
                        }
                    }

                    if (list.isEmpty()) {
                        RailEmptyState(
                            icon = "bookmark",
                            title = "暂无记忆记录",
                            body = "你可以在上方手动添加，或在聊天中点选消息旁边的“记忆”图标。",
                        )
                    } else {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            list.forEach { row ->
                                Column(
                                    Modifier.fillMaxWidth()
                                        .clip(RoundedCornerShape(RailTheme.controlRadius))
                                        .background(RailTheme.surfaceVariant)
                                        .padding(12.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Row(
                                        Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        RailStatusPill(MemoryV2Repository.kindLabel(row.kind), tone = RailTone.ACCENT)
                                        if (row.archived) RailStatusPill("已归档", tone = RailTone.NEUTRAL)
                                        if (row.scope == "session") RailStatusPill("仅本会话", tone = RailTone.INFO)
                                        Spacer(Modifier.weight(1f))
                                        BasicText(
                                            "rev ${row.revision}",
                                            style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                                        )
                                    }
                                    BasicText(row.text, style = RailTheme.bodyStyle())
                                    val metaParts = buildList {
                                        add(MemoryV2Repository.sourceLabel(row.source))
                                        row.expiresAt?.let { add("截止 ${it.take(10)}") }
                                        row.updatedAt?.let { add(it.take(16).replace('T', ' ')) }
                                    }
                                    BasicText(metaParts.joinToString(" · "), style = RailTheme.captionStyle())
                                    row.evidence.forEach { BasicText("依据：$it", style = RailTheme.captionStyle()) }
                                    if (row.undoAvailable) {
                                        RailButton(
                                            label = "撤销这次自动记忆",
                                            onClick = {
                                                scope.launch {
                                                    busy = true
                                                    runCatching { withContext(Dispatchers.IO) { repo.undoAutomatic(row, sessionId) } }
                                                        .onSuccess { revision = it; invalidateSummary(); message = "已撤销自动记忆变更。" }
                                                        .onFailure { message = it.message ?: "撤销失败，请刷新记录。" }
                                                    busy = false
                                                    refreshAll(includeArchived)
                                                }
                                            },
                                            style = RailButtonStyle.GHOST, icon = "history", compact = true, enabled = !busy,
                                        )
                                    }
                                    Row(
                                        Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    ) {
                                        RailButton(
                                            label = "编辑",
                                            onClick = { editingRecord = row },
                                            modifier = Modifier.weight(1f),
                                            style = RailButtonStyle.TONAL,
                                            icon = "edit",
                                            compact = true,
                                            enabled = !busy,
                                        )
                                        RailButton(
                                            label = if (row.archived) "恢复" else "归档",
                                            onClick = {
                                                scope.launch {
                                                    busy = true
                                                    val res = runCatching {
                                                        withContext(Dispatchers.IO) {
                                                            if (row.archived) {
                                                                repo.updateAndConfirm(
                                                                    sessionId = sessionId.orEmpty().ifBlank { "settings" },
                                                                    recordId = row.id,
                                                                    expectedRevision = row.revision,
                                                                    fields = JSONObject().put("archived", false),
                                                                )
                                                            } else {
                                                                repo.archiveAndConfirm(
                                                                    sessionId = sessionId.orEmpty().ifBlank { "settings" },
                                                                    recordId = row.id,
                                                                    expectedRevision = row.revision,
                                                                )
                                                            }
                                                        }
                                                    }
                                                    busy = false
                                                    res.onSuccess {
                                                        invalidateSummary()
                                                        message = if (row.archived) "已恢复该条记忆。" else "已归档该条记忆。"
                                                        refreshAll(includeArchived)
                                                    }.onFailure { err ->
                                                        message = err.message ?: "操作失败，请刷新重试。"
                                                        if (err is MemoryConflictException) refreshAll(includeArchived)
                                                    }
                                                }
                                            },
                                            modifier = Modifier.weight(1f),
                                            style = RailButtonStyle.GHOST,
                                            compact = true,
                                            enabled = !busy,
                                        )
                                        RailButton(
                                            label = "删除",
                                            onClick = {
                                                scope.launch {
                                                    busy = true
                                                    val res = runCatching {
                                                        withContext(Dispatchers.IO) {
                                                            repo.deleteAndConfirm(
                                                                sessionId = sessionId.orEmpty().ifBlank { "settings" },
                                                                recordId = row.id,
                                                                expectedRevision = row.revision,
                                                            )
                                                        }
                                                    }
                                                    busy = false
                                                    res.onSuccess {
                                                        invalidateSummary()
                                                        message = "已删除该条记忆。"
                                                        refreshAll(includeArchived)
                                                    }.onFailure { err ->
                                                        message = err.message ?: "删除失败，请重试。"
                                                        if (err is MemoryConflictException) refreshAll(includeArchived)
                                                    }
                                                }
                                            },
                                            style = RailButtonStyle.DANGER,
                                            icon = "trash",
                                            compact = true,
                                            enabled = !busy,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }

                RailButton(
                    label = "清空全部记忆",
                    onClick = { confirmClear = true },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.DANGER,
                    icon = "trash",
                    compact = true,
                    enabled = !busy && (list == null || list.isNotEmpty()),
                )

                if (message.isNotBlank()) {
                    BasicText(
                        message,
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                        style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                    )
                }
            }
        }
    }

    editingRecord?.let { target ->
        EditMemoryRecordDialog(
            record = target,
            onDismiss = { editingRecord = null },
            onSave = { newKind, newText, newExpires ->
                editingRecord = null
                scope.launch {
                    busy = true
                    val res = runCatching {
                        val fields = JSONObject()
                            .put("kind", newKind)
                            .put("text", newText.trim())
                        val normExp = MemoryV2Repository.normalizeExpiryIso(newExpires)
                        if (newKind == "plan") {
                            require(!normExp.isNullOrBlank()) { "计划类记忆必须提供有效截止日期" }
                            fields.put("expires_at", normExp)
                        } else if (!normExp.isNullOrBlank()) {
                            fields.put("expires_at", normExp)
                        }
                        withContext(Dispatchers.IO) {
                            repo.updateAndConfirm(
                                sessionId = sessionId.orEmpty().ifBlank { "settings" },
                                recordId = target.id,
                                expectedRevision = target.revision,
                                fields = fields,
                            )
                        }
                    }
                    busy = false
                    res.onSuccess {
                        invalidateSummary()
                        message = "已更新记忆（rev ${it.storeRevision}）。"
                        refreshAll(includeArchived)
                    }.onFailure { err ->
                        message = err.message ?: "更新失败，请刷新重试。"
                        if (err is MemoryConflictException) refreshAll(includeArchived)
                    }
                }
            },
        )
    }

    if (confirmSummary) Dialog(onDismissRequest = { confirmSummary = false }) {
        SettingsSheetDialog(
            title = "由当前模型总结记忆",
            subtitle = "本次将重新读取当前未归档记忆快照（rev $revision），并发送给当前已保存的模型服务商；仅在你确认后发送。",
            icon = "sparkles",
            tone = RailTone.VIOLET,
        ) {
            BasicText(
                "只将记忆作为总结资料，不读取聊天历史或附件；密钥仅用于本次认证。若总结期间记忆发生变更，旧结果会自动作废。",
                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
            )
            RailButton(
                label = "确认读取并生成总结",
                onClick = {
                    confirmSummary = false
                    val spec = settings.requestLlmSpec()
                    if (spec == null) {
                        message = "请先保存并选择一个对话模型。"
                    } else {
                        summary = ""
                        summaryRevision = null
                        message = ""
                        loadingSummary = true
                        val expectedRev = revision
                        val callId = ++generation
                        summaryJob = scope.launch {
                            try {
                                val res = withContext(Dispatchers.IO) {
                                    repo.summarize(spec = spec, sessionId = sessionId, expectedRevision = expectedRev)
                                }
                                if (generation == callId && enabled) {
                                    summary = res.summary
                                    summaryRevision = res.revision
                                    revision = res.revision
                                }
                            } catch (cancelled: CancellationException) {
                                throw cancelled
                            } catch (e: MemoryConflictException) {
                                if (generation == callId) {
                                    message = e.message ?: "记忆已变更，已丢弃旧摘要。"
                                    refreshAll(includeArchived)
                                }
                            } catch (e: Exception) {
                                if (generation == callId) {
                                    message = e.message ?: "生成失败；原记忆保留。请检查当前模型连接及上下文窗口。"
                                }
                            } finally {
                                if (generation == callId) loadingSummary = false
                            }
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.PRIMARY,
                icon = "sparkles",
            )
            RailButton("取消", { confirmSummary = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }

    if (confirmClear) Dialog(onDismissRequest = { confirmClear = false }) {
        SettingsSheetDialog(
            title = "清空全部记忆？",
            subtitle = "仅删除本机记忆库；不会删除历史对话，也不能撤回已经发送给模型服务商的内容。",
            icon = "trash",
            tone = RailTone.DANGER,
        ) {
            RailButton(
                label = "确认清空",
                onClick = {
                    confirmClear = false
                    scope.launch {
                        busy = true
                        val res = runCatching { withContext(Dispatchers.IO) { repo.clear(confirmed = true) } }
                        busy = false
                        res.onSuccess {
                            invalidateSummary()
                            message = "记忆已清空。"
                            refreshAll(includeArchived)
                        }.onFailure { err ->
                            message = err.message ?: "清空失败，请重试。"
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.DANGER,
                icon = "trash",
            )
            RailButton("取消", { confirmClear = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }
}

@Composable
private fun EditMemoryRecordDialog(
    record: MemoryRecordItem,
    onDismiss: () -> Unit,
    onSave: (kind: String, text: String, expiresAt: String) -> Unit,
) {
    var kind by remember(record.id) { mutableStateOf(record.kind) }
    var text by remember(record.id) { mutableStateOf(record.text) }
    var expires by remember(record.id) { mutableStateOf(record.expiresAt?.take(10).orEmpty()) }
    Dialog(onDismissRequest = onDismiss) {
        Column(Modifier.fillMaxWidth().heightIn(max = 560.dp).verticalScroll(rememberScrollState())) {
            SettingsSheetDialog(
                title = "编辑记忆",
                subtitle = "修改将通过草稿确认并递增记录版本（当前 rev ${record.revision}）。",
                icon = "edit",
                tone = RailTone.ACCENT,
            ) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    KIND_OPTIONS.forEach { (key, label) ->
                        RailChip(label = label, selected = kind == key, onClick = { kind = key })
                    }
                }
                Field("记忆内容", text, multiline = true) { text = it }
                if (kind == "plan") {
                    Field("计划有效截止日期（必填，如 2026-12-31）", expires) { expires = it }
                }
                RailButton(
                    label = "保存修改",
                    onClick = { onSave(kind, text, expires) },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.PRIMARY,
                    icon = "check",
                    enabled = text.isNotBlank() && (kind != "plan" || expires.isNotBlank()),
                )
                RailButton("取消", onDismiss, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
            }
        }
    }
}

@Composable
internal fun SaveMessageMemoryDialog(
    text: String,
    source: String,
    baseUrl: String? = null,
    sessionId: String = "chat",
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var value by remember(text) { mutableStateOf(text.take(2100)) }
    var kind by remember { mutableStateOf("note") }
    var expiresAt by remember { mutableStateOf("") }
    var saving by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var memoryEnabled by remember { mutableStateOf<Boolean?>(null) }

    val apiSource = remember(source) {
        if (source.contains("助手")) "assistant" else "user"
    }

    LaunchedEffect(baseUrl) {
        if (!baseUrl.isNullOrBlank()) {
            memoryEnabled = runCatching {
                withContext(Dispatchers.IO) { MemoryV2Repository(baseUrl).getSettings().enabled }
            }.getOrNull()
        }
    }

    Dialog(onDismissRequest = onDismiss) {
        Column(Modifier.fillMaxWidth().heightIn(max = 580.dp).verticalScroll(rememberScrollState())) {
            SettingsSheetDialog(
                title = "记住这条消息",
                subtitle = "保存前可以编辑，最多 2100 字。助手回复按历史资料保存，不视作已核实的实时事实。",
                icon = "bookmark",
                tone = RailTone.ACCENT,
            ) {
                if (baseUrl.isNullOrBlank()) {
                    BasicText("本地服务尚未就绪，请稍后再试。", style = RailTheme.bodyStyle(RailTheme.inkSecondary))
                } else {
                    if (memoryEnabled == false) {
                        RailStatusPill("当前跨对话记忆开关关闭；保存后可在设置中开启使用", tone = RailTone.WARNING, icon = "info")
                    }
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        KIND_OPTIONS.forEach { (key, label) ->
                            RailChip(label = label, selected = kind == key, onClick = { kind = key }, enabled = !saving)
                        }
                    }
                    Field("要记住的内容", value, multiline = true) { value = it }
                    if (kind == "plan") {
                        Field("计划截止日期（必填，如 2026-12-31）", expiresAt) { expiresAt = it }
                    }
                    BasicText(
                        "${value.length} / 2100 字 · 来源：${MemoryV2Repository.sourceLabel(apiSource)}",
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
                    )
                    RailButton(
                        label = if (saving) "正在保存…" else "确认记住",
                        onClick = {
                            saving = true
                            error = ""
                            scope.launch {
                                val res = runCatching {
                                    withContext(Dispatchers.IO) {
                                        MemoryV2Repository(baseUrl).createAndConfirm(
                                            sessionId = sessionId.ifBlank { "chat" },
                                            text = value,
                                            kind = kind,
                                            source = apiSource,
                                            scope = "global",
                                            expiresAt = expiresAt.takeIf { kind == "plan" || it.isNotBlank() },
                                        )
                                    }
                                }
                                saving = false
                                res.onSuccess {
                                    Toast.makeText(context, "已记住，可在设置中管理", Toast.LENGTH_SHORT).show()
                                    onDismiss()
                                }.onFailure { err ->
                                    error = err.message ?: "未能保存记忆"
                                }
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                        style = RailButtonStyle.PRIMARY,
                        icon = if (saving) "loader" else "check",
                        enabled = !saving && value.isNotBlank() && value.length <= 2100 && (kind != "plan" || expiresAt.isNotBlank()),
                    )
                }
                if (error.isNotBlank()) {
                    RailStatusPill(error, tone = RailTone.DANGER, icon = "circle-x")
                }
                RailButton("取消", onDismiss, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
            }
        }
    }
}
