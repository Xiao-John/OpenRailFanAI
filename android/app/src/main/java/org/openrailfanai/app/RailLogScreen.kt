package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

private val RAILLOG_EXAMPLE_PROMPTS = listOf(
    "我今年坐过多少公里？",
    "我还没坐过哪些复兴号子型号？",
)

private val WEEKDAY_LABELS = arrayOf("", "周日", "周一", "周二", "周三", "周四", "周五", "周六")

private fun emptyRailLogSummary(): RailLogSummaryResult = RailLogSummaryResult(
    status = "success",
    totalMileageKm = 0,
    totalTrips = 0,
    uniqueStations = 0,
    uniqueEmuModels = 0,
    entries = emptyList(),
    sources = emptyList(),
)

private fun buildRailLogUiContext(summary: RailLogSummaryResult): UiContextPayload {
    val payload = JSONObject()
        .put("total_trips", summary.totalTrips)
        .put("total_mileage_km", summary.totalMileageKm)
        .put("unique_stations", summary.uniqueStations)
        .put("unique_emu_models", summary.uniqueEmuModels)
        .put(
            "recent_entries",
            JSONArray().apply {
                summary.entries.take(10).forEach { put(it.toJson()) }
            },
        )
    return UiContextPayload(
        sourcePage = "raillog",
        summary = "个人运转本（${summary.totalTrips} 趟 · ${summary.totalMileageKm} km）",
        payload = payload,
    )
}

private fun monthHeaderForDate(isoDate: String): String {
    val parts = isoDate.trim().split("-")
    if (parts.size >= 2) {
        val year = parts[0].toIntOrNull()
        val month = parts[1].toIntOrNull()
        if (year != null && month != null && month in 1..12) {
            return "${year}年${month}月"
        }
    }
    return "未注明日期"
}

private data class DateColumnParts(val day: String, val subLabel: String)

private fun parseDateColumn(isoDate: String): DateColumnParts {
    val trimmed = isoDate.trim()
    if (trimmed.isEmpty()) return DateColumnParts("—", "日期")
    val parsed = runCatching {
        SimpleDateFormat("yyyy-MM-dd", Locale.US).apply { isLenient = false }.parse(trimmed)
    }.getOrNull()
    if (parsed != null) {
        val cal = Calendar.getInstance().apply { time = parsed }
        val day = cal.get(Calendar.DAY_OF_MONTH).toString().padStart(2, '0')
        val month = cal.get(Calendar.MONTH) + 1
        val dow = cal.get(Calendar.DAY_OF_WEEK)
        val weekday = WEEKDAY_LABELS.getOrElse(dow) { "" }
        val sub = if (weekday.isNotEmpty()) "${month}月·$weekday" else "${month}月"
        return DateColumnParts(day, sub)
    }
    val parts = trimmed.split("-")
    if (parts.size >= 3) {
        val month = parts[1].toIntOrNull()
        val day = parts[2].take(2).padStart(2, '0')
        return DateColumnParts(day, if (month != null) "${month}月" else trimmed.take(7))
    }
    return DateColumnParts(trimmed.takeLast(2), trimmed.take(4))
}

/**
 * "运转本" tab of the 3-tab workspace: live personal mileage & trainset logbook backed by RailLogRepository.
 */
