package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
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
import java.util.Locale

@Composable
fun AgentTraceStrip(
    steps: List<ToolStep>,
    busy: Boolean,
    latencyMs: Double? = null,
    modifier: Modifier = Modifier,
) {
    if (steps.isEmpty()) return

    var expanded by remember { mutableStateOf(busy) }
    var wasBusy by remember { mutableStateOf(busy) }

    LaunchedEffect(busy) {
        if (busy) {
            expanded = true
            wasBusy = true
        } else if (wasBusy) {
            wasBusy = false
            expanded = false
        }
    }

    val totalDurationMs: Long? = remember(steps, latencyMs) {
        latencyMs?.takeIf { it >= 0.0 }?.toLong()
            ?: steps.mapNotNull { it.durationMs }.takeIf { it.isNotEmpty() }?.sum()
    }

    val hasError = remember(steps) { steps.any { it.status == "error" } }

    val headerLabel = remember(steps, busy, totalDurationMs) {
        if (busy) {
            val running = steps.lastOrNull { it.status == "running" }
            if (running != null) "正在调用 · ${running.label}" else "正在调用 ${steps.size} 个工具…"
        } else {
            val durationPart = totalDurationMs?.let { " · ${formatTraceDuration(it)}" }.orEmpty()
            "已调用 ${steps.size} 个工具$durationPart"
        }
    }

    val collapsedPill = !busy && !expanded

    if (collapsedPill) {
        val pillTone = if (hasError) RailTone.DANGER else RailTone.VIOLET
        val (pillBg, pillFg) = pillTone.colors()
        val leadIcon = if (hasError) "circle-x" else "sparkles"
        Box(
            modifier = modifier
                .heightIn(min = 44.dp)
                .clip(CircleShape)
                .clickable(role = Role.Button) { expanded = true }
                .semantics {
                    contentDescription = "$headerLabel，点击展开"
                    role = Role.Button
                }
                .testTag("agent-trace-strip"),
            contentAlignment = Alignment.CenterStart,
        ) {
            Row(
                modifier = Modifier
                    .clip(CircleShape)
                    .background(pillBg)
                    .padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                RailIcon(name = leadIcon, modifier = Modifier.size(14.dp), tint = pillFg)
                BasicText(
                    text = headerLabel,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.tabularStyle(pillFg, sizeSp = 12.5f, weight = FontWeight.Medium),
                )
                RailIcon(name = "chevron-down", modifier = Modifier.size(13.dp), tint = pillFg)
            }
        }
        return
    }

    val shape = RoundedCornerShape(16.dp)
    val (headerBadgeBg, headerBadgeFg) = when {
        busy -> RailTone.VIOLET.colors()
        hasError -> RailTone.DANGER.colors()
        else -> RailTone.VIOLET.colors()
    }
    val leadIcon = when {
        busy -> "loader"
        hasError -> "circle-x"
        else -> "sparkles"
    }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(shape)
            .background(RailTheme.surfaceVariant)
            .testTag("agent-trace-strip"),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 44.dp)
                .clip(shape)
                .clickable(role = Role.Button) { expanded = !expanded }
                .semantics {
                    contentDescription = if (expanded) "收起工具调用详情" else "展开工具调用详情"
                    role = Role.Button
                }
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(
                modifier = Modifier.weight(1f),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(22.dp)
                        .clip(CircleShape)
                        .background(headerBadgeBg),
                    contentAlignment = Alignment.Center,
                ) {
                    RailIcon(name = leadIcon, modifier = Modifier.size(13.dp), tint = headerBadgeFg)
                }
                BasicText(
                    text = headerLabel,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 13f, weight = FontWeight.SemiBold),
                )
            }
            Spacer(Modifier.width(8.dp))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                BasicText(
                    text = if (expanded) "收起" else "展开",
                    style = RailTheme.captionStyle(RailTheme.inkTertiary),
                )
                RailIcon(
                    name = if (expanded) "chevron-up" else "chevron-down",
                    modifier = Modifier.size(14.dp),
                    tint = RailTheme.inkTertiary,
                )
            }
        }

        RailReveal(visible = expanded) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = 12.dp, end = 12.dp, bottom = 12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                steps.forEach { step ->
                    AgentTraceStepRow(step = step)
                }
            }
        }
    }
}

@Composable
private fun AgentTraceStepRow(step: ToolStep) {
    val (iconName, iconTint) = when (step.status) {
        "running" -> "loader" to RailTheme.violet
        "ok" -> "check" to RailTheme.positive
        "empty" -> "circle" to RailTheme.inkTertiary
        "error" -> "circle-x" to RailTheme.danger
        else -> "circle" to RailTheme.inkTertiary
    }
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            modifier = Modifier
                .padding(top = 2.dp)
                .size(18.dp),
            contentAlignment = Alignment.Center,
        ) {
            RailIcon(name = iconName, modifier = Modifier.size(14.dp), tint = iconTint)
        }
        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                BasicText(
                    text = step.label,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                )
                step.durationMs?.let { ms ->
                    Spacer(Modifier.width(8.dp))
                    BasicText(
                        text = formatTraceDuration(ms),
                        style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                    )
                }
            }
            if (step.summary.isNotBlank()) {
                BasicText(
                    text = step.summary,
                    style = RailTheme.captionStyle(RailTheme.inkSecondary),
                )
            }
        }
    }
}

private fun formatTraceDuration(ms: Long): String {
    val clamped = ms.coerceAtLeast(0L)
    return if (clamped < 1_000L) {
        "${clamped}ms"
    } else {
        String.format(Locale.US, "%.1fs", clamped / 1000.0)
    }
}
