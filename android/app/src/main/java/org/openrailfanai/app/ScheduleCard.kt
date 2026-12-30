package org.openrailfanai.app

import android.app.DatePickerDialog
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate

@Composable
fun QueryLoadingCard(recognized: String?, stage: String, modifier: Modifier = Modifier) {
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "query-loading",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RailIconTile(
                    icon = "loader",
                    tone = RailTone.ACCENT,
                    size = 40.dp,
                    iconSize = 20.dp,
                    modifier = Modifier.testTag("query-loading-spinner"),
                )
                Column(
                    Modifier.weight(1f).testTag("query-loading-title-and-stage"),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    BasicText(
                        queryLoadingTitle(stage),
                        Modifier.testTag("query-loading-title"),
                        style = RailTheme.titleStyle(),
                    )
                    BasicText(
                        listOfNotNull(
                            recognized?.takeIf(String::isNotBlank)?.let { "已识别 $it" },
                            queryLoadingCaption(stage),
                        ).joinToString(" · "),
                        Modifier.testTag("query-loading-stage"),
                        style = RailTheme.captionStyle(),
                    )
                }
            }
            Column(
                Modifier.fillMaxWidth().testTag("query-loading-skeletons"),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Spacer(
                    Modifier.fillMaxWidth()
                        .height(14.dp)
                        .clip(RoundedCornerShape(7.dp))
                        .background(RailTheme.surfaceVariant)
                        .testTag("query-loading-skeleton-1"),
                )
                Spacer(
                    Modifier.fillMaxWidth(0.72f)
                        .height(14.dp)
                        .clip(RoundedCornerShape(7.dp))
                        .background(RailTheme.surfaceVariant)
                        .testTag("query-loading-skeleton-2"),
                )
            }
        }
    }
}

@Composable
fun DisplayResultCard(
    result: DisplayResult,
    request: ChatUiState,
    onAction: (JSONObject, String, Boolean) -> Unit,
    onRetry: () -> Unit,
    onSettings: () -> Unit,
    modifier: Modifier = Modifier,
    datePicker: ((LocalDate, (LocalDate) -> Unit) -> Unit)? = null,
    onFollowup: (String) -> Unit = {},
    onTrainTap: (String) -> Unit = {},
    onSaveRailLogEntry: (RailLogEntry) -> Unit = {},
    memoryBaseUrl: String? = null,
    memorySessionId: String? = null,
    excludedMemoryIds: Set<String> = emptySet(),
    onToggleExcludeMemory: ((String) -> Unit)? = null,
) {
    when (result) {
        is TrainComparisonDisplay -> TrainComparisonCard(result.value, modifier, onAction, onFollowup)
        is TrainScheduleDisplay -> ScheduleCard(result.value, request, modifier, onTrainTap = onTrainTap)
        is TicketFareDisplay -> StructuredFareCard(result.value, modifier, onTrainTap = onTrainTap)
        is TrainBatchDisplay -> BatchCard(result.value, request, onAction, modifier, onTrainTap = onTrainTap)
        is RoutingDisplay -> RoutingCard(result.value, request, onAction, modifier.padding(top = 4.dp))
        is RailCodeAliasDisplay -> RailCodeAliasCard(result.value, onQueryTrain = onFollowup, modifier = modifier)
        is StationScreenDisplay -> StationScreenCard(result.value, onTrainTap = onTrainTap, modifier = modifier)
        is RailNewsDisplay -> RailNewsCard(result.value, modifier) {
            onAction(result.value.refreshAction(), "刷新${result.value.heading}", false)
        }
        is RailRouteDisplay -> RailRouteCard(result.value, modifier = modifier, baseUrl = memoryBaseUrl)
        is DataExportDisplay -> DataExportCard(JSONObject(result.snapshotJson), memoryBaseUrl, modifier)
        is RailLogSummaryDisplay -> RailLogSummaryCard(result.value, onTrainTap = onTrainTap, modifier = modifier)
        is RailLogDraftDisplay -> RailLogDraftCard(result.value, onConfirmSave = onSaveRailLogEntry, modifier = modifier)
        is SpottingWindowDisplay -> SpottingWindowCard(result.value, onTrainTap = onTrainTap, modifier = modifier)
        is TransferPlanDisplay -> TransferPlanCard(result.value, onTrainTap = onTrainTap, onAskTicket = onFollowup, onLogLeg = onFollowup, modifier = modifier)
        is MemoryCandidatesDisplay -> MemoryCandidatesCard(result.value, baseUrl = memoryBaseUrl, sessionId = memorySessionId, modifier = modifier)
        is MemoryResultsDisplay -> MemoryResultsCard(result.value, excludedIds = excludedMemoryIds, onToggleExclude = onToggleExcludeMemory, modifier = modifier)
        is PhotoSpotsDisplay -> PhotoSpotResults(JSONObject(result.snapshotJson), memoryBaseUrl, modifier)
        is EmptyDisplay -> EmptyCard(result.value, onAction, modifier, datePicker)
        is ErrorDisplay -> ConnectionErrorCard(result.value, onRetry, onSettings, modifier)
        is UnsupportedDisplay -> InfoCard("暂不支持此结果格式", "旧版或未知结果保留为普通回答。", modifier)
    }
}