@Composable
fun RailLogScreen(
    repository: RailLogRepository? = null,
    onAskAiToLog: (String) -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit = { prompt, _ -> onAskAiToLog(prompt) },
    onTrainTap: (String) -> Unit = {},
    onOpenCameraOcr: () -> Unit,
    modifier: Modifier = Modifier,
    applySystemInsets: Boolean = true,
) {
    val scope = rememberCoroutineScope()
    var summary by remember { mutableStateOf(emptyRailLogSummary()) }
    var loading by remember { mutableStateOf(repository != null) }
    var refreshKey by remember { mutableIntStateOf(0) }
    var showManualForm by remember { mutableStateOf(false) }
    var manualFormKey by remember { mutableIntStateOf(0) }
    var pendingDeleteId by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(repository, refreshKey) {
        if (repository == null) {
            loading = false
            return@LaunchedEffect
        }
        loading = true
        summary = withContext(Dispatchers.IO) {
            runCatching { repository.loadSummary() }.getOrElse { emptyRailLogSummary() }
        }
        loading = false
    }

    val safeMod = if (applySystemInsets) Modifier.windowInsetsPadding(WindowInsets.safeDrawing) else Modifier
    Column(
        modifier = modifier
            .fillMaxSize()
            .background(RailTheme.canvas)
            .then(safeMod)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = RailTheme.gutter, vertical = 14.dp)
            .testTag("raillog-screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Large tab title + tonal "问 AI"
        RailLargeTitle(
            title = "运转本",
            subtitle = "个人铁道里程与车组档案 · 本地离线",
            trailing = {
                RailButton(
                    label = "问 AI",
                    onClick = {
                        onAskWithContext(
                            "结合我的运转本记录，帮我总结里程统计、常去车站和车组车型分布。",
                            buildRailLogUiContext(summary),
                        )
                    },
                    style = RailButtonStyle.TONAL,
                    icon = "sparkles",
                    enabled = summary.totalTrips > 0,
                    compact = true,
                    tag = "raillog-ask-ai",
                )
            },
        )

        // Hero stats card with 4 RailStat in a 2x2 grid
        val heroBg = if (RailTheme.dark) {
            RailTheme.accentContainer.copy(alpha = 0.45f)
        } else {
            RailTheme.accentContainer.copy(alpha = 0.55f)
        }
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            color = heroBg,
            elevation = 0,
            contentPadding = PaddingValues(18.dp),
            tag = "raillog-metrics-strip",
        ) {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(16.dp),
                ) {
                    RailStat(
                        value = "${summary.totalTrips}",
                        label = "乘车次数",
                        modifier = Modifier.weight(1f),
                        valueColor = RailTheme.accent,
                    )
                    RailStat(
                        value = "${summary.totalMileageKm} km",
                        label = "累计里程",
                        modifier = Modifier.weight(1f),
                        valueColor = RailTheme.inkPrimary,
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(16.dp),
                ) {
                    RailStat(
                        value = "${summary.uniqueStations}",
                        label = "打卡车站",
                        modifier = Modifier.weight(1f),
                        valueColor = RailTheme.inkPrimary,
                    )
                    RailStat(
                        value = "${summary.uniqueEmuModels}",
                        label = "动车组",
                        modifier = Modifier.weight(1f),
                        valueColor = RailTheme.inkPrimary,
                    )
                }
            }
        }

        // Actions: PRIMARY add + TONAL OCR + OUTLINE chat
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            RailButton(
                label = if (showManualForm) "收起手动录入" else "记一笔行程",
                onClick = {
                    showManualForm = !showManualForm
                    if (showManualForm) manualFormKey++
                },
                style = RailButtonStyle.PRIMARY,
                icon = if (showManualForm) "close" else "plus",
                tag = "raillog-action-manual",
                modifier = Modifier.fillMaxWidth(),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailButton(
                    label = "拍车票 / 车厢号",
                    onClick = onOpenCameraOcr,
                    style = RailButtonStyle.TONAL,
                    icon = "camera",
                    compact = true,
                    tag = "raillog-action-ocr",
                    modifier = Modifier.weight(1f),
                )
                RailButton(
                    label = "对话记一笔",
                    onClick = { onAskAiToLog("帮我记一笔今天的运转记录：") },
                    style = RailButtonStyle.OUTLINE,
                    icon = "chat",
                    compact = true,
                    tag = "raillog-action-chat",
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // Inline manual add-entry form reusing RailLogDraftCard
        if (showManualForm) {
            val draft = remember(manualFormKey) {
                RailLogDraftResult(
                    status = "manual",
                    entry = RailLogEntry(
                        id = "manual-$manualFormKey",
                        date = todayIsoDate(),
                        trainCode = "",
                    ),
                    reason = "手动录入本次乘车记录，确认后立即保存到本地运转本",
                )
            }
            RailLogDraftCard(
                value = draft,
                onCancel = { showManualForm = false },
                onConfirmSave = { edited ->
                    val entryToSave = edited.copy(id = "")
                    scope.launch {
                        if (repository != null) {
                            withContext(Dispatchers.IO) {
                                repository.addEntry(entryToSave)
                            }
                            showManualForm = false
                            refreshKey++
                        } else {
                            val nextEntries = listOf(entryToSave.copy(id = "local-${System.currentTimeMillis()}")) + summary.entries
                            val stations = nextEntries.flatMap { listOf(it.fromStation, it.toStation) }.filter(String::isNotBlank).distinct()
                            val models = nextEntries.mapNotNull { it.emuModel?.takeIf(String::isNotBlank) ?: it.emuNo?.takeIf(String::isNotBlank) }.distinct()
                            summary = summary.copy(
                                totalMileageKm = nextEntries.sumOf { it.mileageKm ?: 0 },
                                totalTrips = nextEntries.size,
                                uniqueStations = stations.size,
                                uniqueEmuModels = models.size,
                                entries = nextEntries,
                            )
                            showManualForm = false
                        }
                    }
                },
            )
        }

        // Live trip timeline grouped by month or empty state
        if (summary.entries.isNotEmpty()) {
            val grouped = remember(summary.entries) {
                summary.entries.groupBy { monthHeaderForDate(it.date) }
            }
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (loading) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.End,
                    ) {
                        RailStatusPill(text = "同步中…", tone = RailTone.NEUTRAL)
                    }
                }

                grouped.forEach { (monthLabel, monthEntries) ->
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailSectionHeader(
                            title = "$monthLabel · ${monthEntries.size} 趟",
                        )

                        monthEntries.forEach { entry ->
                            val entryKey = entry.id.ifBlank { "${entry.date}-${entry.trainCode}-${entry.fromStation}-${entry.toStation}" }
                            RailLogTimelineCard(
                                entry = entry,
                                confirmingDelete = pendingDeleteId == entryKey,
                                onTrainTap = onTrainTap,
                                onRequestDelete = { pendingDeleteId = entryKey },
                                onCancelDelete = { pendingDeleteId = null },
                                onConfirmDelete = {
                                    pendingDeleteId = null
                                    scope.launch {
                                        if (repository != null && entry.id.isNotBlank()) {
                                            withContext(Dispatchers.IO) {
                                                repository.deleteEntry(entry.id)
                                            }
                                            refreshKey++
                                        } else {
                                            val nextEntries = summary.entries.filterNot { it == entry }
                                            val stations = nextEntries.flatMap { listOf(it.fromStation, it.toStation) }.filter(String::isNotBlank).distinct()
                                            val models = nextEntries.mapNotNull { it.emuModel?.takeIf(String::isNotBlank) ?: it.emuNo?.takeIf(String::isNotBlank) }.distinct()
                                            summary = summary.copy(
                                                totalMileageKm = nextEntries.sumOf { it.mileageKm ?: 0 },
                                                totalTrips = nextEntries.size,
                                                uniqueStations = stations.size,
                                                uniqueEmuModels = models.size,
                                                entries = nextEntries,
                                            )
                                        }
                                    }
                                },
                            )
                        }
                    }
                }
            }
        } else if (!loading) {
            RailLogEmptyStateCard(onAskAiToLog = onAskAiToLog)
        }
    }
}

