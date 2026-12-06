package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable
fun RailCodeAliasCard(
    value: RailCodeAliasResult,
    onQueryTrain: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "rail-code-alias-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailCardHeader(
                title = "新旧车次对照",
                icon = "swap",
                tone = RailTone.ACCENT,
                subtitle = value.query?.takeIf(String::isNotBlank)?.let { "查询车次：$it" },
                trailing = {
                    RailStatusPill("12306 对照", tone = RailTone.NEUTRAL)
                },
            )

            if (value.ambiguous) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(RailTheme.warningContainer)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailIcon(
                        name = "warning",
                        modifier = Modifier.size(16.dp),
                        tint = RailTheme.warning,
                    )
                    BasicText(
                        text = "该车次存在新旧重号，请按始发终到区间核对",
                        modifier = Modifier.weight(1f),
                        style = RailTheme.captionStyle(RailTheme.warning),
                    )
                }
            }

            if (value.items.isEmpty()) {
                RailEmptyState(
                    icon = "search",
                    title = "未查到改号记录",
                    body = value.note?.takeIf(String::isNotBlank) ?: "未查到新旧车次改号记录",
                    tone = RailTone.NEUTRAL,
                )
            } else if (value.items.size == 1 && !value.ambiguous) {
                RailCodeAliasHeroItem(
                    item = value.items.first(),
                    onQueryTrain = onQueryTrain,
                )
            } else {
                var showAll by remember(value) { mutableStateOf(false) }
                val visible = if (showAll || value.items.size <= 5) value.items else value.items.take(5)
                Column(modifier = Modifier.fillMaxWidth()) {
                    visible.forEachIndexed { index, item ->
                        if (index > 0) RailDivider(inset = 12.dp)
                        val route = formatAliasRoute(item.origin, item.destination)
                        val effective = item.effectiveDate?.takeIf(String::isNotBlank)
                        val subtitle = listOfNotNull(
                            item.newTierLabel?.takeIf(String::isNotBlank),
                            route,
                            effective,
                        ).joinToString(" · ").takeIf(String::isNotBlank)
                        RailListRow(
                            title = "${item.oldCode} → ${item.newCode}",
                            icon = "train",
                            tone = RailTone.ACCENT,
                            subtitle = subtitle,
                            onClick = { onQueryTrain("查 ${item.newCode} 今天时刻表") },
                            trailing = {
                                RailStatusPill("查时刻", tone = RailTone.ACCENT)
                            },
                        )
                    }
                    if (value.items.size > 5) {
                        RailButton(
                            label = if (showAll) "收起列表" else "展开全部 ${value.items.size} 条",
                            onClick = { showAll = !showAll },
                            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                            style = RailButtonStyle.GHOST,
                            icon = if (showAll) "chevron-up" else "chevron-down",
                            compact = true,
                        )
                    }
                }
            }

            val showNote = value.items.isNotEmpty() && !value.note.isNullOrBlank()
            val showSources = value.sources.isNotEmpty()
            if (showNote || showSources) {
                Column(
                    modifier = Modifier.fillMaxWidth(),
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
private fun RailCodeAliasHeroItem(
    item: RailCodeAliasItem,
    onQueryTrain: (String) -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Hero comparison strip: old code -> arrow-right -> new code
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(RailTheme.controlRadius))
                .background(RailTheme.surfaceVariant)
                .padding(horizontal = 16.dp, vertical = 14.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(
                modifier = Modifier.weight(1f),
                horizontalAlignment = Alignment.Start,
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                BasicText("原车次", style = RailTheme.overlineStyle(RailTheme.inkTertiary))
                BasicText(
                    text = item.oldCode,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.heroTimeStyle(RailTheme.inkSecondary),
                )
            }
            RailIconTile(
                icon = "arrow-right",
                tone = RailTone.ACCENT,
                size = 34.dp,
                iconSize = 18.dp,
            )
            Column(
                modifier = Modifier.weight(1f),
                horizontalAlignment = Alignment.End,
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                BasicText("新车次", style = RailTheme.overlineStyle(RailTheme.accent))
                BasicText(
                    text = item.newCode,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.heroTimeStyle(RailTheme.inkPrimary),
                )
            }
        }

        // Tier badge + route caption + action button
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(
                modifier = Modifier.weight(1f).padding(end = 10.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                TrainTierBadge(
                    trainCode = item.newCode,
                    trainMeta = TrainMeta(
                        code = item.newCode,
                        tier = item.newTier,
                        tierLabel = item.newTierLabel,
                    ),
                )
                val route = formatAliasRoute(item.origin, item.destination)
                val effective = item.effectiveDate?.takeIf(String::isNotBlank)
                if (route != null || effective != null) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (route != null) {
                            BasicText(
                                text = route,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = RailTheme.captionStyle(RailTheme.inkPrimary),
                            )
                        }
                        if (effective != null) {
                            BasicText(
                                text = effective,
                                style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 12f, weight = FontWeight.Normal),
                            )
                        }
                    }
                }
            }
            RailButton(
                label = "查时刻",
                onClick = { onQueryTrain("查 ${item.newCode} 今天时刻表") },
                style = RailButtonStyle.TONAL,
                icon = "clock",
                compact = true,
            )
        }
    }
}

internal fun formatAliasRoute(origin: String?, destination: String?): String? {
    val from = origin?.trim().orEmpty()
    val to = destination?.trim().orEmpty()
    return when {
        from.isNotEmpty() && to.isNotEmpty() -> "$from → $to"
        from.isNotEmpty() -> from
        to.isNotEmpty() -> to
        else -> null
    }
}