@Composable
private fun ScheduleCard(
    value: ScheduleResult,
    request: ChatUiState,
    modifier: Modifier,
    onTrainTap: (String) -> Unit = {},
) {
    var expanded by remember(value.trainCode, value.date, value.stops.size) { mutableStateOf(false) }
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "schedule-${value.trainCode ?: "unknown"}-${value.status}",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            // Header: icon tile + TrainTierBadge + date chip
            Row(
                Modifier.fillMaxWidth().testTag("schedule-title-row"),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailIconTile("train", tone = RailTone.ACCENT, size = 36.dp, iconSize = 18.dp)
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    val badgeShape = RoundedCornerShape(RailTheme.badgeRadius)
                    val badgeModifier = if (value.trainCode != null) {
                        Modifier.heightIn(min = 44.dp)
                            .clip(badgeShape)
                            .clickable(role = Role.Button) { onTrainTap(value.trainCode) }
                            .testTag("schedule-title")
                    } else {
                        Modifier.testTag("schedule-title")
                    }
                    TrainTierBadge(
                        trainCode = value.trainCode ?: "列车时刻",
                        trainMeta = value.trainMeta,
                        requestedOldCode = value.requestedTrainCode,
                        modifier = badgeModifier,
                    )
                    val badges = listOfNotNull(
                        value.scheduleType?.takeIf(String::isNotBlank),
                        "示例数据".takeIf { value.sampleData },
                    )
                    if (badges.isNotEmpty()) {
                        BasicText(
                            badges.joinToString(" · "),
                            Modifier.testTag("schedule-classification"),
                            style = RailTheme.captionStyle(),
                        )
                    }
                }
                value.date?.let { date ->
                    RailStatusPill(
                        text = dateLabel(date),
                        tone = RailTone.NEUTRAL,
                        icon = "calendar",
                        modifier = Modifier.testTag("schedule-date"),
                    )
                }
            }

            value.requestedTrainCode?.let { oldCode ->
                BasicText(
                    "原查询 $oldCode · 按 12306 对照转查",
                    style = RailTheme.captionStyle(),
                )
            }

            // Hero strip: departure time — track + duration — arrival time, stations underneath
            val route = listOfNotNull(value.fromStation, value.toStation).joinToString(" → ")
            val hasHeroJourney = value.startTime != null || value.arriveTime != null || route.isNotEmpty()
            if (hasHeroJourney) {
                Column(
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(RailTheme.controlRadius))
                        .background(RailTheme.surfaceVariant)
                        .padding(horizontal = 14.dp, vertical = 14.dp)
                        .testTag("schedule-route-summary"),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    if (value.startTime != null || value.arriveTime != null) {
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Column(
                                Modifier.weight(1f),
                                horizontalAlignment = Alignment.Start,
                                verticalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                BasicText(
                                    value.startTime ?: "--",
                                    style = RailTheme.heroTimeStyle(RailTheme.inkPrimary),
                                )
                                BasicText(
                                    value.fromStation ?: "始发",
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                                )
                            }
                            Column(
                                Modifier.weight(0.95f).testTag("schedule-meta"),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.spacedBy(5.dp),
                            ) {
                                value.duration?.takeIf(String::isNotBlank)?.let { dur ->
                                    Box(Modifier.testTag("schedule-duration")) {
                                        BasicText(
                                            dur,
                                            Modifier.testTag("schedule-duration-label"),
                                            style = RailTheme.tabularStyle(
                                                RailTheme.inkSecondary,
                                                sizeSp = 12f,
                                                weight = FontWeight.Medium,
                                            ),
                                        )
                                    }
                                }
                                Row(
                                    Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                                ) {
                                    Box(Modifier.size(5.dp).clip(CircleShape).background(RailTheme.accent))
                                    Spacer(Modifier.weight(1f).height(1.5.dp).background(RailTheme.outlineStrong))
                                    RailIcon("train", Modifier.size(14.dp), RailTheme.accent)
                                    Spacer(Modifier.weight(1f).height(1.5.dp).background(RailTheme.outlineStrong))
                                    Box(Modifier.size(5.dp).clip(CircleShape).background(RailTheme.accent))
                                }
                            }
                            Column(
                                Modifier.weight(1f),
                                horizontalAlignment = Alignment.End,
                                verticalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                BasicText(
                                    value.arriveTime ?: "--",
                                    style = RailTheme.heroTimeStyle(RailTheme.inkPrimary),
                                )
                                BasicText(
                                    value.toStation ?: "终到",
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                                )
                            }
                        }
                        if (route.isNotEmpty()) {
                            BasicText(
                                route,
                                Modifier.testTag("schedule-route"),
                                style = RailTheme.captionStyle(RailTheme.inkTertiary),
                            )
                        }
                    } else if (route.isNotEmpty()) {
                        BasicText(
                            route,
                            Modifier.testTag("schedule-route"),
                            style = RailTheme.titleStyle(RailTheme.inkPrimary),
                        )
                    }
                }
            }

            // Body: stops timeline or empty/failed state
            if (value.status == "failed") {
                ScheduleNotice(
                    icon = "cloud-error",
                    title = "查询失败",
                    body = value.error.orEmpty().ifBlank { "未能获取该车次时刻表，请稍后重试。" },
                    tone = RailTone.DANGER,
                )
            } else if (value.status == "empty") {
                ScheduleNotice(
                    icon = "search",
                    title = "暂无站点信息",
                    body = "未找到可显示的站点信息",
                    tone = RailTone.NEUTRAL,
                )
            } else {
                val collapsible = value.stops.size > 6
                val visibleIndices: List<Int> = if (collapsible && !expanded) {
                    listOf(0, 1, value.stops.lastIndex - 1, value.stops.lastIndex)
                } else {
                    value.stops.indices.toList()
                }
                Column(Modifier.fillMaxWidth().testTag("schedule-stations")) {
                    Row(
                        Modifier.fillMaxWidth()
                            .heightIn(min = 32.dp)
                            .clip(RoundedCornerShape(RailTheme.badgeRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box(Modifier.weight(132f)) {
                            BasicText(
                                "车站",
                                Modifier.align(Alignment.CenterStart).padding(start = 32.dp).testTag("schedule-header-station"),
                                style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                            )
                        }
                        Box(Modifier.weight(89f), contentAlignment = Alignment.Center) {
                            BasicText(
                                "到达",
                                Modifier.testTag("schedule-header-arrival"),
                                style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                            )
                        }
                        Box(Modifier.weight(92f), contentAlignment = Alignment.Center) {
                            BasicText(
                                "出发",
                                Modifier.testTag("schedule-header-departure"),
                                style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                            )
                        }
                    }
                    Spacer(Modifier.height(4.dp))
                    visibleIndices.forEachIndexed { pos, index ->
                        val stop = value.stops[index]
                        val isFirst = index == 0
                        val isLast = index == value.stops.lastIndex
                        val hasDwell = !stop.stopoverTime.isNullOrBlank()
                        val rowHeight = when {
                            hasDwell -> 54.dp
                            else -> 46.dp
                        }
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = rowHeight).testTag("schedule-stop-${index + 1}"),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box(Modifier.weight(132f).height(rowHeight), contentAlignment = Alignment.CenterStart) {
                                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                    val lineColor = RailTheme.accent.copy(alpha = 0.35f)
                                    val dotColor = RailTheme.accent
                                    val holeColor = RailTheme.surface
                                    Canvas(Modifier.width(28.dp).height(rowHeight).testTag("schedule-timeline-${index + 1}")) {
                                        val x = size.width / 2f
                                        val centerY = size.height / 2f
                                        val stroke = 2.dp.toPx()
                                        if (!isFirst) drawLine(lineColor, Offset(x, 0f), Offset(x, centerY), stroke, cap = StrokeCap.Round)
                                        if (!isLast) drawLine(lineColor, Offset(x, centerY), Offset(x, size.height), stroke, cap = StrokeCap.Round)
                                        if (isFirst || isLast) {
                                            drawCircle(dotColor.copy(alpha = 0.18f), radius = 7.dp.toPx(), center = Offset(x, centerY))
                                            drawCircle(dotColor, radius = 4.2.dp.toPx(), center = Offset(x, centerY))
                                        } else {
                                            drawCircle(dotColor, radius = 3.5.dp.toPx(), center = Offset(x, centerY))
                                            drawCircle(holeColor, radius = 1.6.dp.toPx(), center = Offset(x, centerY))
                                        }
                                    }
                                    Column(
                                        Modifier.weight(1f).padding(start = 4.dp),
                                        verticalArrangement = Arrangement.Center,
                                    ) {
                                        BasicText(
                                            stop.station ?: "—",
                                            Modifier.testTag("schedule-station-${index + 1}"),
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(
                                                fontSize = 14.5.sp,
                                                lineHeight = 19.sp,
                                                fontWeight = if (isFirst || isLast) FontWeight.SemiBold else FontWeight.Normal,
                                            ),
                                        )
                                        if (!stop.stopoverTime.isNullOrBlank()) {
                                            BasicText(
                                                stop.stopoverTime,
                                                Modifier.testTag("schedule-stopover-${index + 1}"),
                                                style = RailTheme.captionStyle(RailTheme.inkTertiary),
                                            )
                                        }
                                    }
                                }
                            }
                            Box(Modifier.weight(89f).height(rowHeight), contentAlignment = Alignment.Center) {
                                val time = stop.arriveTime ?: "--"
                                BasicText(
                                    time,
                                    Modifier.testTag("schedule-arrival-${index + 1}"),
                                    style = RailTheme.tabularStyle(
                                        color = if (time == "--") RailTheme.inkTertiary else RailTheme.inkPrimary,
                                        sizeSp = 14.5f,
                                        weight = if (isLast) FontWeight.SemiBold else FontWeight.Normal,
                                    ),
                                )
                            }
                            Box(Modifier.weight(92f).height(rowHeight), contentAlignment = Alignment.Center) {
                                val time = stop.startTime ?: "--"
                                BasicText(
                                    time,
                                    Modifier.testTag("schedule-departure-${index + 1}"),
                                    style = RailTheme.tabularStyle(
                                        color = if (time == "--") RailTheme.inkTertiary else RailTheme.inkPrimary,
                                        sizeSp = 14.5f,
                                        weight = if (isFirst) FontWeight.SemiBold else FontWeight.Normal,
                                    ),
                                )
                            }
                        }
                        if (collapsible && !expanded && pos == 1) {
                            RailButton(
                                label = "展开全部 ${value.stops.size} 站（已折叠 ${value.stops.size - 4} 站）",
                                onClick = { expanded = true },
                                modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
                                style = RailButtonStyle.GHOST,
                                icon = "chevron-down",
                                compact = true,
                                tag = "schedule-stops-expand",
                            )
                        } else if (pos < visibleIndices.lastIndex) {
                            RailDivider(inset = 32.dp)
                        }
                    }
                    if (collapsible && expanded) {
                        RailButton(
                            label = "收起经停",
                            onClick = { expanded = false },
                            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                            style = RailButtonStyle.GHOST,
                            icon = "chevron-up",
                            compact = true,
                            tag = "schedule-stops-collapse",
                        )
                    }
                }
            }

            if (value.timeBasis == "reference") {
                InfoNote(
                    icon = "info",
                    text = "以下为图定计划时刻，不代表当天实际运行时刻或正晚点状态。",
                    tag = "schedule-source-note",
                    tone = RailTone.INFO,
                )
            }
            if (value.timeBasis == "stations_only") {
                InfoNote(
                    icon = "info",
                    text = "当日时刻不可用，以上仅显示站名。",
                    tag = "schedule-source-note",
                    tone = RailTone.WARNING,
                )
            }

            QueryDetailsPanel(
                source = value.sources.firstOrNull(),
                date = value.date,
                timeBasis = value.scheduleType,
                sampleData = value.sampleData,
                request = request,
                sourceRowMinHeight = 40,
            )
        }
    }
}

