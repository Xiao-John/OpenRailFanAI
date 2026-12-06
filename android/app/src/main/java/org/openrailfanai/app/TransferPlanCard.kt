package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.runtime.mutableIntStateOf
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
import androidx.compose.ui.unit.sp

@Composable
fun TransferPlanCard(
    value: TransferPlanResult,
    onTrainTap: (String) -> Unit = {},
    onAskTicket: (String) -> Unit = {},
    onLogLeg: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    var selectedOptionIndex by remember(value) { mutableIntStateOf(0) }
    val safeIndex = if (value.options.isNotEmpty()) {
        selectedOptionIndex.coerceIn(0, value.options.lastIndex)
    } else {
        0
    }

    RailCard(
        modifier = modifier.fillMaxWidth(),
        tag = "transfer-plan-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // Header: icon tile + origin -> destination + date + option count
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RailIconTile(
                    icon = "route",
                    tone = RailTone.ACCENT,
                    size = 36.dp,
                    iconSize = 18.dp,
                )
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    BasicText(
                        text = "${value.origin?.takeIf(String::isNotBlank) ?: "起点"} → ${value.destination?.takeIf(String::isNotBlank) ?: "终点"}",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("transfer-plan-title"),
                        style = RailTheme.titleStyle(RailTheme.inkPrimary),
                    )
                    val metaParts = buildList {
                        value.date?.takeIf(String::isNotBlank)?.let { add(it) }
                        if (value.options.isNotEmpty()) add("共 ${value.options.size} 套方案")
                        add("运转联程")
                    }
                    BasicText(
                        text = metaParts.joinToString(" · "),
                        modifier = Modifier.testTag("transfer-plan-meta"),
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
                    )
                }
            }

            // Body: error / empty / selected option
            when {
                value.status == "failed" || !value.error.isNullOrBlank() -> {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.dangerContainer)
                            .padding(horizontal = 12.dp, vertical = 10.dp)
                            .testTag("transfer-plan-error"),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RailIcon("warning", Modifier.size(16.dp), RailTheme.danger)
                        BasicText(
                            text = value.error?.takeIf(String::isNotBlank) ?: "联程换乘方案规划失败，请稍后重试。",
                            modifier = Modifier.weight(1f),
                            style = RailTheme.captionStyle(RailTheme.danger).copy(fontWeight = FontWeight.Medium),
                        )
                    }
                }
                value.options.isEmpty() -> {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.tileRadius))
                            .background(RailTheme.surfaceVariant)
                            .testTag("transfer-plan-empty"),
                    ) {
                        RailEmptyState(
                            icon = "route",
                            title = "暂无可用联程方案",
                            body = "未生成可用的联程换乘方案，请尝试指定中转枢纽或调整出发日期。",
                            tone = RailTone.NEUTRAL,
                        )
                    }
                }
                else -> {
                    // Segmented option selector using RailChip when >= 2 options
                    if (value.options.size >= 2) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .horizontalScroll(rememberScrollState())
                                .testTag("transfer-plan-option-tabs"),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            value.options.forEachIndexed { idx, opt ->
                                val label = opt.label?.takeIf(String::isNotBlank) ?: "方案 ${idx + 1}"
                                RailChip(
                                    label = label,
                                    selected = idx == safeIndex,
                                    onClick = { selectedOptionIndex = idx },
                                    tag = "transfer-option-tab-$idx",
                                )
                            }
                        }
                    }

                    val selectedOption = value.options[safeIndex]

                    // Summary strip: totalDuration, totalDistanceKm, totalPriceSummary
                    val summaryItems = buildList {
                        selectedOption.totalDuration?.takeIf(String::isNotBlank)?.let { add("总历时" to it) }
                        selectedOption.totalDistanceKm?.let { add("总里程" to "$it km") }
                        selectedOption.totalPriceSummary?.takeIf(String::isNotBlank)?.let { add("参考票价" to it) }
                    }
                    if (summaryItems.isNotEmpty()) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(RailTheme.tileRadius))
                                .background(RailTheme.surfaceVariant)
                                .padding(horizontal = 14.dp, vertical = 12.dp)
                                .testTag("transfer-plan-summary-strip"),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            summaryItems.forEach { (k, v) ->
                                Column(
                                    modifier = Modifier.weight(1f),
                                    verticalArrangement = Arrangement.spacedBy(2.dp),
                                ) {
                                    BasicText(
                                        text = k,
                                        style = RailTheme.captionStyle(RailTheme.inkTertiary),
                                    )
                                    BasicText(
                                        text = v,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 14.5f, weight = FontWeight.Bold),
                                    )
                                }
                            }
                        }
                    }

                    // Option-level riskWarning banner
                    selectedOption.riskWarning?.takeIf(String::isNotBlank)?.let { warningText ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(RailTheme.controlRadius))
                                .background(RailTheme.warningContainer)
                                .padding(horizontal = 12.dp, vertical = 10.dp)
                                .testTag("transfer-plan-risk-banner"),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            RailIcon("warning", Modifier.size(16.dp), RailTheme.warning)
                            BasicText(
                                text = warningText,
                                modifier = Modifier.weight(1f),
                                style = RailTheme.captionStyle(RailTheme.warning).copy(fontWeight = FontWeight.Medium),
                            )
                        }
                    }

                    // Vertical multi-leg journey
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .testTag("transfer-plan-legs"),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        selectedOption.legs.forEachIndexed { idx, leg ->
                            TransferLegBlock(
                                index = idx,
                                leg = leg,
                                date = value.date,
                                onTrainTap = onTrainTap,
                                onAskTicket = onAskTicket,
                                onLogLeg = onLogLeg,
                            )

                            if (idx < selectedOption.legs.lastIndex) {
                                val gap = selectedOption.gaps.getOrNull(idx)
                                if (gap != null) {
                                    TransferGapPill(
                                        gap = gap,
                                        fallbackStation = leg.toStation,
                                        tag = "transfer-gap-$idx",
                                    )
                                }
                            }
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
                        .testTag("transfer-plan-footer"),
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
private fun TransferLegBlock(
    index: Int,
    leg: TransferLeg,
    date: String?,
    onTrainTap: (String) -> Unit,
    onAskTicket: (String) -> Unit,
    onLogLeg: (String) -> Unit,
) {
    val blockShape = RoundedCornerShape(RailTheme.tileRadius)
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(blockShape)
            .background(RailTheme.surfaceVariant)
            .padding(14.dp)
            .testTag("transfer-leg-$index-${leg.trainCode}"),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // Top row: clickable TrainTierBadge + leg index / duration
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            val badgeShape = RoundedCornerShape(RailTheme.badgeRadius)
            Box(
                modifier = Modifier
                    .heightIn(min = 44.dp)
                    .clip(badgeShape)
                    .clickable(role = Role.Button) { onTrainTap(leg.trainCode) }
                    .testTag("transfer-leg-train-${leg.trainCode}"),
                contentAlignment = Alignment.CenterStart,
            ) {
                TrainTierBadge(
                    trainCode = leg.trainCode,
                    trainMeta = leg.trainMeta,
                )
            }
            val rightMeta = listOfNotNull(
                "第 ${index + 1} 程",
                leg.duration?.takeIf(String::isNotBlank),
            ).joinToString(" · ")
            BasicText(
                text = rightMeta,
                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
            )
        }

        // Vertical dot-line-dot journey
        Column(
            modifier = Modifier.fillMaxWidth(),
        ) {
            // Departure row
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                BasicText(
                    text = leg.departTime?.takeIf(String::isNotBlank) ?: "--:--",
                    modifier = Modifier.width(64.dp),
                    maxLines = 1,
                    style = RailTheme.heroTimeStyle(RailTheme.inkPrimary).copy(
                        fontSize = 20.sp,
                        lineHeight = 24.sp,
                    ),
                )
                Box(
                    modifier = Modifier.width(16.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(RailTheme.accent),
                    )
                }
                BasicText(
                    text = leg.fromStation,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                )
            }

            // Middle connector line + optional metadata pills
            val metaPills = buildList {
                leg.distanceKm?.let { add(Triple("$it km", RailTone.NEUTRAL, null)) }
                leg.trainModel?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.INFO, "train")) }
                leg.priceSummary?.takeIf(String::isNotBlank)?.let { add(Triple(it, RailTone.ACCENT, "ticket")) }
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(IntrinsicSize.Min),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Spacer(Modifier.width(64.dp))
                Box(
                    modifier = Modifier
                        .width(16.dp)
                        .fillMaxHeight(),
                    contentAlignment = Alignment.Center,
                ) {
                    Box(
                        modifier = Modifier
                            .width(2.dp)
                            .fillMaxHeight()
                            .heightIn(min = if (metaPills.isEmpty()) 22.dp else 34.dp)
                            .background(RailTheme.accent.copy(alpha = 0.35f)),
                    )
                }
                if (metaPills.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .weight(1f)
                            .padding(vertical = 6.dp)
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        metaPills.forEach { (text, tone, icon) ->
                            RailStatusPill(
                                text = text,
                                tone = tone,
                                icon = icon,
                            )
                        }
                    }
                } else {
                    Spacer(Modifier.height(22.dp))
                }
            }

            // Arrival row
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                BasicText(
                    text = leg.arriveTime?.takeIf(String::isNotBlank) ?: "--:--",
                    modifier = Modifier.width(64.dp),
                    maxLines = 1,
                    style = RailTheme.heroTimeStyle(RailTheme.inkPrimary).copy(
                        fontSize = 20.sp,
                        lineHeight = 24.sp,
                    ),
                )
                Box(
                    modifier = Modifier.width(16.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(RailTheme.surface)
                            .border(2.5.dp, RailTheme.accent, CircleShape),
                    )
                }
                BasicText(
                    text = leg.toStation,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                )
            }
        }

        // Action buttons: 查余票 + 记运转
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val dateQuery = date?.takeIf(String::isNotBlank) ?: "明天"
            RailButton(
                label = "查余票",
                icon = "ticket",
                style = RailButtonStyle.TONAL,
                compact = true,
                onClick = {
                    onAskTicket("${leg.fromStation}到${leg.toStation} ${leg.trainCode} ${dateQuery}余票")
                },
                modifier = Modifier.weight(1f),
                tag = "transfer-leg-ticket-$index",
            )
            RailButton(
                label = "记运转",
                icon = "notebook",
                style = RailButtonStyle.OUTLINE,
                compact = true,
                onClick = {
                    val logDate = date?.takeIf(String::isNotBlank) ?: "今天"
                    onLogLeg("帮我记录这程运转：$logDate ${leg.trainCode} ${leg.fromStation}到${leg.toStation}")
                },
                tag = "transfer-leg-log-$index",
            )
        }
    }
}

