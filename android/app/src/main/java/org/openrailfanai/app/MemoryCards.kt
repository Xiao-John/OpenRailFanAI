package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

private val MEMORY_KINDS = listOf(
    "preference" to "偏好",
    "profile" to "资料",
    "plan" to "计划",
    "note" to "备注",
)

/**
 * Signal-styled card for Agent-proposed memory drafts (`kind = "memory_candidates"`).
 * Requires explicit user confirmation via `POST /api/memory/v2/drafts/{id}/confirm`.
 */
@Composable
internal fun MemoryCandidatesCard(
    value: MemoryCandidateResult,
    baseUrl: String?,
    sessionId: String?,
    modifier: Modifier = Modifier,
    onConfirmed: ((Long) -> Unit)? = null,
) {
    val scope = rememberCoroutineScope()
    var kind by remember(value.draftId) { mutableStateOf(value.kind) }
    var text by remember(value.draftId) { mutableStateOf(value.text) }
    var expiresAt by remember(value.draftId) { mutableStateOf(value.expiresAt.orEmpty()) }
    var submitting by remember(value.draftId) { mutableStateOf(false) }
    var saved by remember(value.draftId) { mutableStateOf(value.status == "saved") }
    var dismissed by remember(value.draftId) { mutableStateOf(false) }
    var feedback by remember(value.draftId) { mutableStateOf<String?>(null) }

    val isDestructive = value.operation == "delete" || value.operation == "archive"
    val tone = when {
        saved -> RailTone.POSITIVE
        isDestructive -> RailTone.WARNING
        else -> RailTone.VIOLET
    }

    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "memory-candidates-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailCardHeader(
                title = MemoryV2Repository.operationLabel(value.operation),
                icon = if (isDestructive) "warning" else "sparkles",
                tone = tone,
                subtitle = "由 AI 提议 · 需你明确确认后才会写入本机记忆",
                trailing = {
                    when {
                        saved -> RailStatusPill("已确认", tone = RailTone.POSITIVE, icon = "check")
                        dismissed -> RailStatusPill("已忽略", tone = RailTone.NEUTRAL)
                        else -> RailStatusPill("待确认", tone = RailTone.VIOLET)
                    }
                },
            )

            if (!saved && !dismissed) {
                if (!isDestructive) {
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        MEMORY_KINDS.forEach { (key, label) ->
                            RailChip(
                                label = label,
                                selected = kind == key,
                                onClick = { kind = key },
                                enabled = !submitting,
                            )
                        }
                    }
                    RailTextField(
                        value = text,
                        onValueChange = { text = it },
                        placeholder = "编辑要保存的记忆内容…",
                        leadingIcon = null,
                        singleLine = false,
                        contentDescription = "记忆草稿内容",
                    )
                    if (kind == "plan") {
                        RailTextField(
                            value = expiresAt,
                            onValueChange = { expiresAt = it },
                            placeholder = "计划截止日期（必填，如 2026-12-31）",
                            leadingIcon = "calendar",
                            singleLine = true,
                            contentDescription = "计划有效截止日期",
                        )
                    }
                } else {
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        BasicText(
                            text = if (value.operation == "delete") "将删除指定记忆记录" else "将归档指定记忆记录",
                            style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                        )
                        value.recordId?.let { id ->
                            BasicText("记录 ID：$id（rev ${value.expectedRevision ?: "?"}）", style = RailTheme.captionStyle())
                        }
                    }
                }

                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    val effectiveSession = value.sessionId?.takeIf(String::isNotBlank) ?: sessionId.orEmpty().ifBlank { "default" }
                    RailButton(
                        label = if (submitting) "正在确认…" else if (isDestructive) "确认执行" else "确认记住",
                        onClick = {
                            if (baseUrl.isNullOrBlank() || value.draftId.isBlank()) {
                                feedback = "本地服务未连接，无法确认草稿。"
                                return@RailButton
                            }
                            submitting = true
                            feedback = null
                            scope.launch {
                                val res = runCatching {
                                    val edits = JSONObject()
                                    if (!isDestructive) {
                                        if (text.trim() != value.text) edits.put("text", text.trim())
                                        if (kind != value.kind) edits.put("kind", kind)
                                        val normExp = MemoryV2Repository.normalizeExpiryIso(expiresAt)
                                        if (kind == "plan") {
                                            require(!normExp.isNullOrBlank()) { "计划类记忆必须提供截止日期" }
                                            edits.put("expires_at", normExp)
                                        } else if (!normExp.isNullOrBlank() && normExp != value.expiresAt) {
                                            edits.put("expires_at", normExp)
                                        }
                                    }
                                    withContext(Dispatchers.IO) {
                                        MemoryV2Repository(baseUrl).confirmDraft(
                                            draftId = value.draftId,
                                            sessionId = effectiveSession,
                                            confirmed = true,
                                            edits = edits,
                                        )
                                    }
                                }
                                submitting = false
                                res.onSuccess { confirmed ->
                                    saved = true
                                    feedback = null
                                    onConfirmed?.invoke(confirmed.storeRevision)
                                }.onFailure { err ->
                                    feedback = err.message ?: "确认失败，请重试。"
                                }
                            }
                        },
                        modifier = Modifier.weight(1f),
                        style = if (isDestructive) RailButtonStyle.DANGER else RailButtonStyle.PRIMARY,
                        icon = if (submitting) "loader" else "check",
                        enabled = !submitting && (isDestructive || text.isNotBlank()),
                        compact = true,
                        tag = "memory-candidate-confirm",
                    )
                    RailButton(
                        label = "忽略",
                        onClick = { dismissed = true; feedback = null },
                        style = RailButtonStyle.GHOST,
                        enabled = !submitting,
                        compact = true,
                    )
                }
            } else if (saved && text.isNotBlank()) {
                BasicText(
                    text = text,
                    modifier = Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(12.dp))
                        .background(RailTheme.surfaceVariant)
                        .padding(12.dp),
                    style = RailTheme.cardBodyStyle(RailTheme.inkPrimary),
                )
            }

            feedback?.let { msg ->
                RailStatusPill(msg, tone = RailTone.DANGER, icon = "circle-x")
            }
        }
    }
}