@Composable
private fun RoutingCard(
    value: RoutingResult,
    request: ChatUiState,
    onAction: (JSONObject, String, Boolean) -> Unit,
    modifier: Modifier,
) {
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            contentPadding = PaddingValues(16.dp),
            tag = "routing-result",
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Row(
                    Modifier.fillMaxWidth().testTag("routing-title-row"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    RailIconTile("repeat", tone = RailTone.ACCENT, size = 36.dp, iconSize = 18.dp)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        BasicText(
                            value.query ?: "车组交路",
                            Modifier.testTag("routing-title"),
                            style = RailTheme.titleStyle().copy(fontWeight = FontWeight.Bold),
                        )
                        if (value.focusDate.isNullOrBlank()) {
                            BasicText(
                                "最近交路记录 · 按原始日期展示",
                                style = RailTheme.captionStyle(),
                            )
                        } else {
                            BasicText(
                                "${dateLabel(value.focusDate)} · 交路记录",
                                Modifier.testTag("routing-date-record"),
                                style = RailTheme.captionStyle(),
                            )
                        }
                    }
                    if (value.sampleData) {
                        RailStatusPill(
                            text = "示例数据",
                            tone = RailTone.NEUTRAL,
                            modifier = Modifier.testTag("routing-sample-badge"),
                        )
                    }
                }

                InfoNote(
                    icon = "clock",
                    text = value.timeSemantics ?: "以下为记录时间，不是列车到发时间。",
                    tag = "routing-time-semantics",
                    tone = RailTone.INFO,
                )

                Column(Modifier.fillMaxWidth().testTag("routing-records")) {
                    Row(
                        Modifier.fillMaxWidth()
                            .heightIn(min = 34.dp)
                            .clip(RoundedCornerShape(RailTheme.badgeRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(horizontal = 12.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box(Modifier.weight(0.48f)) {
                            BasicText(
                                if (value.queryKind == "train") "担当车组" else "车次",
                                Modifier.testTag("routing-header-train"),
                                style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                            )
                        }
                        Box(Modifier.weight(0.52f)) {
                            BasicText(
                                "记录时间",
                                Modifier.testTag("routing-header-time"),
                                style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                            )
                        }
                    }

                    value.records.forEachIndexed { index, record ->
                        val train = record.optString("train_code").takeIf(String::isNotBlank) ?: "—"
                        val openTrainSchedule: () -> Unit = {
                            onAction(
                                action(
                                    "train_schedule_batch",
                                    "trains" to listOf(train),
                                    "date" to (value.focusDate ?: record.optString("date")),
                                ),
                                "查询 $train 的时刻表",
                                false,
                            )
                        }
                        val units = record.optJSONArray("units")
                        val labels = if (units == null) emptyList() else (0 until units.length()).mapNotNull {
                            units.optJSONObject(it)?.optString("emu_no_display")?.takeIf(String::isNotBlank)
                        }
                        Row(
                            Modifier.fillMaxWidth()
                                .heightIn(min = 56.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .clickable(role = Role.Button, onClick = openTrainSchedule)
                                .testTag("routing-record-$train")
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Column(
                                Modifier.weight(0.48f),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                BasicText(
                                    if (value.queryKind == "train") labels.joinToString(" + ").ifBlank { "车组未提供" } else train,
                                    Modifier.testTag("routing-train-$train"),
                                    style = RailTheme.tabularStyle(
                                        RailTheme.inkPrimary,
                                        sizeSp = if (value.queryKind == "train") 14.5f else 17f,
                                        weight = FontWeight.Bold,
                                    ),
                                )
                                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                                    if (record.optBoolean("coupled")) {
                                        RailStatusPill("重联", tone = RailTone.ACCENT)
                                    }
                                    if (value.queryKind != "train" && labels.size > 1) {
                                        BasicText(
                                            labels.joinToString(" + "),
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            style = RailTheme.captionStyle(),
                                        )
                                    }
                                }
                            }
                            Column(
                                Modifier.weight(0.52f),
                                verticalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                BasicText(
                                    if (value.focusDate.isNullOrBlank()) {
                                        "${record.optString("date")}\n${record.optString("time", "—")}"
                                    } else {
                                        record.optString("time", "—")
                                    },
                                    Modifier.testTag("routing-time-$train"),
                                    style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 15.5f, weight = FontWeight.SemiBold),
                                )
                                BasicText(
                                    "查看该车次时刻",
                                    Modifier.testTag("routing-record-link-$train"),
                                    style = RailTheme.captionStyle(RailTheme.accent),
                                )
                            }
                            RailIcon("chevron", Modifier.size(16.dp), RailTheme.inkTertiary, "routing-record-chevron-$train")
                        }
                        if (index < value.records.lastIndex) RailDivider(inset = 12.dp)
                    }
                }

                QueryDetailsPanel(value.sources.firstOrNull(), value.focusDate, value.timeSemantics, value.sampleData, request)
            }
        }

        if (!value.focusDate.isNullOrBlank()) {
            val codes = value.records.mapNotNull { it.optString("train_code").takeIf(String::isNotBlank) }.distinct()
            RailButton(
                label = "查询这${chineseCount(codes.size)}趟车的时刻表",
                onClick = {
                    onAction(
                        action("train_schedule_batch", "trains" to codes, "date" to value.focusDate),
                        "查询 ${codes.size} 趟车的时刻表",
                        false,
                    )
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.TONAL,
                icon = "clock",
                compact = true,
                tag = "routing-batch",
            )
        }

        InfoNote(
            icon = "info",
            text = "记录可能不完整，以实际运行情况为准。",
            tag = "routing-integrity-note",
            tone = RailTone.NEUTRAL,
        )
    }
}

