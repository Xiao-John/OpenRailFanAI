package org.openrailfanai.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

/**
 * Bottom-aligned quick-action sheet for any tapped train code across chat cards and workbench tools.
 */
@Composable
fun TrainChipSheet(
    trainCode: String,
    onDismiss: () -> Unit,
    onLookupAlias: (String) -> Unit,
    onAskSchedule: (String) -> Unit,
    onAskRouting: (String) -> Unit,
    onAskTicket: (String) -> Unit,
    onLogTrip: (String) -> Unit,
) {
    val cleanCode = trainCode.trim()
    BackHandler { onDismiss() }

    val sheetShape = RoundedCornerShape(topStart = RailTheme.sheetRadius, topEnd = RailTheme.sheetRadius)
    val scrimInteraction = remember { MutableInteractionSource() }
    val sheetInteraction = remember { MutableInteractionSource() }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(RailTheme.scrim)
            .clickable(
                interactionSource = scrimInteraction,
                indication = null,
                onClick = onDismiss,
            )
            .testTag("train-chip-sheet-overlay"),
        contentAlignment = Alignment.BottomCenter,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .railElevation(sheetShape, level = 2)
                .clip(sheetShape)
                .background(RailTheme.surface)
                .clickable(
                    interactionSource = sheetInteraction,
                    indication = null,
                    onClick = {},
                )
                .windowInsetsPadding(
                    WindowInsets.safeDrawing.only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal),
                )
                .padding(horizontal = RailTheme.gutter, vertical = 12.dp)
                .testTag("train-chip-sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // Drag handle (36×4dp)
            Box(
                modifier = Modifier.fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                Box(
                    modifier = Modifier
                        .width(36.dp)
                        .height(4.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(RailTheme.outlineStrong),
                )
            }

            // Sheet header: prominent TrainTierBadge + title + close button
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    TrainTierBadge(trainCode = cleanCode)
                    BasicText(
                        text = "车次快捷操作",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = RailTheme.captionStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                    )
                }
                RailIconButton(
                    icon = "close",
                    contentDescription = "关闭快捷操作",
                    onClick = onDismiss,
                    tint = RailTheme.inkSecondary,
                    container = RailTheme.surfaceVariant,
                    size = 44.dp,
                    iconSize = 18.dp,
                    tag = "train-chip-sheet-close",
                )
            }

            RailDivider()

            // 5 quick actions using RailListRow with semantic icon tiles
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                RailListRow(
                    title = "新旧车次对照",
                    subtitle = "查看 CR 2026 改号前后对应关系",
                    icon = "compare",
                    tone = RailTone.INFO,
                    tag = "train-action-alias",
                    onClick = { onLookupAlias(cleanCode) },
                )
                RailListRow(
                    title = "查今日时刻表",
                    subtitle = "经停站、到发时刻与停时明细",
                    icon = "clock",
                    tone = RailTone.ACCENT,
                    tag = "train-action-schedule",
                    onClick = { onAskSchedule("$cleanCode 今天的时刻表") },
                )
                RailListRow(
                    title = "查担当车组交路",
                    subtitle = "查询当日担当车型与配属车组",
                    icon = "repeat",
                    tone = RailTone.POSITIVE,
                    tag = "train-action-routing",
                    onClick = { onAskRouting("$cleanCode 今天由哪组车担当") },
                )
                RailListRow(
                    title = "查明日余票与票价",
                    subtitle = "12306 实时余票与各席别票价",
                    icon = "ticket",
                    tone = RailTone.WARNING,
                    tag = "train-action-ticket",
                    onClick = { onAskTicket("$cleanCode 明天余票和票价") },
                )
                RailListRow(
                    title = "记入我的运转本",
                    subtitle = "由 AI 助手快速记录本次乘车",
                    icon = "book",
                    tone = RailTone.VIOLET,
                    tag = "train-action-log",
                    onClick = { onLogTrip("帮我记一笔运转记录：今天乘坐 $cleanCode") },
                )
            }
        }
    }
}