/**
 * Signal-styled card for `memory_search` tool results (`kind = "memory_results"`).
 */
@Composable
internal fun MemoryResultsCard(
    value: MemorySearchResult,
    excludedIds: Set<String> = emptySet(),
    onToggleExclude: ((String) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "memory-results-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            RailCardHeader(
                title = "检索到的个人记忆",
                icon = "bookmark",
                tone = RailTone.ACCENT,
                subtitle = if (value.items.isEmpty()) "未命中相关本机记忆" else "共 ${value.items.size} 条${if (value.truncated) " · 已按字符预算截断" else ""}",
                trailing = value.revision?.let { rev ->
                    { RailStatusPill("rev $rev", tone = RailTone.NEUTRAL) }
                },
            )
            if (value.items.isEmpty()) {
                BasicText("当前问题没有匹配到已保存的个人记忆。", style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
            } else {
                value.items.forEach { item ->
                    val excluded = item.id in excludedIds
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            RailStatusPill(MemoryV2Repository.kindLabel(item.kind), tone = RailTone.ACCENT)
                            BasicText(
                                "${MemoryV2Repository.sourceLabel(item.source)} · rev ${item.revision}",
                                Modifier.weight(1f),
                                style = RailTheme.captionStyle(RailTheme.inkTertiary),
                            )
                            if (onToggleExclude != null && item.id.isNotBlank()) {
                                RailButton(
                                    label = if (excluded) "已排除" else "下轮排除",
                                    onClick = { onToggleExclude(item.id) },
                                    style = if (excluded) RailButtonStyle.DANGER else RailButtonStyle.GHOST,
                                    compact = true,
                                )
                            }
                        }
                        BasicText(item.text, style = RailTheme.cardBodyStyle(RailTheme.inkPrimary))
                        if (item.matchedReasons.isNotEmpty()) {
                            BasicText(
                                "匹配依据：${item.matchedReasons.joinToString("、")}",
                                style = RailTheme.captionStyle(RailTheme.inkSecondary),
                            )
                        }
                    }
                }
            }
        }
    }
}

/**
 * Compact strip showing which local memory records (`memory_context.refs`) were supplied to the
 * model for a reply, with per-turn exclusion toggle (`memory_exclude_ids`).
 */
@Composable
internal fun MemoryContextStrip(
    info: MemoryContextInfo,
    excludedIds: Set<String> = emptySet(),
    onToggleExclude: ((String) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    if (info.stale || (info.refs.isEmpty() && info.sessionRefs.isEmpty())) return
    var expanded by remember(info) { mutableStateOf(false) }
    val shape = RoundedCornerShape(12.dp)
    Column(
        modifier.fillMaxWidth()
            .clip(shape)
            .background(RailTheme.surfaceVariant)
            .testTag("memory-context-strip"),
    ) {
        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 44.dp)
                .clickable(role = Role.Button) { expanded = !expanded }
                .semantics {
                    contentDescription = if (expanded) "收起本轮参考记忆" else "查看本轮参考记忆"
                    role = Role.Button
                }
                .padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailIcon("bookmark", Modifier.size(15.dp), RailTheme.accent)
            BasicText(
                text = "本轮已提供 ${info.refs.size} 条记忆 · ${info.sessionRefs.size} 个历史会话",
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.captionStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
            )
            RailIcon(if (expanded) "chevron-down" else "chevron", Modifier.size(15.dp), RailTheme.inkTertiary)
        }
        RailReveal(expanded) {
            Column(
                Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 10.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                BasicText(
                    "以下记录已提供给模型作为上下文参考，不代表模型一定采纳；可选择在下轮对话中排除。",
                    style = RailTheme.captionStyle(RailTheme.inkTertiary),
                )
                if (info.sessionRefs.isNotEmpty()) {
                    BasicText("已检索或读取 ${info.sessionRefs.size} 个原始会话。可在高级记忆中关闭跨对话访问。", style = RailTheme.captionStyle())
                }
                info.refs.forEach { ref ->
                    val excluded = ref.id in excludedIds
                    Row(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(10.dp))
                            .background(RailTheme.surface)
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        RailStatusPill(MemoryV2Repository.kindLabel(ref.kind), tone = RailTone.ACCENT)
                        Column(Modifier.weight(1f)) {
                            BasicText(
                                "${MemoryV2Repository.sourceLabel(ref.source)} · rev ${ref.revision}",
                                style = RailTheme.captionStyle(RailTheme.inkPrimary),
                            )
                            BasicText(
                                ref.id,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11f, weight = FontWeight.Normal),
                            )
                        }
                        if (onToggleExclude != null) {
                            Box(
                                Modifier.heightIn(min = 44.dp)
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable(role = Role.Button) { onToggleExclude(ref.id) }
                                    .padding(horizontal = 8.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                BasicText(
                                    if (excluded) "取消排除" else "下轮排除",
                                    style = RailTheme.captionStyle(if (excluded) RailTheme.danger else RailTheme.accent).copy(fontWeight = FontWeight.SemiBold),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