@Composable
private fun BatchCard(
    value: BatchScheduleResult,
    request: ChatUiState,
    onAction: (JSONObject, String, Boolean) -> Unit,
    modifier: Modifier,
    onTrainTap: (String) -> Unit = {},
) {
    val scheduleItems = value.items.filterIsInstance<TrainScheduleDisplay>()
    val succeeded = scheduleItems.count { it.value.status == "success" }
    var expandedTrain by remember(value) { mutableStateOf<String?>(null) }
    var showAll by remember(value) { mutableStateOf(false) }
    Column(modifier.fillMaxWidth().testTag("batch-result"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            contentPadding = PaddingValues(16.dp),
            tag = "batch-card",
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    Modifier.fillMaxWidth().testTag("batch-title-row"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    RailIconTile("list", tone = RailTone.ACCENT, size = 36.dp, iconSize = 18.dp)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        BasicText(
                            "时刻对比",
                            Modifier.testTag("batch-heading"),
                            style = RailTheme.titleStyle(),
                        )
                        BasicText(
                            "点击任意车次展开完整停站时刻",
                            style = RailTheme.captionStyle(),
                        )
                    }
                    RailStatusPill(
                        text = "$succeeded / ${value.items.size} 已返回",
                        tone = if (succeeded == value.items.size) RailTone.POSITIVE else RailTone.WARNING,
                        modifier = Modifier.testTag("batch-count"),
                    )
                }
                val visibleItems = if (showAll || scheduleItems.size <= 5) scheduleItems else scheduleItems.take(5)
                Column(Modifier.fillMaxWidth()) {
                    visibleItems.forEachIndexed { index, item ->
                        val s = item.value
                        val trainCode = s.trainCode ?: "unknown"
                        val key = "${trainCode}_$index"
                        val isOpen = expandedTrain == key
                        Column(Modifier.fillMaxWidth()) {
                            Row(
                                Modifier.fillMaxWidth()
                                    .heightIn(min = 58.dp)
                                    .clip(RoundedCornerShape(12.dp))
                                    .clickable(role = Role.Button) { expandedTrain = if (isOpen) null else key }
                                    .testTag("batch-row-$trainCode")
                                    .padding(vertical = 8.dp, horizontal = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        BasicText(
                                            s.trainCode ?: "—",
                                            Modifier.testTag("batch-train-$trainCode"),
                                            style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 15f, weight = FontWeight.Bold),
                                        )
                                        if (!s.startTime.isNullOrBlank() || !s.arriveTime.isNullOrBlank()) {
                                            BasicText(
                                                "${s.startTime ?: "--:--"} → ${s.arriveTime ?: "--:--"}",
                                                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13.5f, weight = FontWeight.Medium),
                                            )
                                        }
                                    }
                                    val sub = listOfNotNull(
                                        listOfNotNull(s.fromStation, s.toStation).takeIf { it.size == 2 }?.joinToString("→"),
                                        s.duration,
                                        s.stops.takeIf { it.isNotEmpty() }?.let { "${it.size}站" },
                                    ).joinToString(" · ")
                                    if (sub.isNotBlank()) {
                                        BasicText(sub, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.captionStyle())
                                    }
                                }
                                BatchItemStatus(s.status, trainCode)
                                RailIcon(if (isOpen) "chevron-up" else "chevron-down", Modifier.size(16.dp), RailTheme.inkTertiary)
                            }
                            RailReveal(isOpen) {
                                Box(Modifier.fillMaxWidth().padding(bottom = 10.dp)) {
                                    ScheduleCard(s, request, Modifier, onTrainTap = onTrainTap)
                                }
                            }
                        }
                        if (index < visibleItems.lastIndex) RailDivider()
                    }
                }
                if (scheduleItems.size > 5) {
                    RailButton(
                        label = if (showAll) "收起列表" else "展开全部 ${scheduleItems.size} 趟",
                        onClick = { showAll = !showAll },
                        modifier = Modifier.fillMaxWidth(),
                        style = RailButtonStyle.GHOST,
                        icon = if (showAll) "chevron-up" else "chevron-down",
                        compact = true,
                    )
                }
            }
        }

        val failed = scheduleItems.filter { it.value.status == "failed" }
        if (failed.isNotEmpty()) {
            val failedCodes = failed.mapNotNull { it.value.trainCode }
            RailButton(
                label = "仅重试 ${failedCodes.joinToString("、")}",
                onClick = {
                    onAction(
                        action("train_schedule_batch", "trains" to failedCodes, "date" to failed.firstNotNullOfOrNull { it.value.date }),
                        "重试 ${failedCodes.joinToString("、")} 的时刻查询",
                        true,
                    )
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.TONAL,
                icon = "refresh",
                compact = true,
                tag = "batch-retry-failed",
            )
            Box(Modifier.fillMaxWidth().testTag("batch-retain-success"), contentAlignment = Alignment.Center) {
                BasicText(
                    "保留已查到的结果",
                    Modifier.testTag("batch-retain-success-text"),
                    style = RailTheme.captionStyle(),
                )
            }
        }
    }
}

