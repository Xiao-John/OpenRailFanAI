package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

private const val SPOTTING_COLLAPSE_LIMIT = 10

private fun spottingLightIcon(windowLabel: String?, sampleTime: String?): String {
    val label = windowLabel.orEmpty()
    if (label.contains("夜") || label.contains("晚")) return "moon"
    if (label.contains("晨") || label.contains("早") || label.contains("日出") || label.contains("黄昏") || label.contains("日落") || label.contains("傍晚")) {
        return "sunrise"
    }
    val hour = Regex("(\\d{1,2}):\\d{2}").find(label)?.groupValues?.get(1)?.toIntOrNull()
        ?: Regex("(\\d{1,2}):\\d{2}").find(sampleTime.orEmpty())?.groupValues?.get(1)?.toIntOrNull()
    return when {
        hour == null -> "sun"
        hour in 5..8 || hour in 17..19 -> "sunrise"
        hour >= 20 || hour < 5 -> "moon"
        else -> "sun"
    }
}

@Composable
fun SpottingWindowCard(
    value: SpottingWindowResult,
    onTrainTap: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    var selectedFilter by remember(value) { mutableStateOf("all") }
    var expanded by remember(value, selectedFilter) { mutableStateOf(false) }

    val filterOptions = listOf(
        "all" to "全部",
        "emu" to "动车组",
        "conventional" to "普速",
        "reformed" to "改号车",
    )

    val filteredItems = remember(value.items, selectedFilter) {
        value.items.filter { item ->
            when (selectedFilter) {
                "emu" -> {
                    val bucket = RailTheme.filterBucket(item.trainMeta?.tier, item.trainCode)
                    item.trainMeta?.isEmu == true || bucket == "high_speed" || bucket == "emu"
                }
                "conventional" -> {
                    val bucket = RailTheme.filterBucket(item.trainMeta?.tier, item.trainCode)
                    item.trainMeta?.isEmu != true && bucket == "conventional"
                }
                "reformed" -> item.trainMeta?.reformAlias != null
                else -> true
            }
        }
    }

    val lightIcon = remember(value.windowLabel, value.items) {
        spottingLightIcon(value.windowLabel, value.items.firstOrNull()?.time)
    }

    RailCard(
        modifier = modifier.fillMaxWidth(),
        tag = "spotting-window-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // Header: icon tile + location/date + windowLabel pill with light icon
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RailIconTile(
                    icon = "binoculars",
                    tone = RailTone.ACCENT,
                    size = 36.dp,
                    iconSize = 18.dp,
                )
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    BasicText(
                        text = "${value.location?.takeIf(String::isNotBlank) ?: "拍车点"} · 过车窗口",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("spotting-window-title"),
                        style = RailTheme.titleStyle(RailTheme.inkPrimary),
                    )
                    val metaParts = buildList {
                        value.date?.takeIf(String::isNotBlank)?.let { add(it) }
                        if (value.items.isNotEmpty()) add("共 ${value.items.size} 趟")
                    }
                    if (metaParts.isNotEmpty()) {
                        BasicText(
                            text = metaParts.joinToString(" · "),
                            modifier = Modifier.testTag("spotting-window-meta"),
                            style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
                        )
                    }
                }
                value.windowLabel?.takeIf(String::isNotBlank)?.let { windowText ->
                    RailStatusPill(
                        text = windowText,
                        tone = RailTone.ACCENT,
                        icon = lightIcon,
                        modifier = Modifier.testTag("spotting-window-pill"),
                    )
                }
            }

            // Optional spotSummary callout with sun/sunrise lighting icon
            value.spotSummary?.takeIf(String::isNotBlank)?.let { summary ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(RailTheme.tileRadius))
                        .background(RailTheme.surfaceVariant)
                        .padding(horizontal = 12.dp, vertical = 10.dp)
                        .testTag("spotting-window-summary"),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    RailIcon(
                        name = lightIcon,
                        modifier = Modifier.padding(top = 2.dp).size(16.dp),
                        tint = RailTheme.warning,
                    )
                    BasicText(
                        text = summary,
                        modifier = Modifier.weight(1f),
                        style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                    )
                }
            }

            // Horizontal filter chips using RailChip when items >= 2
            if (value.items.size >= 2) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .testTag("spotting-window-filter-row"),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    filterOptions.forEach { (key, label) ->
                        RailChip(
                            label = label,
                            selected = selectedFilter == key,
                            onClick = { selectedFilter = key },
                            tag = "spotting-filter-$key",
                        )
                    }
                }
            }

            // Body: error / empty / filter-empty / timeline
            when {
                value.status == "failed" || !value.error.isNullOrBlank() -> {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.dangerContainer)
                            .padding(horizontal = 12.dp, vertical = 10.dp)
                            .testTag("spotting-window-error"),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RailIcon("warning", Modifier.size(16.dp), RailTheme.danger)
                        BasicText(
                            text = value.error?.takeIf(String::isNotBlank) ?: "拍车窗口查询失败，请稍后重试。",
                            modifier = Modifier.weight(1f),
                            style = RailTheme.captionStyle(RailTheme.danger).copy(fontWeight = FontWeight.Medium),
                        )
                    }
                }
                value.items.isEmpty() -> {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.tileRadius))
                            .background(RailTheme.surfaceVariant)
                            .testTag("spotting-window-empty"),
                    ) {
                        RailEmptyState(
                            icon = "binoculars",
                            title = "暂无过车计划",
                            body = "该时段暂未匹配到过车计划，可尝试放宽时间窗口或更换相邻车站。",
                            tone = RailTone.NEUTRAL,
                        )
                    }
                }
                filteredItems.isEmpty() -> {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.tileRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(horizontal = 12.dp, vertical = 16.dp)
                            .testTag("spotting-window-filter-empty"),
                        contentAlignment = Alignment.Center,
                    ) {
                        BasicText(
                            text = "当前筛选条件下暂无过车记录",
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                }
                else -> {
                    val collapsible = filteredItems.size > SPOTTING_COLLAPSE_LIMIT
                    val visibleItems = if (collapsible && !expanded) {
                        filteredItems.take(SPOTTING_COLLAPSE_LIMIT)
                    } else {
                        filteredItems
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("spotting-window-timeline"),
                    ) {
                        visibleItems.forEachIndexed { index, item ->
                            SpottingTimelineRow(
                                item = item,
                                isFirst = index == 0,
                                isLast = index == visibleItems.lastIndex,
                                onClick = { onTrainTap(item.trainCode) },
                            )
                        }
                        if (collapsible) {
                            Spacer(Modifier.height(8.dp))
                            RailButton(
                                label = if (expanded) "收起列表" else "展开全部 ${filteredItems.size} 趟",
                                onClick = { expanded = !expanded },
                                style = if (expanded) RailButtonStyle.GHOST else RailButtonStyle.TONAL,
                                icon = if (expanded) "chevron-up" else "chevron-down",
                                compact = true,
                                modifier = Modifier.fillMaxWidth(),
                                tag = if (expanded) "spotting-window-collapse" else "spotting-window-expand",
                            )
                        }
                    }
                }
            }

            // Footer: note + sources
            val showNote = !value.note.isNullOrBlank()
            val showSources = value.sources.isNotEmpty()
            if (showNote || showSources) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("spotting-window-footer"),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    if (showNote) {
                        BasicText(
                            text = value.note.orEmpty(),
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                    if (showSources) {
                        BasicText(
                            text = "来源：${value.sources.joinToString(" · ")}",
                            style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SpottingTimelineRow(
    item: SpottingWindowItem,
    isFirst: Boolean,
    isLast: Boolean,
    onClick: () -> Unit,
) {
    val isReformed = item.trainMeta?.reformAlias != null
    val dotColor = if (isReformed) RailTheme.warning else RailTheme.accent
    val rowShape = RoundedCornerShape(RailTheme.controlRadius)

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(IntrinsicSize.Min)
            .testTag("spotting-row-${item.trainCode}"),
        verticalAlignment = Alignment.Top,
    ) {
        // Left tabular pass-by time
        Box(
            modifier = Modifier
                .width(54.dp)
                .padding(top = 12.dp),
            contentAlignment = Alignment.TopEnd,
        ) {
            BasicText(
                text = item.time.ifBlank { "—" },
                maxLines = 1,
                style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 15.5f, weight = FontWeight.Bold),
            )
        }

        // Middle accent timeline rail + dot
        Column(
            modifier = Modifier
                .width(24.dp)
                .fillMaxHeight(),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Box(
                modifier = Modifier
                    .width(2.dp)
                    .height(17.dp)
                    .background(if (isFirst) Color.Transparent else RailTheme.outlineSubtle),
            )
            Box(
                modifier = Modifier
                    .size(9.dp)
                    .clip(CircleShape)
                    .background(dotColor),
            )
            Box(
                modifier = Modifier
                    .width(2.dp)
                    .weight(1f)
                    .background(if (isLast) Color.Transparent else RailTheme.outlineSubtle),
            )
        }

        // Right clickable train row
        Column(
            modifier = Modifier
                .weight(1f)
                .heightIn(min = 48.dp)
                .clip(rowShape)
                .clickable(role = Role.Button, onClick = onClick)
                .padding(horizontal = 8.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                TrainTierBadge(
                    trainCode = item.trainCode,
                    trainMeta = item.trainMeta,
                )
                SpottingRouteText(
                    fromStation = item.fromStation,
                    toStation = item.toStation,
                    modifier = Modifier.weight(1f),
                )
            }

            val pills = buildList {
                item.emuNo?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.ACCENT, "train")) }
                item.trainModel?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.INFO, null)) }
                item.direction?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.NEUTRAL, "compass")) }
                item.note?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.WARNING, "info")) }
            }
            if (pills.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    pills.forEach { (text, tone, icon) ->
                        RailStatusPill(
                            text = text,
                            tone = tone,
                            icon = icon,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SpottingRouteText(
    fromStation: String?,
    toStation: String?,
    modifier: Modifier = Modifier,
) {
    val from = fromStation?.trim().orEmpty()
    val to = toStation?.trim().orEmpty()
    if (from.isEmpty() && to.isEmpty()) return

    Row(
        modifier = modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (from.isNotEmpty()) {
            BasicText(
                text = from,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
            )
        }
        if (to.isNotEmpty()) {
            RailIcon("arrow-right", Modifier.size(13.dp), RailTheme.inkTertiary)
            BasicText(
                text = to,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f, fill = false),
                style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
            )
        }
    }
}
