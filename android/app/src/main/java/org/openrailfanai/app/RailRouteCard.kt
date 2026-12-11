package org.openrailfanai.app

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

private const val ROUTE_SEGMENTS_COLLAPSE_LIMIT = 8
private const val ROUTE_STATIONS_COLLAPSE_LIMIT = 10

internal fun formatRailRouteKm(value: Double): String = value.toBigDecimal().stripTrailingZeros().toPlainString()

@Composable
fun RailRouteCard(
    value: RailRouteResult,
    onSwitchMode: ((String) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    var expanded by remember(value) { mutableStateOf(false) }
    val trackColor = if (value.mode == "designated") RailTheme.positive else RailTheme.accent
    val modeTone = if (value.mode == "designated") RailTone.POSITIVE else RailTone.ACCENT

    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(RailTheme.space4),
        tag = "rail-route-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            // Summary header: route title + mode/line metadata + total km RailStat
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(RailTheme.space3),
            ) {
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    BasicText(
                        text = "${value.fromStation?.takeIf(String::isNotBlank) ?: "起点"} → ${value.toStation?.takeIf(String::isNotBlank) ?: "终点"}",
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("rail-route-title"),
                        style = RailTheme.titleStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Bold),
                    )
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        value.modeLabel?.takeIf(String::isNotBlank)?.let { label ->
                            RailStatusPill(
                                text = label,
                                tone = modeTone,
                                modifier = Modifier.testTag("rail-route-mode-label"),
                            )
                        }
                        value.lineName?.takeIf(String::isNotBlank)?.let { line ->
                            BasicText(
                                text = line,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = RailTheme.captionStyle(RailTheme.inkTertiary),
                            )
                        }
                    }
                }
                value.totalDistanceKm?.let { km ->
                    RailStat(
                        value = "${formatRailRouteKm(km)} km",
                        label = "总里程",
                        valueColor = trackColor,
                        modifier = Modifier.testTag("rail-route-distance"),
                    )
                }
            }

            // Mode switcher as segmented chips
            if (onSwitchMode != null) {
                val modes = listOf(
                    Triple("shortest", "铁路最短径路", "route"),
                    Triple("designated", "指定线路径路", "track"),
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .testTag("rail-route-mode-switcher"),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    modes.forEach { (key, label, icon) ->
                        RailChip(
                            label = label,
                            selected = value.mode == key,
                            icon = icon,
                            tag = "rail-route-mode-$key",
                            onClick = { onSwitchMode(key) },
                        )
                    }
                }
            }

            // Visual rail track timeline
            when {
                value.status == "failed" || !value.error.isNullOrBlank() -> {
                    RailEmptyState(
                        icon = "warning",
                        title = "径路查询失败",
                        body = value.error?.takeIf(String::isNotBlank) ?: "铁路径路查询失败，请稍后重试。",
                        tone = RailTone.DANGER,
                        modifier = Modifier.testTag("rail-route-error"),
                    )
                }

                value.segments.isNotEmpty() -> {
                    val collapsible = value.segments.size > ROUTE_SEGMENTS_COLLAPSE_LIMIT
                    val visibleSegments = if (collapsible && !expanded) {
                        value.segments.take(ROUTE_SEGMENTS_COLLAPSE_LIMIT)
                    } else {
                        value.segments
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("rail-route-segments"),
                    ) {
                        visibleSegments.forEachIndexed { index, seg ->
                            val isFirst = index == 0
                            val isLast = index == visibleSegments.lastIndex && (!collapsible || expanded)
                            RailRouteSegmentRow(
                                segment = seg,
                                isFirst = isFirst,
                                isLast = isLast,
                                trackColor = trackColor,
                            )
                        }
                        if (collapsible) {
                            Spacer(Modifier.height(8.dp))
                            RouteCollapseToggle(
                                expanded = expanded,
                                expandLabel = "展开全部 ${value.segments.size} 段",
                                collapseLabel = "收起径路",
                                onClick = { expanded = !expanded },
                            )
                        }
                    }
                }

                value.stations.isNotEmpty() -> {
                    val collapsible = value.stations.size > ROUTE_STATIONS_COLLAPSE_LIMIT
                    val visibleStations = if (collapsible && !expanded) {
                        value.stations.take(ROUTE_STATIONS_COLLAPSE_LIMIT)
                    } else {
                        value.stations
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("rail-route-stations"),
                    ) {
                        visibleStations.forEachIndexed { index, station ->
                            val isFirst = index == 0
                            val isLast = index == visibleStations.lastIndex && (!collapsible || expanded)
                            RailRouteStationRow(
                                station = station,
                                isFirst = isFirst,
                                isLast = isLast,
                                trackColor = trackColor,
                            )
                        }
                        if (collapsible) {
                            Spacer(Modifier.height(8.dp))
                            RouteCollapseToggle(
                                expanded = expanded,
                                expandLabel = "展开全部 ${value.stations.size} 站",
                                collapseLabel = "收起站点",
                                onClick = { expanded = !expanded },
                            )
                        }
                    }
                }

                else -> {
                    RailEmptyState(
                        icon = "route",
                        title = "暂无径路数据",
                        body = "暂未查到该区间的铁路径路数据",
                        tone = RailTone.NEUTRAL,
                        modifier = Modifier.testTag("rail-route-empty"),
                    )
                }
            }

            // Footer: note + sources
            val showNote = !value.note.isNullOrBlank()
            val showSources = value.sources.isNotEmpty()
            if (showNote || showSources) {
                RailDivider()
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("rail-route-footer"),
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
                            style = RailTheme.captionStyle(RailTheme.inkTertiary),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun RailRouteSegmentRow(
    segment: RailRouteSegment,
    isFirst: Boolean,
    isLast: Boolean,
    trackColor: Color,
) {
    val rowHeight = 56.dp
    val surfaceColor = RailTheme.surface
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = rowHeight),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Canvas(modifier = Modifier.width(24.dp).height(rowHeight)) {
            val x = size.width / 2f
            val centerY = size.height / 2f
            val stroke = 2.5.dp.toPx()
            if (!isFirst) {
                drawLine(trackColor, Offset(x, 0f), Offset(x, centerY), strokeWidth = stroke, cap = StrokeCap.Round)
            }
            if (!isLast) {
                drawLine(trackColor, Offset(x, centerY), Offset(x, size.height), strokeWidth = stroke, cap = StrokeCap.Round)
            }
            if (isFirst || isLast) {
                drawCircle(trackColor.copy(alpha = 0.18f), radius = 8.5.dp.toPx(), center = Offset(x, centerY))
                drawCircle(trackColor, radius = 5.dp.toPx(), center = Offset(x, centerY))
            } else {
                drawCircle(surfaceColor, radius = 4.dp.toPx(), center = Offset(x, centerY))
                drawCircle(trackColor, radius = 4.dp.toPx(), center = Offset(x, centerY), style = Stroke(width = 2.dp.toPx()))
            }
        }
        Column(
            modifier = Modifier
                .weight(1f)
                .padding(vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            BasicText(
                text = segment.lineName,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
            )
            val span = formatRouteSpan(segment.fromStation, segment.toStation)
            if (span != null) {
                BasicText(
                    text = span,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.captionStyle(RailTheme.inkSecondary),
                )
            }
        }
        segment.distanceKm?.let { km ->
            BasicText(
                text = "${formatRailRouteKm(km)} km",
                style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 14f, weight = FontWeight.SemiBold),
            )
        }
    }
}