@Composable
private fun EmptyCard(
    value: EmptyResult,
    onAction: (JSONObject, String, Boolean) -> Unit,
    modifier: Modifier,
    datePicker: ((LocalDate, (LocalDate) -> Unit) -> Unit)?,
) {
    val context = LocalContext.current
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(20.dp),
        tag = "routing-empty",
    ) {
        Column(
            Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            RailIconTile(
                icon = "search",
                tone = RailTone.NEUTRAL,
                size = 52.dp,
                iconSize = 24.dp,
                modifier = Modifier.testTag("empty-icon-group"),
            )
            BasicText(
                "未找到当天交路记录",
                Modifier.testTag("empty-title"),
                style = RailTheme.titleStyle().copy(textAlign = TextAlign.Center),
            )
            BasicText(
                "暂无记录，不能据此判断停运。",
                Modifier.testTag("empty-message"),
                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(textAlign = TextAlign.Center),
            )
            Row(
                Modifier.clip(RoundedCornerShape(999.dp))
                    .background(RailTheme.surfaceVariant)
                    .padding(horizontal = 12.dp, vertical = 6.dp)
                    .testTag("empty-date-pill"),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                RailIcon("calendar", Modifier.size(15.dp), RailTheme.inkSecondary, semanticTag = "empty-date-icon")
                BasicText(
                    value.date?.let(::dateLabel) ?: "选择日期",
                    Modifier.testTag("empty-date"),
                    style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 13.5f, weight = FontWeight.Medium),
                )
            }
            Spacer(Modifier.height(2.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                RailButton(
                    label = "更换日期",
                    onClick = {
                        val initial = runCatching { LocalDate.parse(value.date) }.getOrElse { LocalDate.now() }
                        val selected: (LocalDate) -> Unit = { picked ->
                            val date = picked.toString()
                            onAction(action("emu_routing", "query" to value.query, "date" to date), "查询 $date 的交路记录", false)
                        }
                        if (datePicker != null) datePicker(initial, selected)
                        else DatePickerDialog(context, { _, year, month, day ->
                            selected(LocalDate.of(year, month + 1, day))
                        }, initial.year, initial.monthValue - 1, initial.dayOfMonth).show()
                    },
                    modifier = Modifier.weight(1f),
                    style = RailButtonStyle.OUTLINE,
                    icon = "calendar",
                    compact = true,
                    tag = "empty-change-date",
                )
                RailButton(
                    label = "查看最近记录",
                    onClick = {
                        onAction(action("emu_routing", "query" to value.query, "date" to null, "recent" to true), "查看最近交路记录", false)
                    },
                    modifier = Modifier.weight(1f),
                    style = RailButtonStyle.TONAL,
                    icon = "history",
                    compact = true,
                    tag = "empty-recent",
                )
            }
            BasicText(
                "历史记录将单独标注日期",
                Modifier.testTag("empty-history-note"),
                style = RailTheme.captionStyle(RailTheme.inkTertiary),
            )
        }
    }
}