@Composable
private fun TransferGapPill(
    gap: TransferGap,
    fallbackStation: String,
    tag: String,
) {
    val isCrossStation = !gap.sameStation
    val isTight = gap.minutes != null && gap.minutes < 20
    val isRisky = isCrossStation || isTight || !gap.riskWarning.isNullOrBlank()
    val tone = if (isRisky) RailTone.WARNING else RailTone.INFO
    val (bg, fg) = tone.colors()
    val iconName = when {
        isCrossStation -> "map-pin"
        isTight -> "clock"
        else -> "repeat"
    }

    val stationName = gap.station.takeIf(String::isNotBlank) ?: fallbackStation
    val durationText = gap.minutes?.let { "换乘 $it 分钟" } ?: "换乘衔接"
    val modeText = if (gap.sameStation) "同站" else "跨站"
    val headline = "$stationName $durationText · $modeText"

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(bg)
            .padding(horizontal = 12.dp, vertical = 10.dp)
            .testTag(tag),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailIcon(iconName, Modifier.size(15.dp), fg)
            BasicText(
                text = headline,
                modifier = Modifier.weight(1f),
                style = RailTheme.tabularStyle(fg, sizeSp = 13f, weight = FontWeight.SemiBold),
            )
        }
        gap.riskWarning?.takeIf(String::isNotBlank)?.let { warn ->
            BasicText(
                text = warn,
                style = RailTheme.captionStyle(RailTheme.warning),
            )
        }
    }
}