@Composable
private fun RailRouteStationRow(
    station: String,
    isFirst: Boolean,
    isLast: Boolean,
    trackColor: Color,
) {
    val rowHeight = 40.dp
    val surfaceColor = RailTheme.surface
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = rowHeight),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Canvas(modifier = Modifier.width(24.dp).height(rowHeight)) {
            val x = size.width / 2f
            val centerY = size.height / 2f
            val stroke = 2.5.dp.toPx()
            if (!isFirst) {
                drawLine(trackColor, Offset(x, 0f), Offset(x, centerY), strokeWidth = stroke, cap = StrokeCap.Round)
            }
            if (!isLast) {
                drawLine(trackColor, Offset(x, centerY), Offset(x, size.height), strokeWidth = stroke, cap = StrokeCap.Round)
            }
            if (isFirst || isLast) {
                drawCircle(trackColor.copy(alpha = 0.18f), radius = 8.dp.toPx(), center = Offset(x, centerY))
                drawCircle(trackColor, radius = 4.75.dp.toPx(), center = Offset(x, centerY))
            } else {
                drawCircle(surfaceColor, radius = 3.75.dp.toPx(), center = Offset(x, centerY))
                drawCircle(trackColor, radius = 3.75.dp.toPx(), center = Offset(x, centerY), style = Stroke(width = 2.dp.toPx()))
            }
        }
        BasicText(
            text = station,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(
                fontWeight = if (isFirst || isLast) FontWeight.SemiBold else FontWeight.Normal,
            ),
        )
    }
}

@Composable
private fun RouteCollapseToggle(
    expanded: Boolean,
    expandLabel: String,
    collapseLabel: String,
    onClick: () -> Unit,
) {
    RailButton(
        label = if (expanded) collapseLabel else expandLabel,
        onClick = onClick,
        modifier = Modifier.fillMaxWidth(),
        style = if (expanded) RailButtonStyle.GHOST else RailButtonStyle.TONAL,
        icon = if (expanded) "chevron-up" else "chevron-down",
        compact = true,
        tag = if (expanded) "rail-route-collapse" else "rail-route-expand",
    )
}

private fun formatRouteSpan(fromStation: String?, toStation: String?): String? {
    val from = fromStation?.trim().orEmpty()
    val to = toStation?.trim().orEmpty()
    return when {
        from.isNotEmpty() && to.isNotEmpty() -> "$from → $to"
        from.isNotEmpty() -> from
        to.isNotEmpty() -> to
        else -> null
    }
}
