package org.openrailfanai.app

import android.content.res.ColorStateList
import android.widget.SeekBar
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import org.json.JSONObject

private val metrics = mapOf("earliest" to "最早到达", "fastest" to "用时最短",
    "latest" to "最晚出发", "fewest" to "停站最少")

@Composable
internal fun TrainComparisonCard(
    value: TrainComparison, modifier: Modifier, onAction: (JSONObject, String, Boolean) -> Unit,
    onFollowup: (String) -> Unit,
) {
    var sort by rememberSaveable(value) { mutableStateOf(value.sort) }
    var after by rememberSaveable(value) { mutableIntStateOf(value.after ?: value.minTime) }
    var before by rememberSaveable(value) { mutableIntStateOf(value.before ?: value.maxTime) }
    var choice by rememberSaveable(value) { mutableStateOf("") }
    val visible = value.visible(after, before, sort)
    val current = visible.firstOrNull { it.code == choice } ?: visible.firstOrNull()
    val pick: (ComparisonTrain) -> Unit = { choice = it.code }
    RailCard(modifier.fillMaxWidth(), contentPadding = PaddingValues(14.dp), tag = "train-comparison") {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    BasicText(value.heading, style = RailTheme.headlineStyle())
                    BasicText("${value.date} 始发 · 图定时刻", style = RailTheme.captionStyle())
                }
                BasicText("${visible.size}/${value.trains.size} 趟", Modifier.testTag("compare-count"),
                    style = RailTheme.tabularStyle(RailTheme.accentStrong, 14f, FontWeight.Bold))
                if (value.layout.any { "after" in it || "before" in it }) {
                    RailButton("全部", {
                        after = value.minTime
                        before = value.maxTime
                    }, style = RailButtonStyle.TONAL, compact = true, tag = "compare-clear",
                        enabled = after != value.minTime || before != value.maxTime)
                }
            }
            value.layout.forEach { row ->
                if (row.all { it in metrics }) {
                    if (visible.isNotEmpty()) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        row.take(2).forEach { key ->
                            val train = visible.minBy { it.metric(key) }
                            val number = when (key) {
                                "earliest" -> comparisonTime(train.arrival)
                                "latest" -> comparisonTime(train.departure)
                                "fastest" -> comparisonDuration(train.duration)
                                else -> "${train.via.size} 站"
                            }
                            Column(Modifier.weight(1f).clip(RoundedCornerShape(12.dp))
                                .background(RailTheme.accentContainer).clickable { pick(train) }
                                .testTag("compare-$key").padding(10.dp),
                                verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                BasicText(metrics.getValue(key), style = RailTheme.captionStyle(RailTheme.accentOnContainer))
                                BasicText(number, style = RailTheme.tabularStyle(RailTheme.accentOnContainer, 19f, FontWeight.Bold))
                                BasicText(train.code, style = RailTheme.labelStyle(RailTheme.accentOnContainer))
                            }
                        }
                    }
                } else when (row.firstOrNull()) {
                    "after" -> TimeFilter("最早出发", "after", value.afterRange, after) { after = it }
                    "before" -> TimeFilter("最晚到达", "before", value.beforeRange, before) { before = it }
                    "sort" -> Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        comparisonSorts.forEach { (key, label) ->
                            RailChip(label, sort == key, { sort = key; choice = "" }, tag = "compare-sort-$key")
                        }
                    }
                    "timeline", "table", "stops" -> if (current != null) {
                        ComparisonView(row.first(), value, visible, current.code, pick)
                    }
                    "actions" -> if (current != null) {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            BasicText("已选 ${current.code} · ${comparisonTime(current.departure)} 出发",
                                Modifier.testTag("compare-current"), style = RailTheme.labelStyle())
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                RailButton("查票价余票", {
                                    onAction(value.ticket(current),
                                        "查 ${current.boardingDate} ${current.code} ${value.heading} 的票价和余票", false)
                                }, Modifier.weight(1f), compact = true, tag = "compare-tickets")
                                RailButton("继续问", {
                                    onFollowup(value.question(current, after, before, sort))
                                }, Modifier.weight(1f), style = RailButtonStyle.TONAL, compact = true, tag = "compare-ask")
                            }
                        }
                    }
                }
            }
            if (visible.isEmpty()) BasicText("当前时间范围内没有符合条件的列车。", style = RailTheme.labelStyle(RailTheme.warning))
            value.omitted.forEach { BasicText("未纳入  $it", style = RailTheme.captionStyle(RailTheme.warning)) }
            val hidden = value.trains.filterNot { it in visible }
            if (hidden.isNotEmpty()) BasicText(hidden.joinToString("  ·  ") {
                it.code + if (it.departure < after) " 出发太早" else " 到达太晚"
            }, style = RailTheme.captionStyle())
            BasicText(value.trains.map { it.basis }.distinct().joinToString(" · "), style = RailTheme.captionStyle())
        }
    }
}