@Composable
private fun ConnectionErrorCard(
    value: ErrorResult,
    onRetry: () -> Unit,
    onSettings: () -> Unit,
    modifier: Modifier,
) {
    var expanded by remember(value) { mutableStateOf(false) }
    val category = mainErrorCategory(value.message.orEmpty())
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "connection-error",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RailIconTile(
                    icon = "cloud-error",
                    tone = RailTone.DANGER,
                    size = 48.dp,
                    iconSize = 24.dp,
                    modifier = Modifier.testTag("error-icon"),
                )
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    BasicText(
                        mainErrorTitle(value.message.orEmpty()),
                        Modifier.testTag("error-title"),
                        style = RailTheme.titleStyle(),
                    )
                    val metaTag = listOfNotNull(value.errorId, value.errorType).joinToString(" · ")
                    BasicText(
                        if (metaTag.isNotBlank()) "错误追踪：$metaTag" else "你的提问已保留，可稍后重试。",
                        Modifier.testTag("error-explanation"),
                        style = RailTheme.captionStyle(),
                    )
                }
            }

            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                RailButton(
                    label = "重试",
                    onClick = onRetry,
                    modifier = Modifier.weight(1f),
                    style = RailButtonStyle.PRIMARY,
                    icon = "refresh",
                    compact = true,
                    tag = "connection-retry",
                )
                if (category == "service") {
                    RailButton(
                        label = "查看错误详情",
                        onClick = { expanded = !expanded },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.TONAL,
                        compact = true,
                        tag = "connection-settings",
                    )
                } else {
                    RailButton(
                        label = "检查模型设置",
                        onClick = onSettings,
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.TONAL,
                        icon = "settings",
                        compact = true,
                        tag = "connection-settings",
                    )
                }
            }

            val detailsShape = RoundedCornerShape(12.dp)
            Column(
                Modifier.fillMaxWidth()
                    .clip(detailsShape)
                    .background(RailTheme.surfaceVariant),
            ) {
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = 44.dp)
                        .clip(detailsShape)
                        .clickable(role = Role.Button) { expanded = !expanded }
                        .testTag("error-details-toggle")
                        .padding(horizontal = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    BasicText(
                        "错误详情",
                        Modifier.testTag("error-details-label"),
                        style = RailTheme.labelStyle(RailTheme.inkSecondary),
                    )
                    RailIcon(
                        if (expanded) "chevron-up" else "chevron-down",
                        Modifier.size(16.dp),
                        RailTheme.inkSecondary,
                        "error-details-chevron",
                    )
                }
                if (expanded) {
                    val clipboard = androidx.compose.ui.platform.LocalClipboardManager.current
                    var copied by remember(value) { mutableStateOf(false) }
                    val logText = value.errorDetail?.takeIf(String::isNotBlank) ?: value.message ?: "查询失败"
                    RailDivider(inset = 12.dp)
                    Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        BasicText(
                            logText,
                            style = RailTheme.captionStyle(RailTheme.inkSecondary).copy(
                                fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
                            ),
                        )
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                            RailButton(
                                label = if (copied) "已复制日志" else "复制错误日志",
                                onClick = {
                                    clipboard.setText(androidx.compose.ui.text.AnnotatedString(logText))
                                    copied = true
                                },
                                style = RailButtonStyle.TONAL,
                                compact = true,
                                tag = "error-copy-log",
                            )
                        }
                    }
                }
            }

            if (category == "auth") {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    BasicText(
                        "API Key",
                        Modifier.testTag("api-key-label"),
                        style = RailTheme.labelStyle(RailTheme.inkPrimary),
                    )
                    val keyShape = RoundedCornerShape(10.dp)
                    Row(
                        Modifier.fillMaxWidth()
                            .heightIn(min = 44.dp)
                            .clip(keyShape)
                            .background(RailTheme.dangerContainer)
                            .border(1.dp, RailTheme.danger.copy(alpha = 0.45f), keyShape)
                            .testTag("api-key-field")
                            .padding(horizontal = 12.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        BasicText("••••••••••••••••", style = RailTheme.bodyStyle(RailTheme.inkPrimary))
                        RailIcon("warning", Modifier.size(18.dp), RailTheme.danger, "api-key-error-icon")
                    }
                    BasicText(
                        "密钥无效，请检查后重试",
                        Modifier.testTag("api-key-error"),
                        style = RailTheme.captionStyle(RailTheme.danger),
                    )
                }
            }
        }
    }
}

