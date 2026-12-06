package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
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
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

private const val STATION_SCREEN_COLLAPSE_LIMIT = 8

@Composable
fun StationScreenCard(
    value: StationScreenResult,
    onTrainTap: (String) -> Unit = {},
    onRefresh: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    var selectedDirection by remember(value) { mutableStateOf("all") }
    var selectedBucket by remember(value) { mutableStateOf("all") }
    var expanded by remember(value, selectedDirection, selectedBucket) { mutableStateOf(false) }

    val directionOptions = listOf(
        "all" to "全部",
        "origin" to "始发",
        "pass" to "经停",
        "terminal" to "终到",
    )
    val bucketOptions = listOf(
        "all" to "全部",
        "high_speed" to "高速",
        "emu" to "动集",
        "conventional" to "普速",
    )

    val filteredRows = remember(value.rows, selectedDirection, selectedBucket) {
        value.rows.filter { row ->
            val dirMatch = selectedDirection == "all" ||
                normalizeScreenDirection(row.direction) == selectedDirection
            val bucketMatch = selectedBucket == "all" ||
                RailTheme.filterBucket(row.trainMeta?.tier, row.trainCode) == selectedBucket
            dirMatch && bucketMatch
        }
    }

    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(RailTheme.space4),
        tag = "station-screen-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            // Header: icon tile + station name & meta + optional refresh button
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RailIconTile(
                    icon = "monitor",
                    tone = RailTone.INFO,
                    size = 36.dp,
                    iconSize = 18.dp,
                )
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    BasicText(
                        text = "${value.station?.takeIf(String::isNotBlank) ?: "车站"} · 实时大屏",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("station-screen-title"),
                        style = RailTheme.titleStyle(RailTheme.inkPrimary),
                    )
                    val metaParts = buildList {
                        value.date?.takeIf(String::isNotBlank)?.let { add(it) }
                        add("共 ${value.total} 趟")
                    }
                    BasicText(
                        text = metaParts.joinToString(" · "),
                        modifier = Modifier.testTag("station-screen-meta"),
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
                    )
                }
                if (onRefresh != null) {
                    RailButton(
                        label = "刷新",
                        onClick = onRefresh,
                        style = RailButtonStyle.TONAL,
                        icon = "refresh",
                        compact = true,
                        tag = "station-screen-refresh",
                    )
                }
            }

            // Filter row (when rows >= 2): direction + speed tier as RailChips
            if (value.rows.size >= 2) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .testTag("station-screen-filter-row"),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    directionOptions.forEach { (key, label) ->
                        RailChip(
                            label = label,
                            selected = selectedDirection == key,
                            tag = "station-filter-dir-$key",
                            onClick = { selectedDirection = key },
                        )
                    }
                    Box(
                        modifier = Modifier
                            .padding(horizontal = 4.dp)
                            .width(1.dp)
                            .height(18.dp)
                            .background(RailTheme.outlineSubtle),
                    )
                    bucketOptions.forEach { (key, label) ->
                        RailChip(
                            label = label,
                            selected = selectedBucket == key,
                            tag = "station-filter-tier-$key",
                            onClick = { selectedBucket = key },
                        )
                    }
                }
            }

            // Body: error / empty / filter-empty / departure-board rows
            when {
                value.status == "failed" || !value.error.isNullOrBlank() -> {
                    RailEmptyState(
                        icon = "warning",
                        title = "车站大屏获取失败",
                        body = value.error?.takeIf(String::isNotBlank) ?: "车站大屏查询失败，请稍后重试。",
                        tone = RailTone.DANGER,
                        actionLabel = if (onRefresh != null) "重试" else null,
                        onAction = onRefresh,
                        modifier = Modifier.testTag("station-screen-error"),
                    )
                }

                value.rows.isEmpty() -> {
                    RailEmptyState(
                        icon = "monitor",
                        title = "暂无车次记录",
                        body = "未获取到车次记录（可能超出查询窗口、电报码异常或当日无车）",
                        tone = RailTone.NEUTRAL,
                        modifier = Modifier.testTag("station-screen-empty"),
                    )
                }

                filteredRows.isEmpty() -> {
                    RailEmptyState(
                        icon = "filter",
                        title = "暂无匹配车次",
                        body = "当前筛选条件下暂无匹配车次",
                        tone = RailTone.NEUTRAL,
                        actionLabel = "重置筛选",
                        onAction = {
                            selectedDirection = "all"
                            selectedBucket = "all"
                        },
                        modifier = Modifier.testTag("station-screen-filter-empty"),
                    )
                }

                else -> {
                    val collapsible = filteredRows.size > STATION_SCREEN_COLLAPSE_LIMIT
                    val visibleRows = if (collapsible && !expanded) {
                        filteredRows.take(STATION_SCREEN_COLLAPSE_LIMIT)
                    } else {
                        filteredRows
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("station-screen-rows"),
                    ) {
                        visibleRows.forEachIndexed { index, row ->
                            if (index > 0) {
                                RailDivider()
                            }
                            StationScreenItemRow(
                                row = row,
                                onClick = { onTrainTap(row.trainCode) },
                            )
                        }
                        if (collapsible) {
                            Spacer(Modifier.height(8.dp))
                            RailButton(
                                label = if (expanded) "收起列表" else "展开全部 ${filteredRows.size} 趟",
                                onClick = { expanded = !expanded },
                                modifier = Modifier.fillMaxWidth(),
                                style = if (expanded) RailButtonStyle.GHOST else RailButtonStyle.TONAL,
                                icon = if (expanded) "chevron-up" else "chevron-down",
                                compact = true,
                                tag = if (expanded) "station-screen-collapse" else "station-screen-expand",
                            )
                        }
                    }
                }
            }

            // Footer: fetchedAt + sources + note
            val showFetched = !value.fetchedAt.isNullOrBlank()
            val showSources = value.sources.isNotEmpty()
            val showNote = !value.note.isNullOrBlank()
            if (showFetched || showSources || showNote) {
                RailDivider()
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("station-screen-footer"),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    if (showNote) {
                        BasicText(
                            text = value.note.orEmpty(),
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                    val footerMeta = buildList {
                        if (showFetched) add("采样：${value.fetchedAt}")
                        if (showSources) add("来源：${value.sources.joinToString(" · ")}")
                    }
                    if (footerMeta.isNotEmpty()) {
                        BasicText(
                            text = footerMeta.joinToString(" · "),
                            style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun StationScreenItemRow(
    row: StationScreenRow,
    onClick: () -> Unit,
) {
    val rowShape = RoundedCornerShape(12.dp)
    val primaryTime = row.departTime?.takeIf(String::isNotBlank)
        ?: row.arriveTime?.takeIf(String::isNotBlank)
        ?: "--"
    val secondaryArrive = row.arriveTime?.takeIf {
        it.isNotBlank() && !row.departTime.isNullOrBlank() && it != row.departTime
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 56.dp)
            .clip(rowShape)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 4.dp, vertical = 10.dp)
            .testTag("station-screen-row-${row.trainCode}"),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Departure-board hero time column
        Column(
            modifier = Modifier.widthIn(min = 62.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            BasicText(
                text = primaryTime,
                maxLines = 1,
                style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 20f, weight = FontWeight.Bold),
            )
            if (secondaryArrive != null) {
                BasicText(
                    text = "到 $secondaryArrive",
                    maxLines = 1,
                    style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                )
            }
        }

        // Train code + destination + platform/status pills
        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(7.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                TrainTierBadge(
                    trainCode = row.trainCode,
                    trainMeta = row.trainMeta,
                )
                val routeLabel = formatScreenRoute(row.fromStation, row.toStation)
                if (!routeLabel.isNullOrBlank()) {
                    BasicText(
                        text = routeLabel,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                        style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                    )
                }
            }

            val gateText = listOfNotNull(
                row.waitingRoom?.takeIf(String::isNotBlank),
                row.platform?.takeIf(String::isNotBlank)?.let {
                    if (it.contains("站台") || it.contains("口")) it else "${it}站台"
                },
            ).joinToString(" · ")
            val statusText = row.statusText?.takeIf(String::isNotBlank)
            val trainModel = row.trainModel?.takeIf(String::isNotBlank)
            val bureau = row.bureau?.takeIf(String::isNotBlank)

            if (gateText.isNotBlank() || statusText != null || trainModel != null || bureau != null) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (statusText != null) {
                        val statusTone = when {
                            "停运" in statusText || "取消" in statusText -> RailTone.DANGER
                            "晚点" in statusText || "停止检票" in statusText || "候车" in statusText -> RailTone.WARNING
                            "正点" in statusText || "正在检票" in statusText || "开始检票" in statusText -> RailTone.POSITIVE
                            else -> RailTone.NEUTRAL
                        }
                        RailStatusPill(
                            text = statusText,
                            tone = statusTone,
                            dot = true,
                        )
                    }
                    if (gateText.isNotBlank()) {
                        RailStatusPill(
                            text = gateText,
                            tone = RailTone.INFO,
                        )
                    }
                    if (trainModel != null) {
                        RailStatusPill(
                            text = trainModel,
                            tone = RailTone.NEUTRAL,
                        )
                    }
                    if (bureau != null) {
                        RailStatusPill(
                            text = bureau,
                            tone = RailTone.NEUTRAL,
                        )
                    }
                }
            }
        }
    }
}

private fun normalizeScreenDirection(raw: String?): String? {
    val value = raw?.trim()?.lowercase().orEmpty()
    return when {
        value.isEmpty() -> null
        value in setOf("origin", "start", "departure", "始发") -> "origin"
        value in setOf("pass", "through", "stop", "经停") -> "pass"
        value in setOf("terminal", "end", "arrival", "终到") -> "terminal"
        else -> value
    }
}

private fun formatScreenRoute(fromStation: String?, toStation: String?): String? {
    val from = fromStation?.trim().orEmpty()
    val to = toStation?.trim().orEmpty()
    return when {
        from.isNotEmpty() && to.isNotEmpty() -> "$from → $to"
        to.isNotEmpty() -> "→ $to"
        from.isNotEmpty() -> from
        else -> null
    }
}