@Composable
private fun TimeFilter(label: String, key: String, range: IntRange, minute: Int, onChange: (Int) -> Unit) {
    Column {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            BasicText(label, Modifier.weight(1f), style = RailTheme.labelStyle())
            BasicText(comparisonTime(minute), Modifier.testTag("compare-$key-value"),
                style = RailTheme.tabularStyle(RailTheme.accentStrong, 16f, FontWeight.Bold))
        }
        AndroidView(
            factory = { SeekBar(it) },
            modifier = Modifier.fillMaxWidth().height(44.dp).testTag("compare-$key"),
            update = { slider ->
                slider.setOnSeekBarChangeListener(null)
                slider.max = range.last - range.first
                slider.progress = minute - range.first
                slider.contentDescription = "$label ${comparisonTime(minute)}"
                slider.progressTintList = ColorStateList.valueOf(RailTheme.accent.toArgb())
                slider.thumbTintList = slider.progressTintList
                slider.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(bar: SeekBar, progress: Int, fromUser: Boolean) {
                        if (fromUser) onChange(range.first + progress)
                    }
                    override fun onStartTrackingTouch(bar: SeekBar) = Unit
                    override fun onStopTrackingTouch(bar: SeekBar) = Unit
                })
            },
        )
    }
}

@Composable
private fun ComparisonView(
    kind: String, value: TrainComparison, trains: List<ComparisonTrain>, current: String,
    pick: (ComparisonTrain) -> Unit,
) {
    Column(Modifier.fillMaxWidth().testTag("compare-$kind"), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        when (kind) {
            "table" -> TimeRow(listOf("车次", "出发", "到达", "用时", "经停"), false, true)
            "stops" -> BasicText("沿途停站 · 到达时刻", style = RailTheme.captionStyle())
            else -> Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                BasicText(comparisonTime(value.minTime), style = RailTheme.captionStyle())
                BasicText("区间时间轴", style = RailTheme.captionStyle())
                BasicText(comparisonTime(value.maxTime), style = RailTheme.captionStyle())
            }
        }
        trains.forEach { train ->
            val active = train.code == current
            val tint = if (active) RailTheme.accentStrong else RailTheme.inkPrimary
            Column(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(10.dp))
                .background(if (active) RailTheme.accentContainer else RailTheme.surfaceVariant)
                .clickable(role = Role.RadioButton) { pick(train) }.semantics { selected = active }
                .testTag("compare-$kind-${train.code}").padding(horizontal = 8.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(5.dp, Alignment.CenterVertically)) {
                when (kind) {
                    "table" -> TimeRow(listOf(train.code, comparisonTime(train.departure), comparisonTime(train.arrival),
                        comparisonDuration(train.duration), "${train.via.size}站"), active)
                    "stops" -> {
                        BasicText("${train.code} · 经停 ${train.via.size} 站", style = RailTheme.labelStyle(tint))
                        BasicText(train.via.joinToString("  →  ").ifEmpty { "区间直达" }, style = RailTheme.captionStyle())
                    }
                    else -> {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            BasicText(train.code, style = RailTheme.tabularStyle(tint, 14f, FontWeight.Bold))
                            BasicText("${comparisonTime(train.departure)} → ${comparisonTime(train.arrival)}",
                                style = RailTheme.tabularStyle(tint, 13f))
                            BasicText(comparisonDuration(train.duration), style = RailTheme.captionStyle(tint))
                        }
                        Canvas(Modifier.fillMaxWidth().height(12.dp).padding(horizontal = 5.dp)) {
                            val unit = size.width / (value.maxTime - value.minTime)
                            val left = Offset((train.departure - value.minTime) * unit, center.y)
                            val right = Offset((train.arrival - value.minTime) * unit, center.y)
                            val ink = if (active) RailTheme.accent else RailTheme.info
                            drawLine(RailTheme.outlineStrong, Offset(0f, center.y), Offset(size.width, center.y), 2.dp.toPx())
                            drawLine(ink, left, right, 5.dp.toPx(), StrokeCap.Round)
                            for (end in listOf(left, right)) {
                                drawCircle(ink, 4.dp.toPx(), end)
                                drawCircle(RailTheme.surface, 1.8.dp.toPx(), end)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TimeRow(values: List<String>, active: Boolean, header: Boolean = false) {
    Row(Modifier.fillMaxWidth().padding(horizontal = if (header) 8.dp else 0.dp), verticalAlignment = Alignment.CenterVertically) {
        values.forEachIndexed { i, text ->
            val ink = if (header) RailTheme.inkSecondary else if (active) RailTheme.accentStrong else RailTheme.inkPrimary
            BasicText(text, Modifier.weight(if (i == 4) 0.7f else if (i == 3) 1.3f else 1f),
                style = RailTheme.tabularStyle(ink, if (header) 11.5f else 12.5f,
                    if (i == 0 || active) FontWeight.Bold else FontWeight.Medium))
        }
    }
}