@Composable
fun QueryDetailsPanel(
    source: String?,
    date: String?,
    timeBasis: String?,
    sampleData: Boolean,
    request: ChatUiState,
    modifier: Modifier = Modifier,
    sourceRowMinHeight: Int = 42,
) {
    var expanded by remember(source, date, timeBasis, request.requestId) { mutableStateOf(false) }
    var showLogs by remember(request.requestId) { mutableStateOf(false) }
    val panelShape = RoundedCornerShape(12.dp)
    Column(modifier.fillMaxWidth().testTag("query-details-host"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Column(
            Modifier.fillMaxWidth()
                .clip(panelShape)
                .background(RailTheme.surfaceVariant)
                .testTag("query-details"),
        ) {
            Column(Modifier.fillMaxWidth().testTag("details-heading-and-source")) {
                if (expanded) {
                    Row(
                        Modifier.fillMaxWidth()
                            .heightIn(min = 44.dp)
                            .clip(panelShape)
                            .clickable(role = Role.Button) { expanded = false }
                            .padding(horizontal = 12.dp)
                            .testTag("query-details-toggle"),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        BasicText(
                            "查询详情",
                            Modifier.testTag("query-details-title"),
                            style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                        )
                        RailIcon("chevron-up", Modifier.size(16.dp), RailTheme.inkSecondary, "query-details-chevron")
                    }
                    RailDivider(inset = 12.dp)
                }
                val effectiveMinHeight = maxOf(sourceRowMinHeight, 44).dp
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = effectiveMinHeight)
                        .padding(horizontal = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    SourceLink(source, sourceLabel(source), "details-source", Modifier.weight(1f), expanded = expanded)
                    if (expanded && sampleData) {
                        RailStatusPill("示例数据", tone = RailTone.NEUTRAL, modifier = Modifier.testTag("details-sample-badge"))
                    }
                    if (!expanded) {
                        Row(
                            Modifier.heightIn(min = 44.dp)
                                .clip(RoundedCornerShape(8.dp))
                                .clickable(role = Role.Button) { expanded = true }
                                .padding(horizontal = 6.dp)
                                .testTag("query-details-toggle"),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            BasicText("查询详情", style = RailTheme.captionStyle(RailTheme.inkSecondary))
                            RailIcon(
                                if (source?.contains("rail.re") == true) "chevron" else "chevron-down",
                                Modifier.size(15.dp),
                                RailTheme.inkTertiary,
                                "query-details-chevron",
                            )
                        }
                    }
                }
            }
            if (expanded) {
                RailDivider(inset = 12.dp)
                Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)) {
                    DetailRow("数据日期", date?.let(::dateLabel), "details-date")
                    DetailRow("时间口径", timeBasis, "details-time-basis")
                    DetailRow("查询耗时", request.latencyMs?.let { "%.1f 秒".format(it / 1000.0) }, "details-latency")
                    DetailRow("用量", request.usageJson.let(::tokenLabel), "details-usage")
                }
            }
        }
        if (expanded && request.processLogs.isNotEmpty()) {
            val logShape = RoundedCornerShape(12.dp)
            Column(
                Modifier.fillMaxWidth()
                    .clip(logShape)
                    .background(RailTheme.surfaceVariant),
            ) {
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = 44.dp)
                        .clip(logShape)
                        .clickable(role = Role.Button) { showLogs = !showLogs }
                        .testTag("technical-log-toggle")
                        .padding(horizontal = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    RailIcon("file", Modifier.size(18.dp), RailTheme.inkSecondary, "technical-log-file-icon")
                    BasicText(
                        if (showLogs) "收起技术日志" else "查看技术日志",
                        Modifier.weight(1f).testTag("technical-log-label"),
                        style = RailTheme.labelStyle(RailTheme.inkPrimary),
                    )
                    RailIcon(
                        if (showLogs) "chevron-up" else "chevron",
                        Modifier.size(16.dp),
                        RailTheme.inkSecondary,
                        "technical-log-chevron",
                    )
                }
                if (showLogs) {
                    RailDivider(inset = 12.dp)
                    Column(
                        Modifier.fillMaxWidth().padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        request.processLogs.forEach {
                            BasicText(
                                it,
                                Modifier.testTag("technical-log-entry"),
                                style = RailTheme.captionStyle(RailTheme.inkSecondary),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SourceLink(
    url: String?,
    label: String,
    tag: String? = null,
    modifier: Modifier = Modifier,
    expanded: Boolean = false,
) {
    if (url.isNullOrBlank()) return
    val context = LocalContext.current
    Row(
        modifier.fillMaxWidth()
            .heightIn(min = 44.dp)
            .clip(RoundedCornerShape(8.dp))
            .clickable(role = Role.Button) { runCatching { AppLinkBrowser.open(context, url) } }
            .then(if (tag == null) Modifier else Modifier.testTag(tag)),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (expanded) {
            RailIconTile("link", tone = RailTone.ACCENT, size = 28.dp, iconSize = 15.dp)
        } else {
            RailIcon("link", Modifier.size(16.dp), RailTheme.inkTertiary, "${tag ?: "source"}-icon")
        }
        BasicText(
            label,
            Modifier.weight(1f).then(if (tag == null) Modifier else Modifier.testTag("$tag-label")),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            style = if (expanded) RailTheme.labelStyle(RailTheme.inkPrimary) else RailTheme.captionStyle(RailTheme.inkSecondary),
        )
    }
}

@Composable
private fun DetailRow(label: String, value: String?, tag: String) {
    if (value.isNullOrBlank()) return
    Row(
        Modifier.fillMaxWidth()
            .heightIn(min = 34.dp)
            .testTag(tag)
            .padding(vertical = 6.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicText(label, Modifier.testTag("$tag-label"), style = RailTheme.captionStyle(RailTheme.inkSecondary))
        BasicText(
            value,
            Modifier.testTag("$tag-value"),
            style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 12.5f, weight = FontWeight.Medium),
        )
    }
}

@Composable
private fun BatchItemStatus(status: String, trainCode: String) {
    val success = status == "success"
    RailStatusPill(
        text = if (success) "已查到" else "暂未返回",
        tone = if (success) RailTone.POSITIVE else RailTone.WARNING,
        icon = if (success) "check" else "warning",
        modifier = Modifier.testTag("batch-status-$trainCode"),
    )
}

@Composable
private fun ScheduleNotice(icon: String, title: String, body: String, tone: RailTone) {
    val (bg, fg) = tone.colors()
    Row(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(bg)
            .padding(12.dp),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        RailIcon(icon, Modifier.padding(top = 2.dp).size(18.dp), fg)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            BasicText(title, style = RailTheme.labelStyle(fg).copy(fontWeight = FontWeight.SemiBold))
            if (body.isNotBlank()) {
                BasicText(body, style = RailTheme.captionStyle(if (tone == RailTone.DANGER) fg else RailTheme.inkSecondary))
            }
        }
    }
}

@Composable
private fun InfoCard(title: String, detail: String, modifier: Modifier = Modifier) {
    RailCard(modifier = modifier.fillMaxWidth(), contentPadding = PaddingValues(16.dp)) {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            RailCardHeader(title = title, icon = "info", tone = RailTone.NEUTRAL)
            if (detail.isNotBlank()) {
                BasicText(detail, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
            }
        }
    }
}

@Composable
private fun InfoNote(
    icon: String,
    text: String,
    tag: String? = null,
    tone: RailTone = RailTone.NEUTRAL,
    modifier: Modifier = Modifier,
) {
    val (bg, fg) = tone.colors()
    Row(
        modifier.fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(bg)
            .then(if (tag == null) Modifier else Modifier.testTag(tag))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        RailIcon(icon, Modifier.padding(top = 1.dp).size(16.dp), fg)
        BasicText(
            text,
            Modifier.weight(1f).then(if (tag == null) Modifier else Modifier.testTag("$tag-text")),
            style = RailTheme.captionStyle(if (tone == RailTone.NEUTRAL) RailTheme.inkSecondary else fg),
        )
    }
}

private fun action(kind: String, vararg fields: Pair<String, Any?>): JSONObject = JSONObject().put("kind", kind).also { json ->
    fields.forEach { (key, value) ->
        val normalized = when (value) {
            is Iterable<*> -> JSONArray().also { array -> value.forEach { array.put(it) } }
            else -> value
        }
        json.put(key, normalized)
    }
}

private fun dateLabel(value: String): String = runCatching {
    LocalDate.parse(value.take(10)).let { "%02d月%02d日".format(it.monthValue, it.dayOfMonth) }
}.getOrDefault(value)

private fun sourceLabel(url: String?): String = if (url?.contains("rail.re") == true) "rail.re · 交路记录" else "12306 · 列车时刻"

private fun tokenLabel(json: String): String = runCatching {
    JSONObject(json).optInt("total_tokens").takeIf { it > 0 }?.let { String.format(java.util.Locale.US, "%,d Token", it) } ?: ""
}.getOrDefault("")

private fun chineseCount(value: Int): String = when (value) {
    1 -> "一"; 2 -> "二"; 3 -> "三"; 4 -> "四"; 5 -> "五"; else -> value.toString()
}

internal fun queryLoadingTitle(stage: String): String = when {
    stage == "intent" || stage == "extract" -> "正在理解你的问题…"
    stage == "retrieve" || stage.contains("生成") -> "正在生成回复…"
    stage.contains("连接") || stage.contains("检索") || stage.contains("查询") -> "正在检索相关资料…"
    else -> "正在处理你的问题…"
}

private fun queryLoadingCaption(stage: String): String = when (stage) {
    "intent" -> "正在分析提问"
    "extract" -> "正在确认查询条件"
    "retrieve" -> "正在整理已返回结果"
    "" -> "请稍候"
    else -> stage
}