@Composable
private fun RailLogTimelineCard(
    entry: RailLogEntry,
    confirmingDelete: Boolean,
    onTrainTap: (String) -> Unit,
    onRequestDelete: () -> Unit,
    onCancelDelete: () -> Unit,
    onConfirmDelete: () -> Unit,
) {
    val dateParts = remember(entry.date) { parseDateColumn(entry.date) }
    val badgeShape = RoundedCornerShape(RailTheme.badgeRadius)

    RailCard(
        modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "raillog-entry-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                // Date column: big tabular day number + small month/weekday
                Column(
                    modifier = Modifier
                        .width(52.dp)
                        .clip(RoundedCornerShape(RailTheme.tileRadius))
                        .background(RailTheme.surfaceVariant)
                        .padding(vertical = 8.dp, horizontal = 4.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    BasicText(
                        text = dateParts.day,
                        maxLines = 1,
                        style = RailTheme.heroTimeStyle(RailTheme.inkPrimary).copy(
                            fontSize = 20.sp,
                            lineHeight = 24.sp,
                        ),
                    )
                    BasicText(
                        text = dateParts.subLabel,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 10.5f, weight = FontWeight.Medium),
                    )
                }

                // Trip details
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Box(
                            modifier = Modifier
                                .heightIn(min = 44.dp)
                                .clip(badgeShape)
                                .clickable(
                                    enabled = entry.trainCode.isNotBlank(),
                                    role = Role.Button,
                                ) { onTrainTap(entry.trainCode) }
                                .padding(vertical = 4.dp),
                            contentAlignment = Alignment.CenterStart,
                        ) {
                            TrainTierBadge(
                                trainCode = entry.trainCode.ifBlank { "—" },
                                trainMeta = entry.trainMeta,
                            )
                        }

                        entry.mileageKm?.let { km ->
                            RailStatusPill(
                                text = "$km km",
                                tone = RailTone.ACCENT,
                            )
                        }
                    }

                    // Route: from -> to with arrow-right icon when both present
                    val from = entry.fromStation.trim()
                    val to = entry.toStation.trim()
                    if (from.isNotEmpty() && to.isNotEmpty()) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            BasicText(
                                text = from,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                            )
                            RailIcon("arrow-right", Modifier.size(14.dp), RailTheme.inkTertiary)
                            BasicText(
                                text = to,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f, fill = false),
                                style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                            )
                        }
                    } else {
                        BasicText(
                            text = formatRailLogRoute(entry.fromStation, entry.toStation),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                        )
                    }

                    // EMU & notes
                    val emuText = formatRailLogEmu(entry.emuModel, entry.emuNo)
                    val notesText = entry.notes?.trim()?.takeIf(String::isNotEmpty)
                    if (emuText != null) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                        ) {
                            RailIcon("train", Modifier.size(13.dp), RailTheme.inkTertiary)
                            BasicText(
                                text = emuText,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
                            )
                        }
                    }
                    if (notesText != null) {
                        BasicText(
                            text = notesText,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.captionStyle(RailTheme.inkTertiary),
                        )
                    }
                }

                // Trailing delete button (44dp)
                RailIconButton(
                    icon = "trash",
                    contentDescription = "删除运转记录 ${entry.trainCode}",
                    onClick = onRequestDelete,
                    tint = RailTheme.inkTertiary,
                    size = 44.dp,
                    iconSize = 18.dp,
                    tag = "raillog-entry-delete",
                )
            }

            // Inline delete confirmation bar
            if (confirmingDelete) {
                RailDivider()
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    BasicText(
                        text = "确认删除这条记录？",
                        style = RailTheme.captionStyle(RailTheme.danger).copy(fontWeight = FontWeight.Medium),
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        RailButton(
                            label = "取消",
                            onClick = onCancelDelete,
                            style = RailButtonStyle.GHOST,
                            compact = true,
                        )
                        RailButton(
                            label = "删除",
                            onClick = onConfirmDelete,
                            style = RailButtonStyle.DANGER,
                            compact = true,
                            tag = "raillog-entry-delete-confirm",
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun RailLogEmptyStateCard(
    onAskAiToLog: (String) -> Unit,
) {
    RailCard(
        modifier = Modifier.fillMaxWidth(),
        tag = "raillog-empty-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            RailEmptyState(
                icon = "book",
                title = "还没有运转记录",
                body = "你录入的车次、乘车区间、铁路里程与担当车组将保存在本地离线运转本中，并按需开放给 AI Agent 进行年度里程统计、车站打卡回顾与车型收集分析。",
                tone = RailTone.ACCENT,
            )

            RailDivider()

            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                RailSectionHeader(title = "录入后可以这样问 AI")
                RAILLOG_EXAMPLE_PROMPTS.forEach { prompt ->
                    RailListRow(
                        title = "「$prompt」",
                        icon = "sparkles",
                        tone = RailTone.VIOLET,
                        onClick = { onAskAiToLog(prompt) },
                    )
                }
            }
        }
    }
}
